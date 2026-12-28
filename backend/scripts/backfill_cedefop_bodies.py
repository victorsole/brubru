#!/usr/bin/env python3.12
"""
Give Cedefop's title-only news, publications and events their text (about 2,000 rows, 27 Dec 2026).

The nightly job reads the pages of what the listings show now; this reads the stock. Only rows
with under 200 characters of text are read, and a text is written only if longer than what is
held. Dry run by default; stops at the first challenge (its anti-bot stub included).
with_text counts pages that gave text; written counts rows changed (a text no longer than the one
held changes nothing). The order is keyed on the day: a second run on the same day reads the same
rows first, so the next pages are read on another day.

ORDER (production): 1. the dates (backfill_cedefop_publication_days.py --apply for publications,
backfill_event_dates.py --body cedefop for events: 632 publications and 888 events of the title-only
rows are undated, some from 2005); 2. one retention run, which removes what is older than 2019;
3. this script, about 700 pages a run at --max-seconds 1500, so 3 runs.

    python3.12 scripts/backfill_cedefop_bodies.py --limit 40                    # read and count
    python3.12 scripts/backfill_cedefop_bodies.py --apply --max-seconds 1500    # write, resumable
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.cedefop_content import STUB_CHARS, cedefop_get, page_body  # noqa: E402
from services.scrapers.economy_common import SourceBlocked  # noqa: E402

PACE_SECONDS = 2.0
MAX_FAILED = 5

# md5 order: rows whose page holds no text stay short, and must not sit at the front of every run.
_SELECT = ("SELECT id, public_url FROM economy_items WHERE body_code = 'cedefop' AND item_type = ANY(%s) "
           "AND length(coalesce(body_txt, '')) < 200 AND public_url ~ '/en/(publications/[0-9]+|news/[^/?]+|events/[^/?]+)$' "
           "ORDER BY md5(id::text || to_char(now(), 'IYYY-IDDD')) LIMIT %s")
_UPDATE = ("UPDATE economy_items SET body_txt = %s, body_html = %s, source_kind = 'html', fetched_at = now() "
           "WHERE id = %s AND length(coalesce(body_txt, '')) < %s")


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def main(argv=None, *, conn=None, get=cedefop_get, sleep=time.sleep) -> int:
    ap = argparse.ArgumentParser(description="Text for Cedefop's title-only rows.")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--type", action="append", choices=["news", "publication", "event"], help="repeatable; default all")
    ap.add_argument("--limit", type=int, default=3000)
    ap.add_argument("--max-seconds", type=float, default=0, help="stop after this long; the rest waits")
    args = ap.parse_args(argv)
    conn = conn or connect()
    cur = conn.cursor()
    if not args.apply:
        cur.execute("SET TRANSACTION READ ONLY")
    cur.execute(_SELECT, (args.type or ["news", "publication", "event"], args.limit))
    rows = cur.fetchall()
    conn.rollback()
    started = time.monotonic()
    text_found = written = no_text = unreadable = failed = read = 0
    for item_id, url in rows:
        if args.max_seconds and time.monotonic() - started >= args.max_seconds:
            break
        sleep(PACE_SECONDS)
        read += 1
        try:
            r = get(url)
            if r is not None and len(r.text) < STUB_CHARS:
                raise SourceBlocked("cedefop: the short challenge page")
        except SourceBlocked as exc:       # a challenge ends the run: nothing is waited out (D12)
            unreadable += 1
            print(f"[SYNC_STATUS] degraded: stopped at a challenge after {read} pages ({exc})")
            break
        if r is None:
            unreadable += 1
            failed += 1
            if failed >= MAX_FAILED:
                print(f"[SYNC_STATUS] degraded: {failed} pages in a row not read")
                break
            continue
        failed = 0
        text, html = page_body(r.text)
        if not text:
            no_text += 1
            continue
        text_found += 1
        if args.apply:
            cur.execute(_UPDATE, (text, html, item_id, len(text)))
            written += max(cur.rowcount, 0)   # 0: the text is no longer than the one held
            conn.commit()
    print(f"[DONE] {'APPLIED' if args.apply else 'DRY RUN'}: rows={len(rows)} read={read} with_text={text_found} "
          f"written={written} no_text={no_text} unreadable={unreadable} not_reached={len(rows) - read}")
    return 1 if read and not (text_found + no_text) else 0


if __name__ == "__main__":
    sys.exit(main())
