# Food Recipe & Review DB — PostgreSQL import

This folder contains the schema and Python loaders that ingest the
[Food.com Recipes and User Interactions](https://www.kaggle.com/datasets/shuyangli94/food-com-recipes-and-user-interactions/data)
dataset into **PostgreSQL**, fully normalized. All CSVs and `ingr_map.pkl` are
expected to live in the **project root** (one directory up from this folder).

> New to PostgreSQL? Start with [`SETUP_GUIDE.md`](SETUP_GUIDE.md) — it's a
> from-zero walkthrough for Windows / macOS / Linux.

## Files

| File | Purpose |
| --- | --- |
| `schema.sql` | CREATE DATABASE + 13 tables (core + preprocessed/ML layer). Drops + recreates `food_recipe_db`. |
| `loader_common.py` | Shared: config, psycopg2 connection, `ast.literal_eval` helpers, `execute_values`-backed batched inserts. |
| `load_01_core.py` | app_user, recipe, nutrition, recipe_step, ingredient, tag, recipe_ingredient, recipe_tag. |
| `load_02_reviews.py` | review (streams RAW_interactions.csv in chunks of 200k rows). |
| `load_03_pp.py` | ingredient_normalized, ingredient_map, pp_recipe, pp_user, interaction_split. |
| `dry_run_sqlite.py` | Runs the extraction logic against an in-memory SQLite DB to verify parsing without needing PostgreSQL. |
| `config.example.ini` | Template for `config.ini` (DB host/user/password/paths/batch size). |
| `requirements.txt` | Python deps (`pandas`, `psycopg2-binary`). |
| `SETUP_GUIDE.md` | Step-by-step beginner walkthrough. |

## Quick start

```bash
# 1. Install Postgres + create role + database (see SETUP_GUIDE.md):
psql -U postgres -c "CREATE ROLE food_app WITH LOGIN PASSWORD 'CHANGE_ME';"
psql -U postgres -c "CREATE DATABASE food_recipe_db OWNER food_app
                       ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C' TEMPLATE template0;"

# 2. Apply schema (drops + recreates the DB):
psql -U postgres -d postgres -f db/schema.sql

# 3. Install Python deps + configure:
cd db
pip install -r requirements.txt
cp config.example.ini config.ini
# edit config.ini → [postgres] password and [paths] data_dir if needed

# 4. Run the loaders (in order):
python load_01_core.py       # ~2–4 min; ~231k recipes
python load_02_reviews.py    # ~3–6 min; 1.13M reviews, streamed
python load_03_pp.py         # ~2–3 min; PP_* + ingr_map + interaction splits
```

Loader flags:

- `--sample N` on `load_01_core.py` / `load_02_reviews.py` for fast dev runs.
- `--skip-splits` on `load_03_pp.py` to skip the train/test/validation CSVs.
- `--config PATH` to point at a non-default config file.

Each loader is transactional: it commits only on success, otherwise rolls back.

## Expected row counts after a full load

| Table | Rows |
| --- | ---: |
| app_user | ~405,000 (226,570 reviewers ∪ ~180k contributors, deduped) |
| recipe | 231,637 |
| nutrition | 231,637 |
| recipe_step | ~2.2 M |
| ingredient | ~14,900 (distinct raw names) |
| recipe_ingredient | ~1.98 M |
| tag | ~550 |
| recipe_tag | ~4.3 M |
| review | 1,132,367 |
| ingredient_normalized | 8,023 |
| ingredient_map | 11,659 |
| pp_recipe | 178,265 |
| pp_user | 25,076 |
| interaction_split | ~698,901 |

## Verify without PostgreSQL

If Postgres isn't available yet (e.g., you're on a sandbox), run:

```bash
python db/dry_run_sqlite.py
```

It loads a 2,000-recipe / 5,000-review sample into an in-memory SQLite
database using the same extraction helpers, then prints row counts and runs
a handful of the Checkpoint-4 queries adapted for SQLite syntax.

## Notes on schema choices

- **`app_user`, not `user`.** `user` is a reserved word in Postgres. The role
  is otherwise identical to the original "User" entity.
- **`app_user` as a union.** RAW_interactions and RAW_recipes refer to users
  by integer ID only; there's no username/email. We populate `app_user` with
  the union of reviewer + contributor IDs and flag each role. Add a username
  column later when you layer authentication on top.
- **Nutrition split out 1:1.** Source stores nutrition as a 7-float list
  `[calories, total_fat, sugar, sodium, protein, saturated_fat, carbs]`
  (percent-of-daily-value for everything except calories). Splitting it into
  its own table keeps `recipe` lean and leaves room for future schema changes
  (units, revisions).
- **Steps normalized row-per-step.** Enables clean step-ordered joins and
  per-step search. `n_steps` on `recipe` is kept as a denormalized count for
  fast sorting/filtering.
- **Dietary tag detection.** On insert we flag tags containing any of
  `vegetarian`, `vegan`, `gluten-free`, `dairy-free`, `low-sodium`, `low-carb`,
  `kosher`, etc. (see `loader_common.DIETARY_TAG_KEYWORDS`). You can later
  curate this list manually with `UPDATE tag SET is_dietary=… WHERE …`.
- **PP layer is optional.** If you only need the web-app side, drop
  `load_03_pp.py`. The `pp_*` and `interaction_split` tables add value only
  for recommender experiments.
- **Full-text search** uses Postgres' `tsvector` + GIN index over
  `name + description`. Query with `MATCH(...)`-equivalent syntax:
  `WHERE to_tsvector('english', name || ' ' || coalesce(description,''))
   @@ plainto_tsquery('english', 'pumpkin spice')`.
- **JSONB everywhere** for the PP token columns (`name_tokens`,
  `ingredient_tokens`, `steps_tokens`, `techniques`, `ingredient_ids`).
  Indexable via GIN if you need fast token-set membership later.
- **Bounded `minutes`.** One source recipe has `minutes = 2147483647`
  (INT_MAX sentinel). The loader maps any value above
  `[loader] max_minutes` (default = 1 year) to `NULL`.

## Checkpoint-4 portability

The three Checkpoint-4 stored procedures (`search_recipes_by_ingredients`,
`add_review`, `add_recipe`) port directly — they were written for Postgres
originally. Just rename `User` → `app_user` and quoted identifiers
(double-quoted) where used.
