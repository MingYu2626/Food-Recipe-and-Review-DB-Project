"""
loader_common.py
----------------
Shared helpers for the Food Recipe DB loaders (PostgreSQL edition):

- config parsing (db/config.ini)
- PostgreSQL connection factory (psycopg2)
- safe parsing of the Python-repr list strings used in RAW_recipes
  (tags, ingredients, steps, nutrition)
- chunked bulk-insert helper using psycopg2.extras.execute_values
  (~10× faster than executemany for big batches)

The loaders (load_01_core.py, load_02_reviews.py, load_03_pp.py) import from
this module. All are transactional: they commit on success, otherwise roll
back. Re-running the loaders against an already-populated schema will hit
PK conflicts — re-apply schema.sql for a clean slate first.
"""
from __future__ import annotations

import ast
import configparser
import math
import re
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Sequence


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
DEFAULT_CONFIG = Path(__file__).resolve().parent / "config.ini"
EXAMPLE_CONFIG = Path(__file__).resolve().parent / "config.example.ini"


def load_config(path: str | None = None) -> configparser.ConfigParser:
    """Load config.ini, falling back to config.example.ini for demos."""
    cfg = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    target = Path(path) if path else DEFAULT_CONFIG
    if not target.exists():
        if EXAMPLE_CONFIG.exists():
            sys.stderr.write(
                f"[warn] {target} not found; using {EXAMPLE_CONFIG}. "
                "Copy the example to config.ini and edit for your env.\n"
            )
            target = EXAMPLE_CONFIG
        else:
            raise FileNotFoundError(target)
    cfg.read(target)
    return cfg


def data_dir(cfg: configparser.ConfigParser) -> Path:
    """Resolve the CSV data directory, relative to db/ if not absolute."""
    raw = cfg.get("paths", "data_dir", fallback="..")
    p = Path(raw)
    if not p.is_absolute():
        p = (Path(__file__).resolve().parent / p).resolve()
    return p


# ---------------------------------------------------------------------------
# DB connection
# ---------------------------------------------------------------------------
def connect(cfg: configparser.ConfigParser):
    """
    Return a DB-API connection to PostgreSQL via psycopg2.

    Reads the [postgres] section of config.ini. Falls back to the legacy
    [mariadb] section if [postgres] is missing, so an in-place upgrade of
    config.ini still works during the migration.
    """
    section = "postgres" if cfg.has_section("postgres") else "mariadb"
    host = cfg.get(section, "host", fallback="127.0.0.1")
    port = cfg.getint(section, "port", fallback=5432)
    user = cfg.get(section, "user")
    pwd  = cfg.get(section, "password")
    db   = cfg.get(section, "database", fallback="food_recipe_db")

    try:
        import psycopg2  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "psycopg2 is required. Install it with:\n"
            "    pip install psycopg2-binary"
        ) from e

    return psycopg2.connect(
        host=host, port=port, user=user, password=pwd,
        dbname=db,
    )


# ---------------------------------------------------------------------------
# Parsing helpers (the CSVs store lists as Python-repr strings)
# ---------------------------------------------------------------------------
def parse_py_list(raw: Any) -> list:
    """
    ast.literal_eval the "['a','b',…]" strings found in RAW_recipes.
    Returns an empty list on NaN / empty / malformed input.
    """
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, float) and math.isnan(raw):
        return []
    s = str(raw).strip()
    if not s or s == "nan":
        return []
    try:
        val = ast.literal_eval(s)
        return list(val) if isinstance(val, (list, tuple)) else []
    except (ValueError, SyntaxError):
        return []


# Postgres TEXT/VARCHAR cannot contain NUL bytes (\x00). Strip them defensively.
_NUL_RE = re.compile("\x00")


def clean_str(s: Any, max_len: int | None = None) -> str | None:
    """Normalize a string cell: strip, drop NaN/NULs, optional truncation."""
    if s is None:
        return None
    if isinstance(s, float) and math.isnan(s):
        return None
    out = _NUL_RE.sub("", str(s)).strip()
    if not out:
        return None
    if max_len is not None and len(out) > max_len:
        out = out[:max_len]
    return out


# Tag substrings that indicate a dietary-filter category. Flag is_dietary=TRUE
# on Tag rows that match any of these. Broad but deliberately conservative.
DIETARY_TAG_KEYWORDS: tuple[str, ...] = (
    "vegetarian", "vegan", "gluten-free", "dairy-free", "lactose",
    "low-sodium", "low-salt", "low-carb", "low-fat", "low-calorie",
    "low-cholesterol", "low-protein", "sugar-free", "no-sugar",
    "kosher", "halal", "pescatarian", "paleo", "keto", "whole30",
    "nut-free", "egg-free", "soy-free", "wheat-free", "free-of-",
    "dietary",  # generic dietary umbrella tag in source
)


def is_dietary_tag(name: str) -> bool:
    n = name.lower()
    return any(kw in n for kw in DIETARY_TAG_KEYWORDS)


# ---------------------------------------------------------------------------
# Bulk insert with progress reporting
# ---------------------------------------------------------------------------
def batched_insert(
    cur,
    sql: str,
    rows: Iterable[Sequence[Any]],
    batch_size: int = 5000,
    label: str = "",
) -> int:
    """
    Stream `rows` into Postgres in chunks of `batch_size`.

    `sql` MUST be in psycopg2.extras.execute_values form, with the literal
    string `%s` (singular) where the values list goes. Example:

        "INSERT INTO recipe (recipe_id, name, ...) VALUES %s"

    Returns total rows inserted.
    """
    from psycopg2.extras import execute_values  # type: ignore

    batch: list[Sequence[Any]] = []
    total = 0
    t0 = time.time()
    for row in rows:
        batch.append(tuple(row))
        if len(batch) >= batch_size:
            execute_values(cur, sql, batch, page_size=batch_size)
            total += len(batch)
            batch.clear()
            if label:
                dt = time.time() - t0
                rate = total / dt if dt else 0
                print(f"  {label}: {total:>10,} rows  ({rate:,.0f}/s)",
                      file=sys.stderr)
    if batch:
        execute_values(cur, sql, batch, page_size=batch_size)
        total += len(batch)
    if label:
        dt = time.time() - t0
        print(f"  {label}: done, {total:,} rows in {dt:.1f}s", file=sys.stderr)
    return total


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
def banner(msg: str) -> None:
    bar = "=" * max(60, len(msg) + 4)
    print(f"\n{bar}\n  {msg}\n{bar}", file=sys.stderr)
