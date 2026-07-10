# PostgreSQL Setup Guide — Food Recipe DB (Beginner Friendly)

This is a from-zero walkthrough for getting the Food Recipe database running
on PostgreSQL using only the terminal. Follow the section that matches your
OS, then continue with the common steps at the bottom.

Everything you type is shown after a `$` (regular shell), `>` (PowerShell),
or `food_recipe_db=#` (psql prompt). Don't type the prompts themselves.

---

## Step 1 — Install PostgreSQL

### Windows

1. Download the installer from <https://www.postgresql.org/download/windows/>
   (the EnterpriseDB build). PostgreSQL 14 or newer.
2. Run it. When prompted:
   - **Installation directory:** accept default (`C:\Program Files\PostgreSQL\17`).
   - **Components:** keep PostgreSQL Server, pgAdmin 4, Command Line Tools.
     You can uncheck Stack Builder.
   - **Data directory:** accept default.
   - **Password:** set a password for the `postgres` superuser. **Write it down.**
   - **Port:** `5432` (default).
   - **Locale:** default.
3. After install, the Windows service **postgresql-x64-17** starts automatically
   and is set to auto-start on boot.
4. Add `C:\Program Files\PostgreSQL\17\bin` to your `PATH` so `psql` works
   from any directory:
   - Start → "Edit the system environment variables" → Environment Variables
     → System variables → `Path` → New → paste the path → OK.
   - Close and reopen PowerShell so the change takes effect.

Verify:

```powershell
> psql --version
psql (PostgreSQL) 17.x
```

### macOS (Homebrew)

```bash
$ brew update
$ brew install postgresql@17
$ brew services start postgresql@17
```

The Homebrew install creates a superuser matching your macOS username, with
no password (peer auth on the local socket). Verify:

```bash
$ psql -d postgres -c "SELECT version();"
                   version
------------------------------------------
 PostgreSQL 17.x on x86_64-apple-darwin...
```

### Ubuntu / Debian / WSL

```bash
$ sudo apt update
$ sudo apt install -y postgresql postgresql-contrib
$ sudo systemctl start postgresql
$ sudo systemctl enable postgresql     # auto-start on boot
```

Verify:

```bash
$ sudo systemctl status postgresql
   Active: active (exited) ...
```

---

## Step 2 — Log in as the superuser

### Windows

```powershell
> psql -U postgres
Password for user postgres:        # type the password from Step 1
postgres=#
```

### macOS

```bash
$ psql -d postgres
postgres=#
```

(No password — Homebrew uses peer auth on the local socket.)

### Linux

```bash
$ sudo -u postgres psql
postgres=#
```

Stay in this `psql` shell for Step 3.

---

## Step 3 — Create the application role and database

