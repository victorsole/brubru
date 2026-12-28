"""One row per ECCC Governing Board member (28 Dec 2026).

The reader keyed each member on the address of their declaration file, which changes when the
declaration is signed again: the list served 102 "current" rows for a board of 62. This script
reads the board page as the reader does, and for each person keeps the oldest row (its id stays
the one clients hold), moves it to the member's stable address, marks the other rows as replaced
by it (superseded_by), and marks as removed (removed_at) the rows of people the page no longer
lists. Nothing is deleted.

Dry run by default; `--apply` writes. Run it after the deploy that carries the reader change,
before or after the next economy sync: either order ends in the same rows.

    python3.12 -m scripts.reconcile_eccc_board [--apply]
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.economy_eccc import ingest_eccc_governing_board, member_url  # noqa: E402

_ROWS = ("SELECT id, title, public_url, removed_at IS NOT NULL, superseded_by IS NOT NULL FROM economy_items "
         "WHERE body_code = 'eccc' AND item_type = 'governing_board' ORDER BY id")
# Fewer members than this means the page was not read, not that the board shrank: one seat per
# member state is 27.
MIN_MEMBERS = 27
_TITLE = re.compile(r"^(?P<country>[^:]+):\s*(?P<name>.*?)(?:\s*\([^()]*\))?$")


def key_of(title: str) -> str | None:
    """The member address a stored title stands for; None if the title is not 'Country: Name (role)'."""
    m = _TITLE.match((title or "").strip())
    return member_url(m["country"].strip(), m["name"]) if m and m["name"] else None


def plan(rows, current: set[str]) -> dict:
    """rows: (id, title, public_url, removed, superseded). current: member addresses on the page."""
    people: dict[str, list] = {}
    unreadable = []
    for row in rows:
        k = key_of(row[1])
        (people.setdefault(k, []) if k else unreadable).append(row)
    repoint, supersede, remove, restore = [], [], [], []
    for k, group in people.items():
        if k not in current:
            remove += [r[0] for r in group if not r[3]]
            continue
        # The row already at the stable address wins (a sync may have written it first), else the oldest.
        keep = next((r for r in group if r[2] == k), group[0])
        if keep[2] != k:
            repoint.append((keep[0], k))
        if keep[3] or keep[4]:
            restore.append(keep[0])
        supersede += [(r[0], keep[0]) for r in group if r[0] != keep[0] and not r[4]]
    return {"people": len(people), "repoint": repoint, "supersede": supersede, "remove": remove,
            "restore": restore, "unreadable": [r[0] for r in unreadable]}


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def main(argv=None, *, conn=None, reader=ingest_eccc_governing_board) -> int:
    ap = argparse.ArgumentParser(description="One row per ECCC Governing Board member.")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    current = {i.public_url for i in reader(fetch_bodies=False)}
    if len(current) < MIN_MEMBERS:
        print(f"[SYNC_STATUS] degraded: ECCC board page listed {len(current)} members, under {MIN_MEMBERS}; "
              "nothing changed", flush=True)
        return 1
    conn = conn or connect()
    cur = conn.cursor()
    if not args.apply:
        cur.execute("SET TRANSACTION READ ONLY")
    cur.execute(_ROWS)
    rows = cur.fetchall()
    p = plan(rows, current)
    print(f"[INFO] rows={len(rows)} people={p['people']} on_page={len(current)} repoint={len(p['repoint'])} "
          f"superseded={len(p['supersede'])} removed={len(p['remove'])} restored={len(p['restore'])} "
          f"unreadable_titles={len(p['unreadable'])}")
    print(f"[INFO] e.g. superseded {p['supersede'][:5]}; removed {p['remove'][:5]}")
    if not args.apply:
        conn.rollback()
        print("[INFO] dry run: nothing written (--apply to write)")
        return 0
    for item_id, url in p["repoint"]:
        cur.execute("UPDATE economy_items SET public_url = %s, guid = %s, updated_at = now() WHERE id = %s",
                    (url, url, item_id))
    for item_id, keep in p["supersede"]:
        cur.execute("UPDATE economy_items SET superseded_by = %s, updated_at = now() WHERE id = %s", (keep, item_id))
    for item_id in p["remove"]:
        cur.execute("UPDATE economy_items SET removed_at = now(), updated_at = now() WHERE id = %s", (item_id,))
    for item_id in p["restore"]:
        cur.execute("UPDATE economy_items SET removed_at = NULL, superseded_by = NULL, updated_at = now() "
                    "WHERE id = %s", (item_id,))
    conn.commit()
    print("[OK] written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
