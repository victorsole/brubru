#!/usr/bin/env python3.12
"""Committee minutes listed by EP eMeeting into `committee_minutes` (27 Dec 2026).

Why: the minutes table is filled from Parliament's committee web pages, and its newest
meeting was 16 July 2026. eMeeting lists every set of minutes a committee is asked to
approve, and Brubru already reads it (`ep_emeeting_documents`, doc_kind = minutes).

This job is the one writer of new rows. It adds what that table is missing, one per committee and paper, dated from
the meeting named in the title (the eMeeting date is the later meeting that approves them).
A day can hold two sets (a committee's own meeting and a joint
procedure): both are held once migration 340 is applied; until then the committee's own, with
a PE number, is kept and the other counted. `pe_reference` holds PE numbers only; another
eMeeting reference goes to `document_reference`. It changes no existing row, so every id stays. It does not read the PDF:
the text is extracted by the committee_minutes job for any row with a PDF and no text.
The eMeeting `body_txt` is a description of the file, not the minutes, and is not copied.

    python3.12 scripts/sync_committee_minutes_emeeting.py            # dry run
    python3.12 scripts/sync_committee_minutes_emeeting.py --apply
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from sqlalchemy import create_engine, text  # noqa: E402

FIRST_DAY = datetime(2024, 7, 16)   # the 10th term
_DAY = re.compile(r"\b(\d{1,2}) (January|February|March|April|May|June|July|August|September|October|November|"
                  r"December) (20\d\d)\b")

LISTED = text("""SELECT committee_code, reference, title, pdf_url FROM ep_emeeting_documents
                  WHERE doc_kind = 'minutes' ORDER BY meeting_date, reference""")
HELD = text("SELECT committee_code, pe_reference, meeting_date, document_reference FROM committee_minutes")
NEW_KEY = text("SELECT 1 FROM pg_indexes WHERE indexname = 'uq_committee_minutes_code_date_pe'")
INSERT = text("""
    INSERT INTO committee_minutes (id, committee_code, meeting_date, meeting_date_end, pe_reference, title,
                                   document_reference, pdf_url, source_url, has_full_text,
                                   scraped_at, first_seen, last_updated)
    VALUES (gen_random_uuid(), :code, :day, :day_end, :pe, :title, :doc, :pdf, :pdf, false, now(), now(), now())
    ON CONFLICT DO NOTHING""")
_PE = re.compile(r"^PE\d{3}\.\d{3}")


def pe_number(reference: str | None) -> str:
    """'PE797.576v01-00' and 'PE797.576' are the same paper."""
    return re.sub(r"V\d.*$", "", (reference or "").strip().upper())


def meeting_days(title: str | None) -> list[datetime]:
    return [datetime.strptime(" ".join(m), "%d %B %Y") for m in _DAY.findall(title or "")]


def plan(listed: list, held: list, pe_key: bool) -> tuple[list[dict], dict]:
    """(rows to insert, what was left out and why). `pe_key`: migration 340 is applied."""
    def paper(reference):
        number = pe_number(reference)
        return (number, None) if _PE.match(number) else (None, (reference or "").strip() or None)

    have, taken = set(), set()
    for code, pe, day, doc in held:
        have |= {(code, x) for x in (pe_number(pe), doc) if x}
        taken.add((code, day, pe_number(pe) or None) if pe_key else (code, day))
    rows, seen = [], set()
    skipped = {"held": 0, "no_date": [], "no_reference": 0, "older": 0, "same_day": []}
    # A committee's own minutes (a PE number) before any other paper of the same day.
    for code, reference, title, pdf in sorted(listed, key=lambda r: paper(r[1])[0] is None):
        pe, doc = paper(reference)
        key = pe or doc
        if not key or not code:
            skipped["no_reference"] += 1
            continue
        if (code, key) in seen:
            continue
        seen.add((code, key))
        if (code, key) in have:
            skipped["held"] += 1
            continue
        days = meeting_days(title)
        if not days:
            skipped["no_date"].append(f"{code} {key}")
            continue
        if days[0] < FIRST_DAY:
            skipped["older"] += 1
            continue
        slot = (code, days[0], pe) if pe_key else (code, days[0])
        if slot in taken:
            skipped["same_day"].append(f"{code} {days[0]:%Y-%m-%d} {key}")
            continue
        taken.add(slot)
        rows.append({"code": code, "day": days[0], "day_end": days[1] if len(days) > 1 else None,
                     "pe": pe, "doc": doc, "pdf": pdf,
                     "title": f"MINUTES - {days[0]:%A}, {days[0].day} {days[0]:%B %Y}"})
    return rows, skipped


def run(conn, apply: bool) -> int:
    listed = conn.execute(LISTED).fetchall()
    if not listed:
        print("[ERROR] ep_emeeting_documents lists no minutes: the eMeeting sync is not feeding")
        return 1
    pe_key = bool(conn.execute(NEW_KEY).fetchall())
    rows, skipped = plan(listed, conn.execute(HELD).fetchall(), pe_key)
    if apply:
        for row in rows:
            conn.execute(INSERT, row)
        conn.commit()
    print(f"[OK] {len(rows)} minutes {'inserted' if apply else 'would be inserted'} from {len(listed)} listings; "
          f"already held {skipped['held']}; second set on a day already filled {len(skipped['same_day'])} "
          f"(migration 340 {'applied' if pe_key else 'not applied'}); "
          f"under a non-PE reference {sum(1 for r in rows if r['doc'])}; "
          f"no meeting date in title {len(skipped['no_date'])}; no reference {skipped['no_reference']}; "
          f"before the 10th term {skipped['older']}" + ("" if apply else " (DRY RUN, nothing written)"))
    print(f"[INFO] sample: {[(r['code'], r['day'].date().isoformat(), r['pe'] or r['doc']) for r in rows[-5:]]}")
    print(f"[INFO] newest meeting: {max((r['day'] for r in rows), default=None)}; "
          f"same-day sample: {skipped['same_day'][:5]}; no-date sample: {skipped['no_date'][:5]}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="persist (default: dry run)")
    args = ap.parse_args(argv)
    engine = create_engine(os.environ["DATABASE_URL"].replace("postgres://", "postgresql://", 1), pool_pre_ping=True)
    with engine.connect() as conn:
        if not args.apply:
            conn.execute(text("SET TRANSACTION READ ONLY"))
        return run(conn, args.apply)


if __name__ == "__main__":
    sys.exit(main())
