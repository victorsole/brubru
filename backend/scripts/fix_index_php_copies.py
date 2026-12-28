"""Pages stored again under /index.php/ or /index%2Ephp/ addresses (BEREC, EBA, eu-LISA, ECDC).

Each such copy is pointed, with superseded_by, at the row of the same body and type held at the plain
address, so lists show one row and every old id still answers. Nothing is inserted, moved or deleted.
A copy with no live plain twin is left alone and named. Safe before or after the deploy that makes the
readers write the plain address, and safe to run again. Dry run by default; --apply writes.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402

_INDEX_PHP = re.compile(r"/index(?:\.|%2[eE])php(?=/)")
_ROWS = ("SELECT id, body_code, item_type, public_url, superseded_by, removed_at FROM economy_items "
         "WHERE lower(public_url) LIKE '%/index.php/%' OR lower(public_url) LIKE '%/index^%2ephp/%' ESCAPE '^'")
_TWIN = ("SELECT id FROM economy_items WHERE body_code = :b AND item_type = :t AND public_url = :u "
         "AND superseded_by IS NULL AND removed_at IS NULL")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    db = SessionLocal()
    done: Counter = Counter()
    alone = []
    try:
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))
        for r in db.execute(text(_ROWS)).mappings().all():
            plain = _INDEX_PHP.sub("", r["public_url"])
            if plain == r["public_url"] or r["superseded_by"] is not None:
                continue
            twin = db.execute(text(_TWIN), {"b": r["body_code"], "t": r["item_type"], "u": plain}).scalar()
            if twin is None:
                alone.append(f"{r['body_code']} {r['id']} {r['public_url']}")
                continue
            done[r["body_code"]] += 1
            if args.apply:
                db.execute(text("UPDATE economy_items SET superseded_by = :k, updated_at = now() WHERE id = :i"),
                           {"k": twin, "i": r["id"]})
        if args.apply:
            db.commit()
    finally:
        db.close()
    for row in alone:
        print(f"[INFO] no live plain twin, left as it is: {row}")
    per_body = ", ".join(f"{body} {n}" for body, n in sorted(done.items())) or "none"
    print(f"[OK] {sum(done.values())} copies {'pointed' if args.apply else 'would be pointed (dry run)'} "
          f"at their page: {per_body}; {len(alone)} without a twin")
    return 0


if __name__ == "__main__":
    sys.exit(main())
