"""
load_03_pp.py
-------------
Load the preprocessed / ML-support tables:

  ingredient_normalized   ← unique (id, replaced, count) rows in ingr_map.pkl
  ingredient_map          ← all 11,659 raw→normalized phrase mappings
  pp_recipe               ← PP_recipes.csv (tokenized recipes, 178,265 rows)
  pp_user                 ← PP_users.csv  (25,076 users)
  interaction_split       ← interactions_{train,test,validation}.csv

Requires load_01_core.py to have populated recipe and app_user first
(pp_recipe.recipe_id and pp_user.user_id / interaction_split.* are FKs).

Usage:
  python load_03_pp.py
  python load_03_pp.py --skip-splits      # if you don't need the ML splits
"""
from __future__ import annotations

import argparse
import json
import pickle
import sys
import types
from pathlib import Path

import pandas as pd

from loader_common import (
    banner, batched_insert, connect, data_dir, load_config, parse_py_list,
)


# ---------------------------------------------------------------------------
# Compatibility shim for ingr_map.pkl
#
# The pickle was produced with pandas <2.0, which had a `pandas.core.indexes.
# numeric` submodule housing Int64Index / Float64Index / UInt64Index. Pandas
# 2.0 removed that module — every numeric index collapsed into the unified
# `pd.Index`. Without this shim, `pickle.load()` raises:
#     ModuleNotFoundError: No module named 'pandas.core.indexes.numeric'
# whenever the user has a modern pandas installed.
# ---------------------------------------------------------------------------
try:
    import pandas.core.indexes.numeric  # noqa: F401
except ModuleNotFoundError:
    _legacy = types.ModuleType("pandas.core.indexes.numeric")
    _legacy.Int64Index   = pd.Index   # type: ignore[attr-defined]
    _legacy.UInt64Index  = pd.Index   # type: ignore[attr-defined]
    _legacy.Float64Index = pd.Index   # type: ignore[attr-defined]
    _legacy.NumericIndex = pd.Index   # type: ignore[attr-defined]
    sys.modules["pandas.core.indexes.numeric"] = _legacy


# ---------------------------------------------------------------------------
# Phase: ingredient_normalized + ingredient_map (from ingr_map.pkl)
# ---------------------------------------------------------------------------
def load_ingr_map(cur, fp: Path, batch: int) -> None:
    banner("Loading ingr_map.pkl → ingredient_normalized + ingredient_map")
    with open(fp, "rb") as fh:
        df = pickle.load(fh)

    # Normalized (8,023 distinct norm_ids). Preserve the most-recent
    # replaced/count per id; they should be constant per id in the source.
    norm = (
        df.drop_duplicates(subset=["id"])
          .loc[:, ["id", "replaced", "count"]]
    )
    batched_insert(
        cur,
        "INSERT INTO ingredient_normalized (norm_id, canonical_name, occurrence_ct)"
        " VALUES %s",
        ((int(r.id), str(r.replaced)[:255], int(r.count))
         for r in norm.itertuples(index=False)),
        batch, "ingredient_normalized",
    )

    # Full mapping
    batched_insert(
        cur,
        "INSERT INTO ingredient_map (raw_ingr, raw_words, processed, len_proc, norm_id)"
        " VALUES %s",
        ((str(r.raw_ingr)[:512], int(r.raw_words),
          str(r.processed)[:512], int(r.len_proc), int(r.id))
         for r in df.itertuples(index=False)),
        batch, "ingredient_map",
    )


# ---------------------------------------------------------------------------
# Phase: pp_recipe
# ---------------------------------------------------------------------------
def load_pp_recipes(cur, fp: Path, valid_recipes: set[int], batch: int) -> None:
    banner("Loading PP_recipes.csv → pp_recipe")
    df = pd.read_csv(fp)
    skipped = 0

    def rows():
        nonlocal skipped
        for r in df.itertuples(index=False):
            rid = int(r.id)
            if rid not in valid_recipes:
                skipped += 1
                continue
            yield (
                rid, int(r.i),
                json.dumps(parse_py_list(r.name_tokens)),
                json.dumps(parse_py_list(r.ingredient_tokens)),
                json.dumps(parse_py_list(r.steps_tokens)),
                json.dumps(parse_py_list(r.techniques)),
                int(r.calorie_level),
                json.dumps(parse_py_list(r.ingredient_ids)),
            )

    batched_insert(
        cur,
        "INSERT INTO pp_recipe (recipe_id, i, name_tokens, ingredient_tokens,"
        " steps_tokens, techniques, calorie_level, ingredient_ids)"
        " VALUES %s",
        rows(), batch, "pp_recipe",
    )
    if skipped:
        print(f"  (skipped {skipped:,} pp_recipe rows with no matching recipe)",
              file=sys.stderr)


