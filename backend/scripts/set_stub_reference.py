"""Give a Legislative Train stub the procedure reference it stands for (29 Dec 2026).

For a stub no carriage holds the procedure of, there is nothing to merge into: the stub is
the file. The reference is checked on its OEIL page (which must name it and carry the
expected words) before it is stored, and refused if a carriage already holds it.

Run:  python3.12 scripts/set_stub_reference.py                # dry-run
      python3.12 scripts/set_stub_reference.py --apply

The one case: the 2016 Train file on the European Fund for Sustainable Development is the
founding Regulation (EU) 2017/1601, 2016/0281(COD), not the 2020 amendment.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

from core.database import SessionLocal, engine  # noqa: E402
from models.legislative_train import LegislativeCarriage  # noqa: E402
from services.scrapers.oeil_carriage_builder import NotOnOeil, PageUnread, fetch_row  # noqa: E402

# (stub file_id, reference, words the OEIL title must contain)
STUBS = (("european-fund-for-sustainable-development-(efsd)", "2016/0281(COD)", "sustainable development"),)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="write the reference (default: dry-run)")
    args = ap.parse_args(argv)
    engine.echo = False
    failed = 0
    for slug, ref, words in STUBS:
        try:
            page = fetch_row(ref)  # before any session is open
        except (NotOnOeil, PageUnread) as exc:
            print(f"[SYNC_STATUS] degraded: {ref}: {exc!r}; nothing written")
            return 1
        if words not in page.title.lower():
            print(f"[ERROR] {ref}: OEIL title {page.title!r} is not the expected file")
            failed = 1
            continue
        db = SessionLocal()
        try:
            stub = db.query(LegislativeCarriage).filter(LegislativeCarriage.file_id == slug).first()
            holder = db.query(LegislativeCarriage.file_id).filter(
                LegislativeCarriage.oeil_procedure_ref == ref).first()
            if stub is None or stub.oeil_procedure_ref or holder:
                print(f"[SKIP] {slug}: " + ("no such row" if stub is None else
                                            f"already has {stub.oeil_procedure_ref}" if stub.oeil_procedure_ref
                                            else f"{ref} is held by {holder[0]}"))
                continue
            print(f"{slug}\n    stub: {stub.title}\n    OEIL {ref}: {page.title} ({page.oeil_status})")
            if args.apply:
                stub.oeil_procedure_ref = ref
                db.commit()
                print("    written")
            else:
                print("    DRY RUN: nothing written")
        finally:
            db.close()
    return failed


if __name__ == "__main__":
    raise SystemExit(main())
