"""
Repair the stored Council vote rows (ep_roll_call_votes, level 'council') whose title is the
raw note (B188): title, configuration and meeting date, all read from the sheet already held
(institutional_publications, source consilium_register). No network, no vote count touched.

    python3.12 -m scripts.repair_council_vote_titles           # dry run: before and after
    python3.12 -m scripts.repair_council_vote_titles --apply
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv()

import logging
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

from sqlalchemy import text

from core.database import SessionLocal
from services.scrapers import council_vote_titles as titles

_ROWS = """
    SELECT v.vote_key, v.title, v.subject, v.vote_date, v.sitting_date, v.procedure_ref,
           p.title AS sheet_title, p.html_content AS body,
           (SELECT c.title FROM legislative_carriages c
             WHERE c.oeil_procedure_ref = v.procedure_ref ORDER BY c.id LIMIT 1) AS short_title
      FROM ep_roll_call_votes v
      LEFT JOIN institutional_publications p
        ON p.source_slug = 'consilium_register' AND 'council-' || p.external_id = v.vote_key
     WHERE v.level = 'council'
     ORDER BY v.vote_date DESC NULLS FIRST, v.vote_key"""

# Two-day meeting (8-9 June 2026) with no press release held to say which day the vote was on.
_DAY_UNCONFIRMED = {f"council-ST-{n}-2026-INIT" for n in (10335, 10336, 10337)}

# Only these four columns; the tallies are another job's.
_UPDATE = """
    UPDATE ep_roll_call_votes
       SET title = :title, subject = :subject, vote_date = :vote_date, sitting_date = :sitting_date
     WHERE vote_key = :vote_key AND level = 'council'"""

def repaired(row) -> dict:
    """The four values the row should hold. A value that cannot be read stays as it is."""
    body = row["body"] or ""
    note = titles.note_of(body, row["sheet_title"] or row["title"])
    day = titles.vote_day(body)
    return {
        "vote_key": row["vote_key"],
        "title": titles.readable_title(note, row["short_title"], row["procedure_ref"]) or row["title"],
        "subject": titles.meeting(body)[1] or row["subject"],
        "vote_date": day or row["vote_date"],
        "sitting_date": day or row["sitting_date"],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="write (default: print before and after)")
    args = ap.parse_args(argv)
    db = SessionLocal()
    try:
        rows = [dict(r) for r in db.execute(text(_ROWS)).mappings()]
        changes = []
        for row in rows:
            new = repaired(row)
            diff = [k for k in ("title", "subject", "vote_date", "sitting_date") if new[k] != row[k]]
            print(f"--- {row['vote_key']} {row['procedure_ref'] or '(no procedure)'}"
                  f"{'' if diff else '  [unchanged]'}{'  [no sheet held]' if row['body'] is None else ''}")
            for k in diff:
                print(f"  {k} before: {' '.join(str(row[k]).split())[:240]}")
                print(f"  {k} after:  {new[k]}")
            if row["vote_key"] in _DAY_UNCONFIRMED:
                print("  [UNCONFIRMED] two-day meeting: first day taken, not checked against a second source")
            if diff:
                changes.append(new)
        if args.apply and changes:
            for new in changes:
                db.execute(text(_UPDATE), new)
            db.commit()
        print(f"[{'OK' if args.apply else 'INFO'}] {len(rows)} Council rows, {len(changes)} "
              f"{'changed' if args.apply else 'would change (dry run, nothing written)'}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
