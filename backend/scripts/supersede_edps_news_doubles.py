#!/usr/bin/env python3.12
"""
Hide the older row of an EDPS news item that is now also held under its canonical URL.

The EDPS reader now stores /press-news/news/YYYY/<slug>. Older rows hold the same items under a
listing anchor, a blog or newsletter page or an event site. An older row with the same title, dated
within three days, is pointed at the canonical row (superseded_by, migration 390): lists show one,
both ids still answer, nothing is deleted. Dry run by default; --apply backs the rows up first.

Run after the EDPS news sync has stored the canonical rows.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

CANONICAL = re.compile(r"/press-publications/press-news/news/\d{4}/[^/?#\s]+$")
# Rows with a fault of their own (a wrong title, a malformed URL): reported to be repaired, never matched.
NOT_FOR_MATCHING = {15263492, 16462783}
MAX_DAYS = 3                    # "New EDPS Newsletter out now" comes back every issue
BACKUPS = Path.home() / ".brubru_backups"

_ROWS = ("SELECT id, public_url, title, document_date, length(coalesce(body_txt, '')) FROM economy_items "
         "WHERE body_code = 'edps' AND item_type = 'news' AND removed_at IS NULL{live} ORDER BY id")
_HAS_COLUMN = ("SELECT 1 FROM information_schema.columns WHERE table_name = 'economy_items' "
               "AND column_name = 'superseded_by'")
_BACKUP = "SELECT to_jsonb(e) - 'search_vector' FROM economy_items e WHERE id = ANY(%s) ORDER BY id"
_UPDATE = "UPDATE economy_items SET superseded_by = %s WHERE id = %s AND superseded_by IS NULL"


def title_key(title: str) -> str:
    """The title without its quotes and the "Blogpost" label; punctuation stays (two Data
    Protection Day items differ only by a colon and a dash)."""
    t = " ".join((title or "").replace("\u2019", "'").replace("\u2018", "'").casefold().split())
    t = t.strip("'\" ")
    t = re.sub(r"^blogpost\s*-\s*|\s*-\s*blogpost$", "", t)
    return t.strip("'\" ")


def match(rows) -> tuple[list[tuple], list[tuple]]:
    """([(old, new)], [(old, why not)]) for rows (id, url, title, date, text length)."""
    canonical: dict[str, list] = {}
    for row in rows:
        if CANONICAL.search(row[1] or ""):
            canonical.setdefault(title_key(row[2]), []).append(row)
    pairs, held = [], []
    for old in rows:
        if CANONICAL.search(old[1] or "") or old[0] in NOT_FOR_MATCHING:
            continue
        near = [n for n in canonical.get(title_key(old[2]), [])
                if old[3] and n[3] and abs((old[3] - n[3]).days) <= MAX_DAYS]
        if not near:
            continue
        if len(near) > 1:
            held.append((old, f"{len(near)} canonical rows fit: {[n[0] for n in near]}"))
        elif old[4] > near[0][4]:       # hiding the fuller text would take it out of the lists
            held.append((old, f"canonical row {near[0][0]} has {near[0][4]} characters and this one has {old[4]}"))
        else:
            pairs.append((old, near[0]))
    return pairs, held


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def main(argv=None, *, conn=None, backups: Path = BACKUPS) -> int:
    ap = argparse.ArgumentParser(description="Supersede EDPS news doubles.")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    conn = conn or connect()
    cur = conn.cursor()
    if not args.apply:
        cur.execute("SET TRANSACTION READ ONLY")
    cur.execute(_HAS_COLUMN)
    column = bool(cur.fetchone())
    if args.apply and not column:
        print("[ERROR] economy_items.superseded_by is missing: apply migration 390 first")
        return 1
    cur.execute(_ROWS.format(live=" AND superseded_by IS NULL" if column else ""))
    rows = cur.fetchall()
    canonical = sum(bool(CANONICAL.search(r[1] or "")) for r in rows)
    pairs, held = match(rows)
    for old, new in pairs:
        print(f"[PAIR] {old[0]} -> {new[0]} | {old[4]} -> {new[4]} characters | {old[2][:70]}\n       {old[1]}")
    for old, why in held:
        print(f"[HELD] {old[0]} | {why} | {old[2][:70]}")
    print(f"[INFO] {len(rows)} rows, {canonical} canonical, {len(pairs)} pairs, {len(held)} held")
    if not canonical:
        print("[ERROR] no canonical row is stored yet: run the EDPS news sync first")
        conn.rollback()
        return 1
    written = 0
    if args.apply and pairs:
        cur.execute(_BACKUP, ([old[0] for old, _ in pairs],))
        saved = [r[0] for r in cur.fetchall()]
        backups.mkdir(parents=True, exist_ok=True)
        path = backups / f"edps_news_doubles_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
        path.write_text(json.dumps(saved, ensure_ascii=False, default=str))
        print(f"[OK] {len(saved)} rows backed up to {path}")
        for old, new in pairs:
            cur.execute(_UPDATE, (new[0], old[0]))
            written += cur.rowcount
        conn.commit()
    conn.rollback()
    print(f"[DONE] {'APPLIED' if args.apply else 'DRY RUN'}: {written if args.apply else len(pairs)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
