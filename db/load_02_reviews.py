"""
load_02_reviews.py
------------------
Load review rows from RAW_interactions.csv.

Streams the 1.1M-row file in chunks so peak memory stays low. Assumes
load_01_core.py has already populated app_user and recipe (both referenced by
the FKs on review). Rows referencing unknown user_id or recipe_id are
skipped with a warning count — this shouldn't happen if load_01 was run
against the same source files.

Usage:
  python load_02_reviews.py
  python load_02_reviews.py --sample 100000
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from loader_common import (
    banner, batched_insert, clean_str, connect, data_dir, load_config,
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--sample", type=int, default=0,
                    help="Load only the first N interaction rows.")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    batch = cfg.getint("loader", "batch_size", fallback=5000)
    ddir: Path = data_dir(cfg)
    fp = ddir / "RAW_interactions.csv"
    if not fp.exists():
        print(f"error: {fp} not found", file=sys.stderr)
        return 2

    banner("Reading RAW_interactions.csv (streaming)")
    conn = connect(cfg)
    cur = conn.cursor()

    # Pre-fetch valid IDs so we can skip orphans without relying on FK errors.
    # These are small enough to fit comfortably in memory.
    cur.execute("SELECT user_id FROM app_user")
    valid_users = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT recipe_id FROM recipe")
    valid_recipes = {r[0] for r in cur.fetchall()}
    print(f"  FK target sets: users={len(valid_users):,} "
          f"recipes={len(valid_recipes):,}", file=sys.stderr)

    sql = ("INSERT INTO review (user_id, recipe_id, date_submitted, rating, review)"
           " VALUES %s")

    total = 0
    skipped_fk = 0
    rows_read = 0
    try:
        for chunk in pd.read_csv(fp, chunksize=200_000):
            if args.sample:
                remaining = args.sample - rows_read
                if remaining <= 0:
                    break
                chunk = chunk.head(remaining)
            rows_read += len(chunk)

            rows = []
            for t in chunk.itertuples(index=False):
                uid = int(t.user_id)
                rid = int(t.recipe_id)
                if uid not in valid_users or rid not in valid_recipes:
                    skipped_fk += 1
                    continue
                rows.append((
                    uid, rid, t.date,
                    int(t.rating),
                    clean_str(t.review),
                ))
            if rows:
                total += batched_insert(cur, sql, iter(rows), batch,
                                        label="")
                print(f"  review: +{len(rows):,} (total {total:,})",
                      file=sys.stderr)
        conn.commit()
        banner(f"load_02_reviews complete: {total:,} rows "
               f"(skipped FK-orphans: {skipped_fk:,})")
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