# ---------------------------------------------------------------------------
# Phase: interaction_split + u→user_id map for pp_user
# ---------------------------------------------------------------------------
def load_splits(cur, ddir: Path, valid_users: set[int],
                valid_recipes: set[int], batch: int) -> dict[int, int]:
    """Load the three split CSVs; return a dict u → user_id (latest seen)."""
    banner("Loading interactions_{train,test,validation}.csv → interaction_split")
    u_to_user: dict[int, int] = {}
    splits = [
        ("train",      "interactions_train.csv"),
        ("test",       "interactions_test.csv"),
        ("validation", "interactions_validation.csv"),
    ]
    sql = ("INSERT INTO interaction_split (user_id, recipe_id, split_name, u, i)"
           " VALUES %s")
    for split_name, fname in splits:
        fp = ddir / fname
        if not fp.exists():
            print(f"  skip (missing): {fp}", file=sys.stderr)
            continue
        df = pd.read_csv(fp)
        print(f"  {split_name}: {len(df):,} rows", file=sys.stderr)
        skipped = 0

        def rows(_df=df, _split=split_name):
            nonlocal skipped
            for r in _df.itertuples(index=False):
                uid = int(r.user_id); rid = int(r.recipe_id)
                if uid not in valid_users or rid not in valid_recipes:
                    skipped += 1
                    continue
                u_to_user[int(r.u)] = uid
                yield (uid, rid, _split, int(r.u), int(r.i))

        batched_insert(cur, sql, rows(), batch, f"interaction_split/{split_name}")
        if skipped:
            print(f"    (skipped {skipped:,} split rows with missing FK target)",
                  file=sys.stderr)
    return u_to_user


# ---------------------------------------------------------------------------
# Phase: pp_user (uses u_to_user mapping from splits to resolve real user_id)
# ---------------------------------------------------------------------------
def load_pp_users(cur, fp: Path, u_to_user: dict[int, int],
                  valid_users: set[int], batch: int) -> None:
    banner("Loading PP_users.csv → pp_user")
    df = pd.read_csv(fp)

    def rows():
        for r in df.itertuples(index=False):
            u = int(r.u)
            uid = u_to_user.get(u)
            if uid is not None and uid not in valid_users:
                uid = None
            yield (
                u, uid,
                json.dumps(parse_py_list(r.techniques)),
                json.dumps(parse_py_list(r.items)),
                int(r.n_items),
                json.dumps(parse_py_list(r.ratings)),
                int(r.n_ratings),
            )

    batched_insert(
        cur,
        "INSERT INTO pp_user (u, user_id, techniques, items, n_items,"
        " ratings, n_ratings)"
        " VALUES %s",
        rows(), batch, "pp_user",
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--skip-splits", action="store_true")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    batch = cfg.getint("loader", "batch_size", fallback=5000)
    ddir: Path = data_dir(cfg)

    conn = connect(cfg)
    cur = conn.cursor()
    try:
        load_ingr_map(cur, ddir / "ingr_map.pkl", batch)

        cur.execute("SELECT recipe_id FROM recipe")
        valid_recipes = {r[0] for r in cur.fetchall()}
        cur.execute("SELECT user_id FROM app_user")
        valid_users = {r[0] for r in cur.fetchall()}

        load_pp_recipes(cur, ddir / "PP_recipes.csv", valid_recipes, batch)

        u_to_user: dict[int, int] = {}
        if not args.skip_splits:
            u_to_user = load_splits(cur, ddir, valid_users, valid_recipes, batch)

        load_pp_users(cur, ddir / "PP_users.csv", u_to_user, valid_users, batch)

        conn.commit()
        banner("load_03_pp complete (committed)")
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
