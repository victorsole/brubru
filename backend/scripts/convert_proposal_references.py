"""Give proposals one reference form: `COM(YYYY) N` instead of their CELEX.

The EUR-Lex feed stored proposals and joint communications with the CELEX as `reference`
(52026PC0392); Cellar's writer, and every other document in the register, uses the Commission's
number. The `celex` column keeps the CELEX, and the register routes still find a row by it.
Run once, in the deploy that hands proposals to sync_register_documents_cellar.py.

    python3.12 scripts/convert_proposal_references.py            # dry run
    python3.12 scripts/convert_proposal_references.py --apply
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.commission_document import CommissionDocument
from scripts.sync_register_documents_cellar import _CELEX, reference_of

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("convert_proposal_references")

_OLD = re.compile(r"^5\d{4}(PC|JC)")


def plan(rows, taken: set[str]):
    """([(row, new reference)], [(old reference, why it is left)])."""
    changes, left, claimed = [], [], set(taken)
    for row in rows:
        old = row.reference or ""
        if not _OLD.match(old):
            continue
        if not _CELEX.match(old) or row.celex != old:
            left.append((old, "no matching CELEX"))
            continue
        new = reference_of(old)
        if new in claimed:
            left.append((old, f"{new} is already used"))
            continue
        claimed.add(new)
        changes.append((row, new))
    return changes, left


def run(session_factory, *, apply: bool = False) -> int:
    session = session_factory()
    try:
        rows = session.query(CommissionDocument).filter(CommissionDocument.reference.like("5%")).all()
        taken = {r for (r,) in session.query(CommissionDocument.reference).filter(
            CommissionDocument.reference.like("%(%")).all()}
        changes, left = plan(rows, taken)
        log.info("[%s] convert=%d left=%d", "APPLY" if apply else "DRY-RUN", len(changes), len(left))
        for row, new in changes[:5]:
            log.info("  %s -> %s", row.reference, new)
        for old, why in left[:10]:
            log.info("  left %s: %s", old, why)
        if apply and changes:
            for row, new in changes:
                row.reference = new
            session.commit()
            log.info("[OK] converted %d", len(changes))
    finally:
        session.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write; without it nothing is written")
    a = ap.parse_args(argv)
    from core.database import SessionLocal

    return run(SessionLocal, apply=a.apply)


if __name__ == "__main__":
    sys.exit(main())
