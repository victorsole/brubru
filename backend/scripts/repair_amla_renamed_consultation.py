#!/usr/bin/env python3.12
"""
Hide the AMLA rows stored twice because AMLA renamed their pages.

28 Dec 2026: the "minimum base amount" consultation address answers 301 to the "base amount" one, and
29 Dec two news addresses answer 301 to their retitled ones; old and new are all rows. Each old row is
pointed at the new one (superseded_by, migration 390): lists show one, both ids still answer. Nothing
at all is done unless every old address still redirects to its new one. Dry run by default.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import requests
from urllib.parse import urljoin

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.user_agent import BOT_UA  # noqa: E402

PAIRS = (   # (old id, new id, item type)
    (15484138, 15540961, "consultation"),
    (17051235, 18196039, "news"),       # "findings on the Central Contact Point framework" -> "report on ..."
    (15699631, 16596714, "news"),       # "Getting ready for AI: ... ESMA Data Day" -> "Supervision & AI: ..."
)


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
    changed = 0
    for old, new, item_type in PAIRS:
        cur.execute("SELECT id, public_url FROM economy_items WHERE id IN (%s, %s) AND body_code = 'amla' "
                    "AND item_type = %s", (old, new, item_type))
        urls = dict(cur.fetchall())
        if not {old, new} <= set(urls):
            conn.rollback()
            print(f"[ERROR] {old} and {new} are not both there ({sorted(urls)}); nothing done")
            return 1
        got = head(urls[old], headers={"User-Agent": BOT_UA}, allow_redirects=False, timeout=30)
        location = got.headers.get("location")
        if got.status_code != 301 or urljoin(urls[old], location or "") != urls[new]:
            conn.rollback()
            print(f"[ERROR] {urls[old]} answers {got.status_code} {location}; nothing done")
            return 1
        if args.apply:
            cur.execute("UPDATE economy_items SET superseded_by = %s, updated_at = NOW() "
                        "WHERE id = %s AND superseded_by IS NULL", (new, old))
            changed += max(cur.rowcount, 0)
        print(f"[INFO] {old} -> {new} ({item_type}): old address 301 to the new one")
    if args.apply:
        conn.commit()
    conn.rollback()
    print(f"[DONE] APPLIED: {changed} row(s) changed" if args.apply
          else f"[DONE] DRY RUN: {len(PAIRS)} old row(s) would be superseded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
