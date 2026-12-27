#!/usr/bin/env python3.12
"""
Hide EIGE's "?language_content_entity=en" rows that repeat a row stored without the query.

24 on 27 Dec 2026: one page, two rows. The row with the query is pointed at its twin
(superseded_by, migration 390): lists show one, both ids still answer. Dry run by default.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_PAIRS = ("SELECT e.id, o.id FROM economy_items e JOIN economy_items o ON o.body_code = 'eige' "
          "AND o.item_type = e.item_type AND o.public_url = split_part(e.public_url, '?', 1) "
          "WHERE e.body_code = 'eige' AND e.public_url LIKE '%%?language\\_content\\_entity=%%' ORDER BY e.id")


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def main(argv=None, *, conn=None) -> int:
    ap = argparse.ArgumentParser(description="Point EIGE query twins at their row.")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    conn = conn or connect()
    cur = conn.cursor()
    if not args.apply:
        cur.execute("SET TRANSACTION READ ONLY")
    cur.execute(_PAIRS, ())
    pairs = cur.fetchall()
    print(f"[INFO] {len(pairs)} twins: {pairs}")
    if args.apply:
        for old, kept in pairs:
            cur.execute("UPDATE economy_items SET superseded_by = %s WHERE id = %s AND superseded_by IS NULL",
                        (kept, old))
        conn.commit()
    conn.rollback()
    print(f"[DONE] {'APPLIED' if args.apply else 'DRY RUN'}: {len(pairs)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
