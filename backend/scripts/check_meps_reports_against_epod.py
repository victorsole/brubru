#!/usr/bin/env python3.12
"""Is every sitting MEP and every committee draft report held? Checked against EP Open Data.

Read-only: it compares identifiers and exits 1 on a gap or an empty source list, so a run
records it. It never writes.

    python3.12 scripts/check_meps_reports_against_epod.py
"""
from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from sqlalchemy import create_engine, text  # noqa: E402

from scripts import _ep_open_data as ep  # noqa: E402

SITTING = text("""SELECT record_key FROM api_record_snapshots
                   WHERE dataset = 'meps_term_10' AND removed_at IS NULL
                     AND payload->>'in_office' = 'true'""")
DRAFTS = text("SELECT ep_identifier FROM amendment_documents WHERE document_type = 'PR'")


def current_meps() -> set[str]:
    return {str(m["identifier"]) for m in ep.list_all("/meps/show-current") if m.get("identifier")}


def draft_reports(years: list[int]) -> set[str]:
    return {d["identifier"] for y in years
            for d in ep.list_all("/documents", year=y, **{"work-type": "REPORT_PARLIAMENTARY_COMMITTEE_DRAFT"})
            if d.get("identifier")}


def compare(name: str, source: set[str], held: set[str], extra_is_wrong: bool) -> bool:
    """Print the comparison; True when it passes."""
    missing = sorted(source - held)
    extra = sorted(held - source) if extra_is_wrong else []
    if not source:
        print(f"[ERROR] {name}: EP Open Data listed nothing")
        return False
    ok = not missing and not extra
    print(f"[{'OK' if ok else 'ERROR'}] {name}: source {len(source)}, held {len(held)}; "
          f"missing {len(missing)} {missing[:5]}; not at source {len(extra)} {extra[:5]}")
    return ok


def run(conn, years: list[int]) -> int:
    meps = compare("sitting MEPs", current_meps(), {r[0] for r in conn.execute(SITTING)}, extra_is_wrong=True)
    # The table holds older terms' reports as well, so only "missing" is a fault.
    reports = compare(f"draft reports {years}", draft_reports(years),
                      {r[0] for r in conn.execute(DRAFTS) if r[0]}, extra_is_wrong=False)
    return 0 if meps and reports else 1


def main() -> int:
    engine = create_engine(os.environ["DATABASE_URL"].replace("postgres://", "postgresql://", 1), pool_pre_ping=True)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        return run(conn, list(range(2024, date.today().year + 1)))


if __name__ == "__main__":
    sys.exit(main())
