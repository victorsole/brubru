#!/usr/bin/env python3.12
"""
Hide the AMLA consultation that is stored twice because AMLA renamed its page.

28 Dec 2026: the "minimum base amount" address answers 301 to the "base amount" one, and both are
rows. The old row is pointed at the new one (superseded_by, migration 390): lists show one, both
ids still answer. Nothing is done unless the old address still redirects to the new one. Dry run by default.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.user_agent import BOT_UA  # noqa: E402

OLD_ID, NEW_ID = 15484138, 15540961


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def main(argv=None, *, conn=None, head=requests.head) -> int:
    ap = argparse.ArgumentParser(description="Point the renamed AMLA consultation at its new row.")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    conn = conn or connect()
    cur = conn.cursor()
    if not args.apply:
        cur.execute("SET TRANSACTION READ ONLY")
    cur.execute("SELECT id, public_url FROM economy_items WHERE id IN (%s, %s) AND body_code = 'amla' "
                "AND item_type = 'consultation'", (OLD_ID, NEW_ID))
    urls = dict(cur.fetchall())
    if set(urls) != {OLD_ID, NEW_ID}:
        conn.rollback()
        print(f"[ERROR] the two rows are not both there ({sorted(urls)}); nothing done")
        return 1
    got = head(urls[OLD_ID], headers={"User-Agent": BOT_UA}, allow_redirects=False, timeout=30)
    if got.status_code != 301 or got.headers.get("location") != urls[NEW_ID]:
        conn.rollback()
        print(f"[ERROR] the old address answers {got.status_code} {got.headers.get('location')}; nothing done")
        return 1
    if args.apply:
        cur.execute("UPDATE economy_items SET superseded_by = %s, updated_at = NOW() WHERE id = %s AND superseded_by IS NULL",
                    (NEW_ID, OLD_ID))
        conn.commit()
    conn.rollback()
    print(f"[DONE] {'APPLIED' if args.apply else 'DRY RUN'}: {OLD_ID} superseded by {NEW_ID}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
