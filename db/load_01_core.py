"""
load_01_core.py
---------------
Load the core normalized tables from RAW_recipes.csv + RAW_interactions.csv:

  app_user           ← union of RAW_interactions.user_id and
                       RAW_recipes.contributor_id
  recipe, nutrition, recipe_step
  ingredient,    recipe_ingredient
  tag,           recipe_tag

Run AFTER schema.sql and BEFORE load_02_reviews.py.

Usage:
  python load_01_core.py                 # uses db/config.ini
  python load_01_core.py --sample 5000   # quick dev mode, first N recipe rows
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from loader_common import (
    banner, batched_insert, clean_str, connect, data_dir, is_dietary_tag,
    load_config, parse_py_list,
)


# Column order for the nutrition list in RAW_recipes.csv.
NUTRITION_COLS = (
    "calories", "total_fat", "sugar", "sodium",
    "protein", "saturated_fat", "carbohydrates",
)


# ---------------------------------------------------------------------------
# Extraction passes
# ---------------------------------------------------------------------------
def iter_recipe_rows(df: pd.DataFrame, max_minutes: int):
    """Yield (recipe_id, name, contributor_id, submitted, minutes,
    n_steps, n_ingredients, description) tuples."""
    for row in df.itertuples(index=False):
        minutes = int(row.minutes) if row.minutes is not None else None
        if minutes is not None and (minutes < 0 or minutes > max_minutes):
            minutes = None
        yield (
            int(row.id),
            clean_str(row.name, 255) or f"(untitled {row.id})",
            int(row.contributor_id),
            row.submitted,                 # DATE-parseable YYYY-MM-DD
            minutes,
            int(row.n_steps),
            int(row.n_ingredients),
            clean_str(row.description),
        )


def iter_nutrition_rows(df: pd.DataFrame):
    for row in df.itertuples(index=False):
        vals = parse_py_list(row.nutrition)
        # Pad / truncate to 7 floats
        vals = (vals + [None] * 7)[:7]
        yield (int(row.id), *[None if v is None else float(v) for v in vals])


def iter_step_rows(df: pd.DataFrame):
    for row in df.itertuples(index=False):
        for idx, step in enumerate(parse_py_list(row.steps), start=1):
            t = clean_str(step)
            if t:
                yield (int(row.id), idx, t)


def collect_ingredient_vocab(df: pd.DataFrame) -> dict[str, None]:
    """Preserve first-seen order via dict-of-None."""
    vocab: dict[str, None] = {}
    for raw in df["ingredients"]:
        for name in parse_py_list(raw):
            n = clean_str(name, 200)
            if n:
                vocab.setdefault(n.lower(), None)
    return vocab


def collect_tag_vocab(df: pd.DataFrame) -> dict[str, None]:
    vocab: dict[str, None] = {}
    for raw in df["tags"]:
        for t in parse_py_list(raw):
            n = clean_str(t, 100)
            if n:
                vocab.setdefault(n.lower(), None)
    return vocab


def iter_recipe_ingredient_rows(df: pd.DataFrame, ing_id: dict[str, int]):
    for row in df.itertuples(index=False):
        seen = set()
        for name in parse_py_list(row.ingredients):
            n = clean_str(name, 200)
            if not n:
                continue
            iid = ing_id.get(n.lower())
            if iid and iid not in seen:
                seen.add(iid)
                yield (int(row.id), iid)


def iter_recipe_tag_rows(df: pd.DataFrame, tag_id: dict[str, int]):
    for row in df.itertuples(index=False):
        seen = set()
        for t in parse_py_list(row.tags):
            n = clean_str(t, 100)
            if not n:
                continue
            tid = tag_id.get(n.lower())
            if tid and tid not in seen:
                seen.add(tid)
                yield (int(row.id), tid)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--sample", type=int, default=0,
                    help="Load only the first N recipes (dev speedup).")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    batch = cfg.getint("loader", "batch_size", fallback=5000)
    max_minutes = cfg.getint("loader", "max_minutes", fallback=525_600)

    ddir: Path = data_dir(cfg)
    raw_recipes_fp = ddir / "RAW_recipes.csv"
    raw_interactions_fp = ddir / "RAW_interactions.csv"
    if not raw_recipes_fp.exists():
        print(f"error: {raw_recipes_fp} not found", file=sys.stderr)
        return 2

    banner("Reading RAW_recipes.csv")
    df = pd.read_csv(raw_recipes_fp)
    if args.sample:
        df = df.head(args.sample).copy()
    print(f"  recipes: {len(df):,}", file=sys.stderr)

    banner("Building app_user table (union of reviewers + contributors)")
    contributor_ids = set(int(x) for x in df["contributor_id"].unique())
    # Stream reviewer IDs from interactions (don't load the whole file in memory)
    reviewer_ids: set[int] = set()
    reviewer_first_seen: dict[int, str] = {}
    if raw_interactions_fp.exists():
        for chunk in pd.read_csv(
            raw_interactions_fp,
            usecols=["user_id", "date"],
            chunksize=250_000,
        ):
            for uid, dt in zip(chunk["user_id"].astype(int),
                               chunk["date"].astype(str)):
                reviewer_ids.add(uid)
                # Cheap "first seen" — keep earliest lexical YYYY-MM-DD
                prev = reviewer_first_seen.get(uid)
                if prev is None or dt < prev:
                    reviewer_first_seen[uid] = dt
    all_users = contributor_ids | reviewer_ids
    print(f"  contributors: {len(contributor_ids):,}  reviewers: "
          f"{len(reviewer_ids):,}  union: {len(all_users):,}",
          file=sys.stderr)

    banner("Collecting ingredient + tag vocabularies")
    ing_vocab = collect_ingredient_vocab(df)
    tag_vocab = collect_tag_vocab(df)
    print(f"  distinct ingredients: {len(ing_vocab):,}", file=sys.stderr)
    print(f"  distinct tags:        {len(tag_vocab):,}", file=sys.stderr)

    # -----------------------------------------------------------------------
    banner("Connecting to PostgreSQL and inserting")
    conn = connect(cfg)
    cur = conn.cursor()
    try:
        # --- Users ---
        def user_rows():
            for uid in all_users:
                yield (
                    uid,
                    uid in contributor_ids,
                    uid in reviewer_ids,
                    reviewer_first_seen.get(uid),
                )
        batched_insert(
            cur,
            "INSERT INTO app_user (user_id, is_contributor, is_reviewer, first_seen)"
            " VALUES %s",
            user_rows(), batch, "app_user",
        )

        # --- Recipes ---
        batched_insert(
            cur,
            "INSERT INTO recipe (recipe_id, name, contributor_id, submitted,"
            " minutes, n_steps, n_ingredients, description)"
            " VALUES %s",
            iter_recipe_rows(df, max_minutes), batch, "recipe",
        )

        # --- Nutrition ---
        batched_insert(
            cur,
            "INSERT INTO nutrition (recipe_id, " + ", ".join(NUTRITION_COLS) + ")"
            " VALUES %s",
            iter_nutrition_rows(df), batch, "nutrition",
        )

        # --- recipe_step ---
        batched_insert(
            cur,
            "INSERT INTO recipe_step (recipe_id, step_number, instruction)"
            " VALUES %s",
            iter_step_rows(df), batch, "recipe_step",
        )

        # --- Ingredient vocab ---
        batched_insert(
            cur,
            "INSERT INTO ingredient (ingredient_name) VALUES %s",
            ((n,) for n in ing_vocab.keys()), batch, "ingredient",
        )
        cur.execute("SELECT ingredient_id, ingredient_name FROM ingredient")
        ing_id = {name: iid for iid, name in cur.fetchall()}

        # --- Tag vocab ---
        batched_insert(
            cur,
            "INSERT INTO tag (tag_name, is_dietary) VALUES %s",
            ((n, is_dietary_tag(n)) for n in tag_vocab.keys()),
            batch, "tag",
        )
        cur.execute("SELECT tag_id, tag_name FROM tag")
        tag_id = {name: tid for tid, name in cur.fetchall()}

        # --- Bridge tables ---
        batched_insert(
            cur,
            "INSERT INTO recipe_ingredient (recipe_id, ingredient_id) VALUES %s",
            iter_recipe_ingredient_rows(df, ing_id), batch, "recipe_ingredient",
        )
        batched_insert(
            cur,
            "INSERT INTO recipe_tag (recipe_id, tag_id) VALUES %s",
            iter_recipe_tag_rows(df, tag_id), batch, "recipe_tag",
        )

        conn.commit()
        banner("load_01_core complete (committed)")
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
