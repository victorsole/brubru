#!/usr/bin/env python3.12
"""
Date Cedefop's undated publications from their own pages (851 of 881 rows, 27 Dec 2026).

Each page states article:published_time. The site-migration stamp (27 and 30 November 2009) is not
a publication date and leaves the row undated. Only rows with no date are written: a date another
job stored is never changed. All pages are read first; the dates are printed as a histogram by day,
and a day holding more than 2% of them is taken for an unknown migration stamp and not written.
Dry run by default.

    python3.12 scripts/backfill_cedefop_publication_days.py --limit 30          # read and count
    python3.12 scripts/backfill_cedefop_publication_days.py --apply             # write
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.cedefop_content import cedefop_get, publication_day  # noqa: E402
from services.scrapers.economy_common import SourceBlocked  # noqa: E402

PACE_SECONDS = 2.0
STUB_CHARS = 40000      # Cedefop answers a short stub when it has had enough of us
MAX_FAILED = 5
STAMP_SHARE = 0.02      # a day holding more of the dated rows than this is a stamp, not a date
STAMP_FLOOR = 3         # in a small run 2% is less than one row: up to 3 on a day is ordinary

_SELECT = ("SELECT id, public_url FROM economy_items WHERE body_code = 'cedefop' AND item_type = 'publication' "
           "AND document_date IS NULL AND public_url ~ '/en/publications/[0-9]+$' ORDER BY id DESC LIMIT %s")
_UPDATE = "UPDATE economy_items SET document_date = %s WHERE id = %s AND document_date IS NULL"


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def main(argv=None, *, conn=None, get=cedefop_get, sleep=time.sleep) -> int:
    ap = argparse.ArgumentParser(description="Cedefop publication dates from their pages.")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=2000)
    args = ap.parse_args(argv)
    conn = conn or connect()
    cur = conn.cursor()
    if not args.apply:
        cur.execute("SET TRANSACTION READ ONLY")
    cur.execute(_SELECT, (args.limit,))
    rows = cur.fetchall()
    conn.rollback()
    undated = unreadable = failed = 0
    found = []
    for item_id, url in rows:
        sleep(PACE_SECONDS)
        try:
            r = get(url)
            if r is not None and len(r.text) < STUB_CHARS:
                raise SourceBlocked("cedefop: the short challenge page")
        except SourceBlocked as exc:       # a challenge ends the run: nothing is waited out (D12)
            unreadable += 1
            print(f"[SYNC_STATUS] degraded: stopped at a challenge after {len(found) + undated} pages ({exc})")
            break
        if r is None:
            unreadable += 1
            failed += 1
            if failed >= MAX_FAILED:
                print(f"[SYNC_STATUS] degraded: {failed} pages in a row not read")
                break
            continue
        failed = 0
        day = publication_day(r.text)
        if day is None:
            undated += 1
            continue
        found.append((day, item_id))
    days = Counter(day for day, _ in found)
    limit = max(STAMP_SHARE * len(found), STAMP_FLOOR)
    stamps = {day for day, n in days.items() if n > limit}
    for day, n in sorted(days.items()):
        print(f"[DAY] {day.date()} {n}" + ("  NOT WRITTEN (stamp)" if day in stamps else ""))
    write = [(day, item_id) for day, item_id in found if day not in stamps]
    if args.apply:
        for row in write:
            cur.execute(_UPDATE, row)
            conn.commit()
    print(f"[DONE] {'APPLIED' if args.apply else 'DRY RUN'}: rows={len(rows)} dated={len(found)} stamped={len(found) - len(write)} "
          f"no_date={undated} unreadable={unreadable}")
    return 1 if rows and not (found or undated) else 0


if __name__ == "__main__":
    sys.exit(main())
