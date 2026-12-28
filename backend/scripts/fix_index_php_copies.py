"""BEREC pages stored two or three times, under /index%2Ephp/... as well as their own address.

For each page: the row at the plain address is the one kept; where there is none, the oldest copy is
moved to it. Every other copy is pointed at the kept row with superseded_by, so lists show one row and
every old id still answers. Nothing is inserted or deleted. Safe before or after an economy_berec run.
Dry run by default; --apply writes.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402
from services.scrapers.economy_berec import canonical  # noqa: E402

_ROWS = ("SELECT id, item_type, public_url, superseded_by, removed_at FROM economy_items "
         "WHERE body_code = 'berec' ORDER BY id")


def plan(rows) -> tuple[list, list, list]:
    """(moves [(id, url)], points [(id, kept id)], refused [messages])."""
    groups: dict = {}
    for r in rows:
        groups.setdefault((r["item_type"], canonical(r["public_url"])), []).append(r)
    moves, points, refused = [], [], []
    for (_type, url), copies in groups.items():
        others = [c for c in copies if c["public_url"] != url and c["superseded_by"] is None]
        if not others:
            continue
        kept = next((c for c in copies if c["public_url"] == url), None)
        if kept is None:
            kept = others.pop(0)
            moves.append((kept["id"], url))
        elif kept["removed_at"] is not None or kept["superseded_by"] is not None:
            refused.append(f"{url}: the row at this address is itself removed or replaced")
            continue
        points += [(c["id"], kept["id"]) for c in others]
    return moves, points, refused


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    db = SessionLocal()
    try:
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))
        moves, points, refused = plan([dict(r) for r in db.execute(text(_ROWS)).mappings()])
        if args.apply:
            for row_id, url in moves:
                db.execute(text("UPDATE economy_items SET public_url = :u, guid = :u, updated_at = now() "
                                "WHERE id = :i"), {"u": url, "i": row_id})
            for row_id, kept in points:
                db.execute(text("UPDATE economy_items SET superseded_by = :k, updated_at = now() WHERE id = :i"),
                           {"k": kept, "i": row_id})
            db.commit()
    finally:
        db.close()
    for message in refused:
        print(f"[ERROR] {message}; not changed")
    done = "changed" if args.apply else "would change (dry run)"
    print(f"[OK] {len(moves)} row(s) moved to the plain address, {len(points)} copies pointed at it: {done}")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