Inside `psql`, paste these (pick a real password, don't keep `ChangeMe123!`):

```sql
postgres=# CREATE ROLE food_app WITH LOGIN PASSWORD 'ChangeMe123!';
postgres=# CREATE DATABASE food_recipe_db OWNER food_app
postgres-#     ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C' TEMPLATE template0;
postgres=# GRANT ALL PRIVILEGES ON DATABASE food_recipe_db TO food_app;
postgres=# \q
```

Quick explanation:
- `food_app` is the role the Python loaders will use.
- The database is owned by `food_app`, so it has full DDL rights inside it.
- `LC_COLLATE 'C'` avoids locale-specific text-sorting overhead during
  bulk loads.

---

## Step 4 — Apply the schema

The schema file drops `food_recipe_db` and recreates it from scratch, then
creates the 13 tables, indexes, and FKs. Because `DROP DATABASE` can't run
inside the target DB, you must connect to a different DB (`postgres`) when
applying it.

From the project root folder (the one containing `RAW_recipes.csv` and the
`db/` subfolder):

### Windows

```powershell
> cd "C:\path\to\Food Recipe and Review DB Project"
> psql -U postgres -d postgres -f db/schema.sql
Password for user postgres:
```

### macOS / Linux

```bash
$ cd "/path/to/Food Recipe and Review DB Project"
$ psql -U postgres -d postgres -f db/schema.sql
```

You should see a stream of `CREATE TABLE`, `CREATE INDEX`, `COMMIT` lines.
Verify the tables exist:

```bash
$ psql -U food_app -d food_recipe_db -c "\dt"
                List of relations
 Schema |         Name          | Type  |  Owner
--------+-----------------------+-------+----------
 public | app_user              | table | food_app
 public | ingredient            | table | food_app
 public | ingredient_map        | table | food_app
 public | ingredient_normalized | table | food_app
 public | interaction_split     | table | food_app
 public | nutrition             | table | food_app
 public | pp_recipe             | table | food_app
 public | pp_user               | table | food_app
 public | recipe                | table | food_app
 public | recipe_ingredient     | table | food_app
 public | recipe_step           | table | food_app
 public | recipe_tag            | table | food_app
 public | review                | table | food_app
 public | tag                   | table | food_app
```

> **Note:** `user` is a reserved word in Postgres, so the user table is named
> `app_user`. Everywhere else in the project the role is identical.

---

## Step 5 — Install Python + driver

Check Python is ≥ 3.8:

```bash
$ python3 --version
Python 3.10.x
```

Install the Python packages. `psycopg2-binary` ships pre-compiled wheels for
all platforms — no C compiler or `libpq-dev` install required.

### macOS / Linux

```bash
$ cd "/path/to/Food Recipe and Review DB Project/db"
$ pip3 install -r requirements.txt
```

### Windows

```powershell
> cd "C:\path\to\Food Recipe and Review DB Project\db"
> pip install -r requirements.txt
```

---

## Step 6 — Configure the loaders

```bash
$ cd "/path/to/Food Recipe and Review DB Project/db"
$ cp config.example.ini config.ini       # Windows: copy config.example.ini config.ini
```

Open `config.ini` in any text editor and set the password you chose in
Step 3:

```ini
[postgres]
host     = 127.0.0.1
port     = 5432
user     = food_app
password = ChangeMe123!      ; <-- change this line
database = food_recipe_db
```

Leave `[paths] data_dir = ..` alone — it already points to the project root
where the CSVs live.

---

## Step 7 — Run the loaders, in order

Each one must finish before the next starts (later loaders depend on
foreign keys created by earlier ones).

```bash
$ cd "/path/to/Food Recipe and Review DB Project/db"

$ python3 load_01_core.py
# Loads app_user, recipe, nutrition, recipe_step, ingredient, tag + bridges.
# ~2–4 minutes. You'll see progress lines like:
#   recipe: 50,000 rows  (17,000/s)

$ python3 load_02_reviews.py
# Streams RAW_interactions.csv and loads 1.13M reviews.
# ~3–6 minutes.

$ python3 load_03_pp.py
# Loads the preprocessed/ML tables from ingr_map.pkl + PP_*.csv + splits.
# ~2–3 minutes.
```

**Tip for first-time testing:** run `load_01_core.py --sample 5000` and
`load_02_reviews.py --sample 100000` first. A full load takes ~10 minutes
and rerunning a failed full load is wasteful.

---

## Step 8 — Verify the data loaded correctly

```bash
$ psql -U food_app -d food_recipe_db
food_recipe_db=#
```

```sql
-- Row counts
food_recipe_db=# SELECT 'recipe'           AS t, COUNT(*) FROM recipe
food_recipe_db-#  UNION ALL SELECT 'app_user',           COUNT(*) FROM app_user
food_recipe_db-#  UNION ALL SELECT 'review',             COUNT(*) FROM review
food_recipe_db-#  UNION ALL SELECT 'ingredient',         COUNT(*) FROM ingredient
food_recipe_db-#  UNION ALL SELECT 'tag',                COUNT(*) FROM tag
food_recipe_db-#  UNION ALL SELECT 'recipe_ingredient',  COUNT(*) FROM recipe_ingredient
food_recipe_db-#  UNION ALL SELECT 'recipe_tag',         COUNT(*) FROM recipe_tag
food_recipe_db-#  UNION ALL SELECT 'recipe_step',        COUNT(*) FROM recipe_step;

-- Top 10 most-used ingredients
food_recipe_db=# SELECT i.ingredient_name, COUNT(*) AS uses
food_recipe_db-#   FROM recipe_ingredient ri
food_recipe_db-#   JOIN ingredient i ON i.ingredient_id = ri.ingredient_id
food_recipe_db-#   GROUP BY i.ingredient_name ORDER BY uses DESC LIMIT 10;

-- Recipes that contain both chicken and garlic, highest avg rating first
food_recipe_db=# SELECT r.recipe_id, r.name,
food_recipe_db-#        ROUND(AVG(rv.rating)::NUMERIC, 2) AS avg_rating,
food_recipe_db-#        COUNT(rv.rating) AS n
food_recipe_db-#   FROM recipe r
food_recipe_db-#   JOIN recipe_ingredient ri1 ON ri1.recipe_id = r.recipe_id
food_recipe_db-#   JOIN ingredient        i1  ON i1.ingredient_id = ri1.ingredient_id AND i1.ingredient_name = 'chicken'
food_recipe_db-#   JOIN recipe_ingredient ri2 ON ri2.recipe_id = r.recipe_id
food_recipe_db-#   JOIN ingredient        i2  ON i2.ingredient_id = ri2.ingredient_id AND i2.ingredient_name = 'garlic'
food_recipe_db-#   LEFT JOIN review rv         ON rv.recipe_id    = r.recipe_id
food_recipe_db-#   GROUP BY r.recipe_id, r.name
food_recipe_db-#   HAVING COUNT(rv.rating) >= 5
food_recipe_db-#   ORDER BY avg_rating DESC NULLS LAST LIMIT 10;
```

Quit the shell with `\q`.

---

## Common errors and how to fix them

| Symptom | Cause | Fix |
| --- | --- | --- |
| `FATAL: password authentication failed for user "food_app"` | Wrong password in `config.ini` | Re-enter the Step 3 password. |
| `FATAL: database "food_recipe_db" does not exist` | Schema never applied | Re-run Step 4. |
| `ModuleNotFoundError: No module named 'psycopg2'` | Driver not installed | `pip install psycopg2-binary` |
| `connection refused on port 5432` | Service not running | macOS: `brew services start postgresql@17`. Linux: `sudo systemctl start postgresql`. Windows: `services.msc` → start `postgresql-x64-17`. |
| Loader hangs on "recipe: 0 rows" | CSVs not in project root | Check `[paths] data_dir` in `config.ini`. |
| `ERROR: invalid byte sequence for encoding "UTF8"` | A CSV cell has a stray non-UTF8 byte | The loader strips NUL bytes already; if it still hits, re-export the offending CSV as UTF-8 from a text editor. |
| FK errors on `load_02_reviews.py` | You ran it before `load_01_core.py` | Apply `schema.sql` again to reset, then run loaders in the documented order. |

---

## Starting over from scratch

If anything goes wrong and you want a clean slate:

```bash
$ psql -U postgres -d postgres -c "DROP DATABASE IF EXISTS food_recipe_db;"
$ psql -U postgres -d postgres -f db/schema.sql
# then re-run Step 7
```

That's it — you now have a 231k-recipe / 1.13M-review database ready for
your application queries.
