"""Re-run the policy-area classifier on carriages whose title was corrected (29 Dec 2026).

backfill_carriage_policy_areas only fills empty rows, so a row classified from a wrong
title keeps the wrong areas. This takes the rows by id (from a retitle backup file) or by
procedure reference and runs the same classifier call on the current title and lead
committee. An empty result never blanks stored areas, and a committee alone (a title with
no signal of its own) never widens stored areas into the committee's whole list: those
rows are listed as kept.

Run:  python3.12 scripts/reclassify_carriage_policy_areas.py --from-backup FILE   # dry-run
      python3.12 scripts/reclassify_carriage_policy_areas.py --ref '2018/0139(COD)' --apply
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

from core.database import SessionLocal, engine  # noqa: E402
from models.legislative_train import LegislativeCarriage  # noqa: E402
from services.tracking.policy_area_classifier import classify, leaves_for_committee  # noqa: E402


def new_areas(title: str, committee: str | None, stored: list | None) -> tuple[str, list]:
    """("change" | "kept" | "same", the classifier's answer)."""
    found = classify(title or "", committee=committee or None)
    if not found or sorted(found) == sorted(stored or []):
        return "same", found
    if stored and len(found) > 1 and set(found) == set(leaves_for_committee(committee or "")):
        return "kept", found
    return "change", found


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from-backup", help="JSON list of rows with an id, as written before a retitle")
    ap.add_argument("--ref", action="append", default=[], help="procedure reference, repeatable")
    ap.add_argument("--apply", action="store_true", help="write the changes (default: dry-run)")
    args = ap.parse_args(argv)
    ids = [r["id"] for r in json.loads(Path(args.from_backup).read_text())] if args.from_backup else []
    if not ids and not args.ref:
        ap.error("give --from-backup or --ref: this never runs over the whole table")
    engine.echo = False

    db = SessionLocal()
    try:
        rows = db.query(LegislativeCarriage).filter(
            LegislativeCarriage.id.in_(ids) | LegislativeCarriage.oeil_procedure_ref.in_(args.ref)
        ).order_by(LegislativeCarriage.oeil_procedure_ref).all()
        changed = 0
        for c in rows:
            verdict, areas = new_areas(c.title, c.lead_committee, c.policy_areas)
            if verdict == "same":
                continue
            print(f"{c.oeil_procedure_ref}  [{c.lead_committee or '-'}]  {c.title[:90]}")
            if verdict == "kept":
                print(f"    KEPT {c.policy_areas}: the committee alone would give {areas}")
                continue
            changed += 1
            print(f"    {c.policy_areas or []} -> {areas}")
            if args.apply:
                c.policy_areas = areas
        if args.apply:
            db.commit()
        print(f"{len(rows)} row(s) read, {changed} {'changed' if args.apply else 'would change'}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
