"""Repair two EDPS news rows the old reader stored wrong. Dry run by default; --apply writes.

15263492: the card's title belonged to another card. The title below is the page's own h1 (read 28 Dec 2026).
16462783: the link was stored as two addresses run together. Its title is a date range and the page
refused Brubru (403), so the title is left as it is.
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

_BASE = "https://www.edps.europa.eu"
_EVENT = (f"{_BASE}/data-protection/our-work/publications/events/"
          "2026-12-01-international-organisations-workshop-data-protection-2026_en")
FIXES = {
    15263492: ("title", "59th EDPS-DPO meeting - Blogpost",
               "Philosophy meets AI policy: Launching our collaboration with Oxford\u2019s Institute for Ethics in AI"),
    16462783: ("public_url", f"{_BASE} https:/www.edps.europa.eu" + _EVENT[len(_BASE):], _EVENT),
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    db = SessionLocal()
    changed = failed = 0
    try:
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))
        for row_id, (column, old, new) in FIXES.items():
            found = db.execute(text(f"SELECT {column} FROM economy_items WHERE id = :i AND body_code = 'edps'"),
                               {"i": row_id}).scalar()
            if found != old:
                print(f"[INFO] {row_id}: {column} is no longer the wrong value, left as it is")
                continue
            if column == "public_url" and db.execute(text(
                    "SELECT 1 FROM economy_items WHERE body_code = 'edps' AND public_url = :u"), {"u": new}).scalar():
                print(f"[ERROR] {row_id}: another row already has {new}; not changed")
                failed += 1
                continue
            print(f"[INFO] {row_id}: {column} {old!r} -> {new!r}")
            changed += 1
            if args.apply:
                extra = ", guid = :n" if column == "public_url" else ""
                db.execute(text(f"UPDATE economy_items SET {column} = :n{extra}, updated_at = now() WHERE id = :i"),
                           {"n": new, "i": row_id})
        if args.apply:
            db.commit()
    finally:
        db.close()
    print(f"[OK] {changed} row(s) {'changed' if args.apply else 'would change (dry run)'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
