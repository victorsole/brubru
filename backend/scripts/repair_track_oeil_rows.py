"""Repair rows the old "track by OEIL reference" path made (B208, 29 Dec 2026).

It wrote file_id "oeil-...", "Procedure <ref>" when it read no title, and "completed" for
"Procedure completed" where the canonical path says adopted. This reads each such row
against the same page the canonical builder reads (the stored one, else OEIL) and takes
the title and status from it. Only those two faults are touched.

Run:  python3.12 scripts/repair_track_oeil_rows.py            # dry-run
      python3.12 scripts/repair_track_oeil_rows.py --apply
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

from core.database import SessionLocal, engine  # noqa: E402
from models.legislative_train import CarriageStatusEnum, LegislativeCarriage  # noqa: E402
from services.scrapers.oeil_carriage_builder import (  # noqa: E402
    NotOnOeil, PageUnread, carriage_from, fetch_row, is_placeholder_title, stored_row,
)


def changes_for(carriage, canonical) -> dict:
    out = {}
    if is_placeholder_title(carriage.title):
        out["title"] = canonical.title
    if carriage.current_status == CarriageStatusEnum.COMPLETED and canonical.current_status == CarriageStatusEnum.ADOPTED:
        out["current_status"] = canonical.current_status
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="write the changes (default: dry-run)")
    args = ap.parse_args(argv)
    engine.echo = False

    db = SessionLocal()
    failed = 0
    try:
        made = db.query(LegislativeCarriage).filter(LegislativeCarriage.file_id.like("oeil-%")).all()
        suspect = [c for c in made if is_placeholder_title(c.title)
                   or c.current_status == CarriageStatusEnum.COMPLETED]
        print(f"{len(made)} row(s) made by the old path, {len(suspect)} with a placeholder title or 'completed'")
        changed = 0
        for carriage in suspect:
            ref = carriage.oeil_procedure_ref
            row = stored_row(db, ref)
            if row is None:
                try:
                    row = fetch_row(ref)
                except NotOnOeil:
                    print(f"[INFO] {ref}: OEIL has no such procedure; left as it is")
                    continue
                except PageUnread as exc:
                    print(f"[SYNC_STATUS] degraded: {exc}; stopped")
                    failed = 1
                    break
                time.sleep(1.0)
            new = changes_for(carriage, carriage_from(row, datetime.now(timezone.utc)))
            if not new:
                print(f"{ref}: agrees with the page")
                continue
            changed += 1
            for field, value in new.items():
                print(f"{ref}: {field} {getattr(carriage, field)!r} -> {value!r}")
                if args.apply:
                    setattr(carriage, field, value)
        if args.apply:
            db.commit()
        print(f"{changed} row(s) {'changed' if args.apply else 'would change'}")
    finally:
        db.close()
    return failed


if __name__ == "__main__":
    raise SystemExit(main())
