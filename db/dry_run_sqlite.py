"""
dry_run_sqlite.py
-----------------
End-to-end verification of the loader logic WITHOUT needing PostgreSQL.
Creates an in-memory SQLite database with an equivalent (simplified) schema,
runs the same extraction + insert routines on a small sample of each CSV,
and prints row counts + a handful of sample queries.

This is meant for development only — the real deliverable is the PostgreSQL
schema in schema.sql.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pandas as pd

# Re-use the extraction helpers from the real loaders.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from loader_common import parse_py_list, clean_str, is_dietary_tag
from load_01_core import (
    iter_recipe_rows, iter_nutrition_rows, iter_step_rows,
    iter_recipe_ingredient_rows, iter_recipe_tag_rows,
    collect_ingredient_vocab, collect_tag_vocab, NUTRITION_COLS,
)


SAMPLE_RECIPES = 2_000
SAMPLE_REVIEWS = 5_000


SQLITE_SCHEMA = """
CREATE TABLE app_user (user_id INTEGER PRIMARY KEY, is_contributor INT,
    is_reviewer INT, first_seen TEXT);
CREATE TABLE recipe (recipe_id INTEGER PRIMARY KEY, name TEXT,
    contributor_id INTEGER, submitted TEXT, minutes INTEGER,
    n_steps INTEGER, n_ingredients INTEGER, description TEXT,
    FOREIGN KEY (contributor_id) REFERENCES app_user(user_id));
CREATE TABLE nutrition (recipe_id INTEGER PRIMARY KEY,
    calories REAL, total_fat REAL, sugar REAL, sodium REAL,
    protein REAL, saturated_fat REAL, carbohydrates REAL,
    FOREIGN KEY (recipe_id) REFERENCES recipe(recipe_id));
CREATE TABLE ingredient (ingredient_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ingredient_name TEXT UNIQUE NOT NULL);
CREATE TABLE recipe_ingredient (recipe_id INTEGER, ingredient_id INTEGER,
    PRIMARY KEY (recipe_id, ingredient_id),
    FOREIGN KEY (recipe_id) REFERENCES recipe(recipe_id),
    FOREIGN KEY (ingredient_id) REFERENCES ingredient(ingredient_id));
CREATE TABLE tag (tag_id INTEGER PRIMARY KEY AUTOINCREMENT,
    tag_name TEXT UNIQUE NOT NULL, is_dietary INTEGER DEFAULT 0);
CREATE TABLE recipe_tag (recipe_id INTEGER, tag_id INTEGER,
    PRIMARY KEY (recipe_id, tag_id),
    FOREIGN KEY (recipe_id) REFERENCES recipe(recipe_id),
    FOREIGN KEY (tag_id) REFERENCES tag(tag_id));
CREATE TABLE recipe_step (recipe_id INTEGER, step_number INTEGER,
    instruction TEXT,
    PRIMARY KEY (recipe_id, step_number),
    FOREIGN KEY (recipe_id) REFERENCES recipe(recipe_id));
CREATE TABLE review (user_id INTEGER, recipe_id INTEGER,
    date_submitted TEXT, rating INTEGER, review TEXT,
    PRIMARY KEY (user_id, recipe_id),
    FOREIGN KEY (user_id) REFERENCES app_user(user_id),
    FOREIGN KEY (recipe_id) REFERENCES recipe(recipe_id));
