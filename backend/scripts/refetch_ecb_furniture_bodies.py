#!/usr/bin/env python3.12
"""
Read again the ECB press pages whose stored body is the site's menus (B243).

94 rows written on 29 Dec 2026 hold the 1,576 characters of the ECB site's skip links, search box and
cookie banner: the list of other items before <main> took the article with it. Only the ids given are
looked at, and of those only the rows still holding that text; a page that does not give a real body is
left as it is. Dry run by default; --apply backs up every row first.

    python3.12 -m scripts.refetch_ecb_furniture_bodies --ids-file ids.json [--apply] [--sample 3]

ids.json is a list of ids, or of rows whose first field is the id.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.news.page_widgets import is_site_furniture  # noqa: E402
from services.scrapers import economy_common as ec  # noqa: E402

BACKUPS = Path.home() / ".brubru_tools" / "backups"
PACE_SECONDS = 1.2
MIN_BODY = 500
_SELECT = ("SELECT id, public_url, body_txt, body_html, updated_at FROM economy_items "
           "WHERE id = ANY(%s) AND body_code = 'ecb' AND body_txt LIKE 'Skip to:%%' ORDER BY id")
_UPDATE = ("UPDATE economy_items SET body_txt = %s, body_html = %s, updated_at = NOW() "
           "WHERE id = %s AND body_txt LIKE 'Skip to:%%'")


def connect():
    import psycopg2
    return psycopg2.connect(os.environ["DATABASE_URL"].replace("postgresql+psycopg2://", "postgresql://"))


def read_rows(ids: list[int], conn_of) -> list[tuple]:
    """One short read-only session, closed before any page is asked for."""
    conn = conn_of()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(_SELECT, (ids,))
        rows = cur.fetchall()
        conn.rollback()
        return rows
    finally:
        conn.close()


def fetch(rows, *, detail=ec.fetch_detail, pause=time.sleep) -> tuple[list, list]:
    """([(row, text, html)] with a real body, [(url, why)] without)."""
    good, bad = [], []
    for i, row in enumerate(rows):
        if i:
            pause(PACE_SECONDS)
        text, html, _kind = detail(row[1])
        text, html = ec.clean(text), ec.clean(html)
        if not text:
            bad.append((row[1], "no body read"))
        elif is_site_furniture(text):
            bad.append((row[1], "site furniture again"))
        elif len(text) < MIN_BODY:
            bad.append((row[1], f"only {len(text)} characters"))
        else:
            good.append((row, text, html))
    return good, bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Read the ECB furniture bodies again.")
    ap.add_argument("--ids-file", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--sample", type=int, default=0)
    args = ap.parse_args(argv)
    ids = [r[0] if isinstance(r, list) else r for r in json.loads(Path(args.ids_file).read_text())]
    rows = read_rows(ids, connect)
    print(f"[INFO] ids given {len(ids)}, still holding the menus {len(rows)}", flush=True)
    good, bad = fetch(rows)
    sizes = sorted(len(t) for _, t, _ in good)
    if sizes:
        print(f"[INFO] real body: {len(good)}; characters min {sizes[0]:,}, quartile {sizes[len(sizes) // 4]:,}, "
              f"median {sizes[len(sizes) // 2]:,}, three quarters {sizes[3 * len(sizes) // 4]:,}, max {sizes[-1]:,}; "
              f"text+html bytes {sum(len(t.encode()) + len((h or '').encode()) for _, t, h in good):,}")
    print(f"[INFO] without a real body: {len(bad)}")
    for url, why in bad:
        print(f"[WARN] {why}: {url}")
    step = max(len(good) // args.sample, 1) if args.sample else 0
    for row, text, _ in good[::step][:args.sample] if step else []:
        print(f"--- {row[0]} {row[1]}\nHEAD: {text[:350]!r}\nTAIL: {text[-350:]!r}")
    if args.sample and good:
        row, text, _ = min(good, key=lambda g: len(g[1]))
        print(f"--- shortest {row[0]} {row[1]}\n{text!r}")
    if not args.apply:
        print("[DONE] dry run: nothing written")
        return 0
    BACKUPS.mkdir(parents=True, exist_ok=True)
    path = BACKUPS / f"ecb_furniture_before_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.csv"
    csv.field_size_limit(10_000_000)
    with path.open("w", newline="") as fh:
        out = csv.writer(fh)
        out.writerow(["id", "public_url", "body_txt", "body_html", "updated_at"])
        out.writerows(rows)
    print(f"[INFO] backup: {path}")
    conn = connect()
    changed = 0
    try:
        cur = conn.cursor()
        for i, (row, text, html) in enumerate(good, 1):
            cur.execute(_UPDATE, (text, html, row[0]))
            changed += max(cur.rowcount, 0)
            if i % 25 == 0:
                conn.commit()
                time.sleep(1)
        conn.commit()
    finally:
        conn.close()
    print(f"[DONE] APPLIED: {changed} row(s) rewritten")
    return 0


if __name__ == "__main__":
    sys.exit(main())
