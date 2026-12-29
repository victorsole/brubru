"""Give the stored EEAS website tenders the deadline and status their own text states.

The listing shows ongoing tenders only, so a row that left it is never read again. This reads the stored text,
fetches nothing, and writes only rows that have neither a status nor a deadline, plus "open" rows with no
deadline to come whose notice is archived on another page of the same delegation. Dry by default.

    python3.12 -m backend.scripts.backfill_eeas_tender_deadlines            # counts and samples
    python3.12 -m backend.scripts.backfill_eeas_tender_deadlines --apply --backup DIR
"""
from __future__ import annotations

import argparse
import hashlib
import json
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
from services.scrapers.economy_eeas import closed_by_twin, closed_notices, eeas_deadline, tender_page_date  # noqa: E402

_ROWS = text("""SELECT id, title, public_url, body_txt, document_date, status, deadline FROM economy_items
                 WHERE body_code = 'eeas' AND item_type = 'tender' AND source_kind = 'html'
                   AND removed_at IS NULL ORDER BY id""")
_WRITE = text("""UPDATE economy_items SET status = :status, deadline = :deadline
                  WHERE id = :id AND status IS NULL AND deadline IS NULL""")
_CLOSE = text("UPDATE economy_items SET status = 'closed' WHERE id = :id AND status = 'open'")


def plan(rows, today) -> list[dict]:
    """What each row would be given; a row whose text states nothing is left out."""
    closed = closed_notices((row.title, row.body_txt, row.public_url) for row in rows)
    out = []
    for row in rows:
        if row.status is None and row.deadline is None:
            published = row.document_date or tender_page_date(row.body_txt, None, today)
            deadline, says_closed = eeas_deadline(row.body_txt, published)
            elsewhere = closed_by_twin(row.title, row.body_txt, row.public_url, closed, deadline, today)
            status = from_source("closed" if says_closed or elsewhere else None, deadline, today)
            if status:
                out.append({"id": row.id, "title": row.title, "status": status, "deadline": deadline, "was": None})
        elif row.status == "open" and closed_by_twin(row.title, row.body_txt, row.public_url, closed,
                                                     row.deadline, today):
            out.append({"id": row.id, "title": row.title, "status": "closed", "deadline": row.deadline,
                        "was": "open"})
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write; without it nothing is written")
    parser.add_argument("--backup", type=pathlib.Path, help="folder for the rows' earlier values; needed to write")
    args = parser.parse_args(argv)
    if args.apply and not args.backup:
        parser.error("--apply needs --backup DIR")
    db = SessionLocal()
    try:
        rows = db.execute(_ROWS).all()
        changes = plan(rows, datetime.now(timezone.utc).date())
        print(f"[INFO] {len(rows)} tender rows read; {len(changes)} change: "
              f"{dict(Counter(c['status'] for c in changes))}, {sum(c['deadline'] is not None for c in changes)} "
              "with a deadline")
        for change in changes:
            print(f"[INFO] {change['id']} {change['status']} "
                  f"{change['deadline'].date() if change['deadline'] else '-'} {change['title'][:70]}")
        if not args.apply:
            print("[OK] dry run: nothing written")
            return 0
        before = {r.id: r for r in rows}
        args.backup.mkdir(parents=True, exist_ok=True)
        path = args.backup / f"eeas_tender_status_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.json"
        path.write_text(json.dumps([{"id": c["id"], "status": before[c["id"]].status,
                                     "deadline": before[c["id"]].deadline and str(before[c["id"]].deadline)}
                                    for c in changes], indent=1))
        print(f"[INFO] {len(changes)} earlier values in {path}, "
              f"sha256 {hashlib.sha256(path.read_bytes()).hexdigest()}")
        for change in changes:
            if change["was"] == "open":
                db.execute(_CLOSE, {"id": change["id"]})
            else:
                db.execute(_WRITE, {k: change[k] for k in ("id", "status", "deadline")})
        db.commit()
        print(f"[OK] {len(changes)} rows written")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
