"""Give the stored EEAS website tenders the deadline and status their own text states.

The listing shows ongoing tenders only, so a row that left it is never read again. This reads the stored text,
fetches nothing, and writes only rows that have neither a status nor a deadline. Dry by default.

    python3.12 -m backend.scripts.backfill_eeas_tender_deadlines            # counts and samples
    python3.12 -m backend.scripts.backfill_eeas_tender_deadlines --apply
"""
from __future__ import annotations

import argparse
import pathlib
import sys
from collections import Counter
from datetime import datetime, timezone

_REPO_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
for _path in (_REPO_ROOT, f"{_REPO_ROOT}/backend"):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402
from services.funding.agency_status import from_source  # noqa: E402
from services.scrapers.economy_eeas import eeas_deadline, tender_page_date  # noqa: E402

_ROWS = text("""SELECT id, title, body_txt, document_date FROM economy_items
                 WHERE body_code = 'eeas' AND item_type = 'tender' AND source_kind = 'html'
                   AND removed_at IS NULL AND status IS NULL AND deadline IS NULL ORDER BY id""")
_WRITE = text("""UPDATE economy_items SET status = :status, deadline = :deadline
                  WHERE id = :id AND status IS NULL AND deadline IS NULL""")


def plan(rows, today) -> list[dict]:
    """What each row would be given; a row whose text states neither is left out."""
    out = []
    for row in rows:
        published = row.document_date or tender_page_date(row.body_txt, None, today)
        deadline, says_closed = eeas_deadline(row.body_txt, published)
        status = from_source("closed" if says_closed else None, deadline, today)
        if status:
            out.append({"id": row.id, "title": row.title, "status": status, "deadline": deadline})
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write; without it nothing is written")
    args = parser.parse_args(argv)
    db = SessionLocal()
    try:
        rows = db.execute(_ROWS).all()
        changes = plan(rows, datetime.now(timezone.utc).date())
        print(f"[INFO] {len(rows)} rows with neither status nor deadline; {len(changes)} get one: "
              f"{dict(Counter(c['status'] for c in changes))}, {sum(c['deadline'] is not None for c in changes)} "
              "with a deadline")
        for change in changes:
            print(f"[INFO] {change['id']} {change['status']} "
                  f"{change['deadline'].date() if change['deadline'] else '-'} {change['title'][:70]}")
        if not args.apply:
            print("[OK] dry run: nothing written")
            return 0
        for change in changes:
            db.execute(_WRITE, {k: change[k] for k in ("id", "status", "deadline")})
        db.commit()
        print(f"[OK] {len(changes)} rows written")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
