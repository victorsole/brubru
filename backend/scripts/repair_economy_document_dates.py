#!/usr/bin/env python3.12
"""
economy_items dates stored as Brussels midnight, one day early (O307).

A source that states a day ("5 November") sometimes reached the table as 22:00 or 23:00 UTC of the
day before, and the API serves that earlier day. Victor, 27 Dec 2026: repair them and let them show
as changed to clients that sync. A row is repaired only when its stored instant is EXACTLY midnight
in Brussels: it becomes that date at 00:00 UTC, and fetched_at moves. The writers no longer store
the old form (services/scrapers/economy_common.brussels_day), or it would come back the next night.

  python3.12 scripts/repair_economy_document_dates.py                     # dry run (default)
  python3.12 scripts/repair_economy_document_dates.py --apply             # backup, then repair
  python3.12 scripts/repair_economy_document_dates.py --body commission --type state_aid_case
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SHIFTED = ("(document_date AT TIME ZONE 'Europe/Brussels')::time = '00:00' "
           "AND (document_date AT TIME ZONE 'UTC')::time <> '00:00'")
DAY = "((document_date AT TIME ZONE 'Europe/Brussels')::date::timestamp AT TIME ZONE 'UTC')"
BATCH = 2_000
ID_STEP = 50_000     # ids per query when a type cannot be counted in one (esma/financial_instrument)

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
                    f"FROM economy_items WHERE {where} AND {SHIFTED} ORDER BY id DESC LIMIT 5", (body, itype))
        sample = [(i, stored.isoformat(), day.isoformat()) for i, stored, day in cur.fetchall()]
    return {"body": body, "type": itype, "total": total, "shifted": shifted, "sample": sample}


def count_type_by_id(conn, body: str, itype: str) -> dict:
    """The same count, one id range at a time along the primary key, each in its own transaction.
    Keeps the shifted rows themselves, so the repair never needs the whole-type query either."""
    with conn.cursor() as cur:
        cur.execute("SELECT min(id), max(id) FROM economy_items")
        lo, hi = cur.fetchone()
    conn.rollback()
    total, rows, sample = 0, [], []
    for start in range(lo, hi + 1, ID_STEP):
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '60s'")
            cur.execute("SELECT id, document_date, (document_date AT TIME ZONE 'Europe/Brussels')::date, "
                        f"{SHIFTED} FROM economy_items "
                        "WHERE id >= %s AND id < %s AND body_code = %s AND item_type = %s",
                        (start, start + ID_STEP, body, itype))
            for item_id, stored, day, shifted in cur.fetchall():
                total += 1
                if shifted:
                    rows.append((item_id, stored.isoformat()))
                    sample = (sample + [(item_id, stored.isoformat(), day.isoformat())])[-5:]
        conn.rollback()
    return {"body": body, "type": itype, "total": total, "shifted": len(rows), "sample": sample,
            "rows": sorted(rows)}


def repair_type(conn, body: str, itype: str, folder: str, rows: list | None = None) -> int:
    """Back the rows up (file and log), then repair them in batches."""
    if rows is None:
        with conn.cursor() as cur:
            cur.execute("SELECT id, document_date FROM economy_items "
                        f"WHERE body_code = %s AND item_type = %s AND {SHIFTED} ORDER BY id", (body, itype))
            rows = [(i, d.isoformat()) for i, d in cur.fetchall()]
    path = os.path.join(folder, f"dates_{body}_{itype}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f)
    print(f"[INFO] backup of {len(rows):,} stored dates: {path}: {json.dumps(rows, separators=(',', ':'))}")
    done = 0
    for start in range(0, len(rows), BATCH):
        with conn.cursor() as cur:
            cur.execute(f"UPDATE economy_items SET document_date = {DAY}, fetched_at = now() "
                        f"WHERE id = ANY(%s) AND {SHIFTED}", ([i for i, _ in rows[start:start + BATCH]],))
            done += cur.rowcount
        conn.commit()
    return done


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--body")
    p.add_argument("--type")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="back up and repair (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    conn = psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))
    if not a.apply:
        conn.set_session(readonly=True)
    with conn.cursor() as cur:
        if a.body and a.type:
            pairs = [(a.body, a.type)]
        else:
            cur.execute(PAIRS)
            pairs = [pair for pair in cur.fetchall() if (not a.body or pair[0] == a.body) and (not a.type or pair[1] == a.type)]
    conn.rollback()
    folder = tempfile.mkdtemp(prefix="date_repair_") if a.apply else ""
    total, unread = 0, []
    for body, itype in pairs:
        try:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '300s'")
                r = count_type(cur, body, itype)
            conn.rollback()
        except psycopg2.errors.QueryCanceled:
            conn.rollback()
            print(f"[INFO] {body}/{itype}: too large for one count; reading by id ranges")
            try:
                r = count_type_by_id(conn, body, itype)
            except psycopg2.errors.QueryCanceled:
                conn.rollback()
                unread.append(f"{body}/{itype}")
                continue
        if not r["shifted"]:
            continue
        total += r["shifted"]
        print(f"[INFO] {body}/{itype}: {r['shifted']:,} of {r['total']:,}; sample id, stored, day: {r['sample']}")
        if a.apply:
            print(f"[OK] {body}/{itype}: {repair_type(conn, body, itype, folder, r.get('rows')):,} repaired")
    if unread:
        print(f"[ERROR] not counted in one query nor by id ranges, so not checked: {', '.join(unread)}")
    print(f"[OK] {total:,} rows of that form in {len(pairs)} types read"
          f"{'' if a.apply else '; dry run: nothing written'}")
    return 1 if unread else 0


if __name__ == "__main__":
    sys.exit(main())
