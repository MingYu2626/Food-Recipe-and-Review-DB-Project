"""
Food Recipe Search — Flask application factory.

The app reads PostgreSQL credentials from db/config.ini (the same file
the loaders use), opens a per-request psycopg2 connection, and serves
HTML pages rendered with Jinja templates.

Usage:
    python run.py
"""
from __future__ import annotations

import configparser
import os
from pathlib import Path

import psycopg2
import psycopg2.extras
from flask import Flask, g


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_CONFIG = PROJECT_ROOT / "db" / "config.ini"


# ---------------------------------------------------------------------------
# DB helpers (per-request connection, opened lazily, closed on teardown)
# ---------------------------------------------------------------------------
def _read_db_config() -> dict:
    """
    DB settings come from environment variables first (DB_HOST, DB_PORT,
    DB_USER, DB_PASSWORD, DB_NAME), which is how the Kubernetes deployment
    configures the app, then from db/config.ini for local development.
    """
    cfg = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    cfg.read(DB_CONFIG)
    section = "postgres" if cfg.has_section("postgres") else "mariadb"

    def setting(env: str, key: str, fallback: str | None = None) -> str:
        value = os.environ.get(env)
        if value:
            return value
        if cfg.has_option(section, key):
            return cfg.get(section, key)
        if fallback is None:
            raise RuntimeError(
                f"Database setting missing: set {env} or add '{key}' "
                f"to [{section}] in {DB_CONFIG}"
            )
        return fallback

    return {
        "host":     setting("DB_HOST", "host", "127.0.0.1"),
        "port":     int(setting("DB_PORT", "port", "5432")),
        "user":     setting("DB_USER", "user"),
        "password": setting("DB_PASSWORD", "password"),
        "dbname":   setting("DB_NAME", "database", "food_recipe_db"),
    }


def get_db():
    """Return a request-scoped psycopg2 connection."""
    if "db" not in g:
        g.db = psycopg2.connect(**_read_db_config())
    return g.db


def close_db(_=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def query(sql: str, params: tuple | list | None = None,
          fetch: str = "all") -> list[dict] | dict | None:
    """
    Execute SQL and return rows as dicts.

    fetch: "all" → list[dict]; "one" → dict | None; "none" → None.
    """
    conn = get_db()
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        if fetch == "one":
            row = cur.fetchone()
            return dict(row) if row else None
        if fetch == "none":
            return None
        return [dict(r) for r in cur.fetchall()]


# ---------------------------------------------------------------------------
# Flask app factory
# ---------------------------------------------------------------------------
def create_app() -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    # Session is used for the ingredient "shopping list" cart. The secret
    # only needs to be stable across server restarts during a session;
    # treat it like a low-stakes dev key.
    app.secret_key = os.environ.get(
        "FOOD_APP_SECRET",
        "dev-only-not-a-real-secret-replace-for-production",
    )

    # Tear down DB connection at end of every request.
    app.teardown_appcontext(close_db)

    # Register routes from the routes module.
    from . import routes  # noqa: F401  (registers handlers on `app` import side-effect free)
    routes.register(app)

    return app
