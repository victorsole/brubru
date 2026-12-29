#!/usr/bin/env python3.12
"""
Take the site banner and the press-contact block out of the ESM rows already stored.

Until 29 Dec 2026 every ESM body began with a banner and ended with names, telephone numbers and
e-mail addresses. economy_sync keeps the longer of two bodies, so reading the pages again would not
replace them: the stored HTML is cleaned here with the reader's own clean_esm, and nothing is read
from ESM. Dry run by default; --apply writes a backup of every row it changes first.

    python3.12 -m scripts.reclean_esm_bodies [--apply] [--sample 5]
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.economy_esm import clean_esm  # noqa: E402

BACKUPS = Path.home() / ".brubru_tools" / "backups"
_PERSONAL = re.compile(r"\+352[\d ]{6,}|[\w.\-]+@esm\.europa\.eu")
_SELECT = ("SELECT id, item_type, public_url, summary, body_txt, body_html FROM economy_items "
           "WHERE body_code = 'esm' AND (body_txt IS NOT NULL OR summary IS NOT NULL) ORDER BY id")
_UPDATE = ("UPDATE economy_items SET body_txt = %s, body_html = %s, summary = %s, updated_at = NOW() "
           "WHERE id = %s")


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def plan(rows) -> tuple[list, dict]:
    """The rows whose stored text changes, and what the cleaned texts still hold."""
    changes, left = [], {"personal": [], "banner": [], "emptied": []}
    for row_id, item_type, url, summary, txt, html in rows:
        new_txt, new_html = clean_esm(txt, html) if txt else (txt, html)
        new_summary = summary
        if summary and "Safety measures concerning" in summary:
            new_summary = (new_txt or "")[:300] or None
        if txt and not new_txt:
            left["emptied"].append(url)
        if new_txt and _PERSONAL.search(new_txt):
            left["personal"].append(url)
        if new_txt and "Safety measures concerning" in new_txt:
            left["banner"].append(url)
        if (new_txt, new_summary) != (txt, summary):
            changes.append((row_id, item_type, url, (summary, txt, html), (new_summary, new_txt, new_html)))
    return changes, left


def main(argv=None, *, conn=None) -> int:
    ap = argparse.ArgumentParser(description="Clean the stored ESM bodies.")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--sample", type=int, default=0)
    args = ap.parse_args(argv)
    conn = conn or connect()
    cur = conn.cursor()
    if not args.apply:
        cur.execute("SET TRANSACTION READ ONLY")
    cur.execute(_SELECT)
    rows = cur.fetchall()
    changes, left = plan(rows)
    size = lambda k: sum(len((c[k][1] or "").encode()) for c in changes)  # noqa: E731
    print(f"[INFO] esm rows read {len(rows)}, to change {len(changes)}, text {size(3):,} -> {size(4):,} bytes, "
          f"under 500 characters after {sum(len(c[4][1] or '') < 500 for c in changes)}")
    print(f"[INFO] still holding a telephone number or ESM address: {len(left['personal'])}; "
          f"banner: {len(left['banner'])}; left with no text: {len(left['emptied'])}")
    for name, urls in left.items():
        for url in urls[:5]:
            print(f"[INFO]   {name}: {url}")
    for _, item_type, url, old, new in changes[:args.sample]:
        flat = " ".join((new[1] or "").split())
        print(f"SAMPLE {item_type} {url}\n   {len(old[1] or '')} -> {len(new[1] or '')} head: {flat[:100]}\n   tail: {flat[-100:]}")
    if not args.apply:
        conn.rollback()
        print("[DONE] dry run: nothing written")
        return 0
    if changes:
        BACKUPS.mkdir(parents=True, exist_ok=True)
        path = BACKUPS / f"esm_bodies_before_reclean_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.csv"
        with path.open("w", newline="", encoding="utf-8") as fh:
            out = csv.writer(fh)
            out.writerow(["id", "summary", "body_txt", "body_html"])
            out.writerows([c[0], *c[3]] for c in changes)
        print(f"[INFO] backup: {path}")
    for n, (row_id, _, _, _, new) in enumerate(changes, 1):
        cur.execute(_UPDATE, (new[1], new[2], new[0], row_id))
        if n % 50 == 0:
            conn.commit()
    conn.commit()
    print(f"[DONE] APPLIED: {len(changes)} row(s) rewritten")
    return 0


if __name__ == "__main__":
    sys.exit(main())
