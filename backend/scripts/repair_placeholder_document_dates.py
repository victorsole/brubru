#!/usr/bin/env python3.12
"""
Empty the stored "no date" placeholders (year 9999, 1900-01-01) in economy_items.document_date.

106 rows on 27 Dec 2026: esma/financial_instrument 105, euipo/trademark 1. A 9999 date sorted first
in the list. The source's own line stays in body_txt. A real old date (a 1922 first trading date)
is not touched. The upsert keeps a stored date over an empty one, so the writer fix alone would
leave these. Dry run by default; --apply backs the rows up to the log and writes.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TYPES = ("financial_instrument", "trademark")
PLACEHOLDER = ("item_type = %s AND (document_date >= '9999-01-01' OR (document_date >= '1899-12-31 00:00+00' "
               "AND document_date < '1900-01-02 00:00+00' "
               "AND (document_date AT TIME ZONE 'Europe/Brussels')::date = '1900-01-01'))")


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def main(argv=None, *, conn=None) -> int:
    ap = argparse.ArgumentParser(description="Empty placeholder dates.")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    conn = conn or connect()
    cur = conn.cursor()
    if not args.apply:
        cur.execute("SET TRANSACTION READ ONLY")
    total = 0
    for item_type in TYPES:
        cur.execute(f"SELECT id, document_date::text FROM economy_items WHERE {PLACEHOLDER} ORDER BY id",
                    (item_type,))
        rows = cur.fetchall()
        total += len(rows)
        print(f"[INFO] {item_type}: {len(rows)} rows: {json.dumps([list(r) for r in rows])}")
        if args.apply and rows:
            cur.execute("UPDATE economy_items SET document_date = NULL, fetched_at = now() WHERE id = ANY(%s)",
                        ([i for i, _ in rows],))
            conn.commit()
    conn.rollback()
    print(f"[DONE] {'APPLIED' if args.apply else 'DRY RUN'}: {total} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