"""


def run() -> int:
    ddir = Path(__file__).resolve().parent.parent
    recipes_fp = ddir / "RAW_recipes.csv"
    interactions_fp = ddir / "RAW_interactions.csv"

    print(f"Reading {recipes_fp.name} (first {SAMPLE_RECIPES:,} rows)")
    df = pd.read_csv(recipes_fp, nrows=SAMPLE_RECIPES)

    contributor_ids = set(int(x) for x in df["contributor_id"].unique())
    reviewer_ids: set[int] = set()
    reviewer_first_seen: dict[int, str] = {}
    print(f"Reading {interactions_fp.name} (first {SAMPLE_REVIEWS:,} rows)")
    idf = pd.read_csv(interactions_fp, nrows=SAMPLE_REVIEWS)
    for uid, dt in zip(idf["user_id"].astype(int), idf["date"].astype(str)):
        reviewer_ids.add(uid)
        prev = reviewer_first_seen.get(uid)
        if prev is None or dt < prev:
            reviewer_first_seen[uid] = dt

    conn = sqlite3.connect(":memory:")
    conn.executescript(SQLITE_SCHEMA)
    cur = conn.cursor()

    # Users
    all_users = contributor_ids | reviewer_ids
    cur.executemany(
        "INSERT INTO app_user(user_id,is_contributor,is_reviewer,first_seen)"
        " VALUES (?,?,?,?)",
        [(u, int(u in contributor_ids), int(u in reviewer_ids),
          reviewer_first_seen.get(u)) for u in all_users],
    )

    # Recipes / nutrition / steps
    cur.executemany(
        "INSERT INTO recipe(recipe_id,name,contributor_id,submitted,minutes,"
        "n_steps,n_ingredients,description) VALUES (?,?,?,?,?,?,?,?)",
        list(iter_recipe_rows(df, 525_600)),
    )
    cur.executemany(
        "INSERT INTO nutrition(recipe_id," + ",".join(NUTRITION_COLS)
        + ") VALUES (?,?,?,?,?,?,?,?)",
        list(iter_nutrition_rows(df)),
    )
    cur.executemany(
        "INSERT INTO recipe_step(recipe_id,step_number,instruction) VALUES (?,?,?)",
        list(iter_step_rows(df)),
    )

    # Ingredient + Tag vocab
    ing_vocab = collect_ingredient_vocab(df)
    tag_vocab = collect_tag_vocab(df)
    cur.executemany("INSERT INTO ingredient(ingredient_name) VALUES (?)",
                    [(n,) for n in ing_vocab])
    cur.executemany("INSERT INTO tag(tag_name,is_dietary) VALUES (?,?)",
                    [(n, int(is_dietary_tag(n))) for n in tag_vocab])
    ing_id = dict(cur.execute("SELECT ingredient_name, ingredient_id FROM ingredient"))
    tag_id = dict(cur.execute("SELECT tag_name, tag_id FROM tag"))

    cur.executemany(
        "INSERT INTO recipe_ingredient(recipe_id,ingredient_id) VALUES (?,?)",
        list(iter_recipe_ingredient_rows(df, ing_id)),
    )
    cur.executemany(
        "INSERT INTO recipe_tag(recipe_id,tag_id) VALUES (?,?)",
        list(iter_recipe_tag_rows(df, tag_id)),
    )

    # Reviews (skip ones with unseen user/recipe — same rule as load_02)
    valid_users = {u for (u,) in cur.execute("SELECT user_id FROM app_user")}
    valid_recipes = {r for (r,) in cur.execute("SELECT recipe_id FROM recipe")}
    review_rows = []
    for r in idf.itertuples(index=False):
        uid = int(r.user_id); rid = int(r.recipe_id)
        if uid in valid_users and rid in valid_recipes:
            review_rows.append((uid, rid, r.date, int(r.rating),
                                clean_str(r.review)))
    cur.executemany(
        "INSERT OR IGNORE INTO review(user_id,recipe_id,date_submitted,rating,review)"
        " VALUES (?,?,?,?,?)",
        review_rows,
    )

    conn.commit()

    # ---- Reports ----
    def ct(tbl):
        return cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]

    print()
    print("=== Row counts (SQLite in-memory, sample data) ===")
    for t in ["app_user","recipe","nutrition","recipe_step","ingredient","tag",
              "recipe_ingredient","recipe_tag","review"]:
        print(f"  {t:<18} {ct(t):>8,}")

    print("\n=== Spot-check queries ===")
    print("Top 5 dietary tags in sample:")
    for row in cur.execute(
        "SELECT t.tag_name, COUNT(*) c FROM tag t "
        "JOIN recipe_tag rt ON rt.tag_id = t.tag_id "
        "WHERE t.is_dietary=1 GROUP BY t.tag_name ORDER BY c DESC LIMIT 5"):
        print("  ", row)

    print("\nTop 5 most-used ingredients in sample:")
    for row in cur.execute(
        "SELECT i.ingredient_name, COUNT(*) c FROM ingredient i "
        "JOIN recipe_ingredient ri ON ri.ingredient_id=i.ingredient_id "
        "GROUP BY i.ingredient_name ORDER BY c DESC LIMIT 5"):
        print("  ", row)

    print("\nAvg rating for recipes with >=3 reviews (sample):")
    for row in cur.execute(
        "SELECT r.recipe_id, r.name, ROUND(AVG(rv.rating),2) avg_r, COUNT(*) n "
        "FROM recipe r JOIN review rv ON rv.recipe_id=r.recipe_id "
        "GROUP BY r.recipe_id HAVING COUNT(*)>=3 ORDER BY avg_r DESC LIMIT 5"):
        print("  ", row)

    print("\nSample Q10-style: recipes containing both 'butter' AND 'sugar':")
    q10 = """
      SELECT r.recipe_id, r.name FROM recipe r
      WHERE r.recipe_id IN (SELECT ri.recipe_id FROM recipe_ingredient ri
          JOIN ingredient i ON i.ingredient_id=ri.ingredient_id
          WHERE i.ingredient_name='butter')
      AND r.recipe_id IN (SELECT ri.recipe_id FROM recipe_ingredient ri
          JOIN ingredient i ON i.ingredient_id=ri.ingredient_id
          WHERE i.ingredient_name='sugar')
      LIMIT 5
    """
    for row in cur.execute(q10):
        print("  ", row)

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(run())
