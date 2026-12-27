#!/usr/bin/env python3.12
"""
DRY RUN ONLY: economy_items dates stored as a local midnight, one day early.

A source that states a day ("5 November") sometimes reached the table as 22:00 or 23:00 UTC of the
day before (midnight in Brussels), and the API serves that earlier day. This lists, per
(body_code, item_type), how many rows have that form and the day each would get (the Brussels day,
at 00:00 UTC). It writes nothing and has no apply: repairing stored dates waits for Victor's
decision, and a type is only repairable once its source is confirmed to state a day, not a time.

  python3.12 scripts/repair_economy_document_dates.py            # every type that has any
  python3.12 scripts/repair_economy_document_dates.py --type state_aid_case --body commission
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Sources read on 27 Dec 2026 and found to state a plain day.
DATE_ONLY = {("commission", "state_aid_case"), ("commission", "dma_case"), ("council", "sanctions_regime")}

SHIFTED = ("document_date = date_trunc('day', document_date AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' "
           "+ interval '22 hours' OR document_date = date_trunc('day', document_date AT TIME ZONE 'UTC') "
           "AT TIME ZONE 'UTC' + interval '23 hours'")

# The (body, type) pairs, hopping along the (body_code, item_type, public_url) index.
PAIRS = """
WITH RECURSIVE p AS (
  (SELECT body_code, item_type FROM economy_items ORDER BY body_code, item_type LIMIT 1)
  UNION ALL
  SELECT n.body_code, n.item_type FROM p, LATERAL (
    SELECT body_code, item_type FROM economy_items
     WHERE (body_code, item_type) > (p.body_code, p.item_type) ORDER BY body_code, item_type LIMIT 1) n)
SELECT body_code, item_type FROM p
"""


def count_type(cur, body: str, itype: str) -> dict:
    where = "body_code = %s AND item_type = %s"
    cur.execute(f"SELECT count(*), count(*) FILTER (WHERE {SHIFTED}) FROM economy_items WHERE {where}", (body, itype))
    total, shifted = cur.fetchone()
    sample = []
    if shifted:
        cur.execute("SELECT id, document_date, (document_date AT TIME ZONE 'Europe/Brussels')::date "
                    f"FROM economy_items WHERE {where} AND ({SHIFTED}) ORDER BY id DESC LIMIT 5", (body, itype))
        sample = [(i, stored.isoformat(), day.isoformat()) for i, stored, day in cur.fetchall()]
    return {"body": body, "type": itype, "total": total, "shifted": shifted, "sample": sample}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--body")
    p.add_argument("--type")
    p.add_argument("--dry-run", action="store_true", help="the only mode")
    a = p.parse_args()
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    conn = psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))
    conn.set_session(readonly=True, autocommit=True)
    with conn.cursor() as cur:
        cur.execute("SET statement_timeout = '60s'")
        if a.body and a.type:
            pairs = [(a.body, a.type)]
        else:
            cur.execute(PAIRS)
            pairs = [pair for pair in cur.fetchall() if (not a.body or pair[0] == a.body) and (not a.type or pair[1] == a.type)]
        total = 0
        for body, itype in pairs:
            try:
                r = count_type(cur, body, itype)
            except psycopg2.errors.QueryCanceled:
                print(f"[ERROR] {body}/{itype}: count not finished in 60 s (not checked)")
                continue
            if r["shifted"]:
                total += r["shifted"]
                mark = "source states a day" if (body, itype) in DATE_ONLY else "source NOT checked"
                print(f"[INFO] {body}/{itype}: {r['shifted']:,} of {r['total']:,} ({mark}); "
                      f"sample id, stored, day: {r['sample']}")
    print(f"[OK] dry run: {total:,} rows of that form in {len(pairs)} types read; nothing written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
