# Food Recipe Search — Flask web app

A simple server-rendered Flask app over the PostgreSQL database loaded
in `../db/`. Serves five pages:

| Page | Route | Purpose |
| --- | --- | --- |
| Home | `/` | Search form + popular recipes preview + dietary tag links |
| Search | `/search` | Combined filter: title, max minutes, tags, ingredient list, sort/paginate |
| Ingredients | `/ingredients` | Browse + filter ingredients; add/remove from your list |
| Popular | `/popular` | Top-rated recipes by avg rating + review count |
| Recipe | `/recipe/<id>` | Full detail: description, steps, ingredients, tags, nutrition, reviews |

The user's "ingredient list" lives in a Flask session cookie — no auth,
no DB round-trip, persists for the browser session.

## Run it

From the project root (the folder containing `db/` and this `app/` folder):

```bash
$ pip install -r db/requirements.txt
$ python3 run.py
 * Running on http://127.0.0.1:5000
```

Open <http://127.0.0.1:5000> in your browser.

The app reads DB credentials from `db/config.ini` (the same file the
loaders use), so if `python3 db/load_01_core.py` works, this app will
too — no extra config needed.

For auto-reload on code changes:

```bash
$ FLASK_DEBUG=1 python3 run.py
```

On a different port:

```bash
$ FLASK_PORT=8000 python3 run.py
```

## Architecture

```
app/
├── __init__.py        Flask factory + per-request psycopg2 connection helper
├── routes.py          HTTP handlers (1 route per page + 3 cart actions)
├── queries.py         SQL layer — every query as a typed Python function
├── templates/
│   ├── base.html        nav + cart bar
│   ├── index.html       home
│   ├── search.html      ── (n/a, uses results.html)
│   ├── results.html     paginated results grid + filter form
│   ├── ingredients.html browse + cart actions
│   ├── popular.html     top-rated grid
│   ├── recipe.html      full detail page
│   └── error.html       404/500
└── static/
    └── style.css      single stylesheet (no Bootstrap, no JS)
run.py                  python3 run.py
```

### Queries that back each page

- **Home** → `popular_recipes(min_reviews=50, limit=8)` + `list_dietary_tags()[:12]`
- **Search** → `search_recipes(...)` (combined filter — see queries.py docstring)
- **Ingredients** → `list_ingredients(q=…, limit=200)`
- **Popular** → `popular_recipes(min_reviews, limit=50)`
- **Recipe** → `recipe_detail` + `recipe_ingredients` + `recipe_tags` + `recipe_steps` + `recipe_review_summary` + `recipe_reviews`

### Search semantics

- **Title contains** uses the GIN/`tsvector` index on `recipe(name, description)`
  via `plainto_tsquery('english', q)`.
- **Max minutes** is `recipe.minutes <= N` (NULLs excluded).
- **Tags** filter requires the recipe to have *every* checked tag
  (count-based intersection).
- **Ingredient list** filter requires the recipe to contain *every*
  ingredient on the user's session list (count-based intersection — same
  approach as Checkpoint-4's `search_recipes_by_ingredients` SP).
- **Sort modes**: `name`, `popularity` (avg rating, review count),
  `minutes` (quickest first), `newest` (by `submitted` date).

### Database connection

`app/__init__.py` exposes `get_db()` (per-request psycopg2 connection,
closed on teardown) and `query(sql, params, fetch=…)` returning rows
as dicts via `RealDictCursor`. All queries in `queries.py` use those.
