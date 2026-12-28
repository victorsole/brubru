"""Repair EDPS rows: two news rows the old reader stored wrong, and topic pages that moved or are gone.

Safe before or after an economy_edps run. Where the run came first and already stored a row at the new
address, the old row is not moved: it is pointed at that row with superseded_by, so lists show one row
and the old id still answers. Nothing is ever inserted. Dry run by default; --apply writes.

15263492: the card's title belonged to another card. The title below is the page's own h1 (read 28 Dec 2026).
16462783: the link was stored as two addresses run together. Its title is a date range and the page
refused Brubru (403), so the title is left as it is.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402

_BASE = "https://www.edps.europa.eu"
_EVENT = (f"{_BASE}/data-protection/our-work/publications/events/"
          "2026-12-01-international-organisations-workshop-data-protection-2026_en")
FIXES = {
    15263492: ("title", "59th EDPS-DPO meeting - Blogpost",
               "Philosophy meets AI policy: Launching our collaboration with Oxford\u2019s Institute for Ethics in AI"),
    16462783: ("public_url", f"{_BASE} https:/www.edps.europa.eu" + _EVENT[len(_BASE):], _EVENT),
}
# Topic pages that moved: {id: (old address, new address)}; and pages the site answers 404.
MOVED = {
    15417188: (f"{_BASE}/data-protection/our-work/subjects/artificial-intelligence_en",
             f"{_BASE}/our-work/search-publications/subjects/artificial-intelligence_en"),
    15417185: (f"{_BASE}/data-protection/eu-institutions-dpo_en",
             f"{_BASE}/our-work/our-role-dpos_en"),
    15417184: (f"{_BASE}/data-protection/technology-monitoring/techsonar_en",
             f"{_BASE}/our-work/our-role-technology-monitoring/techsonar_en"),
    15417183: (f"{_BASE}/data-protection/our-work/our-work-by-type/techdispatch_en",
             f"{_BASE}/our-work/search-publications/our-work-by-type/techdispatch_en"),
    15417182: (f"{_BASE}/data-protection/technology-monitoring_en",
             f"{_BASE}/our-work/our-role-technology-monitoring_en"),
    15417181: (f"{_BASE}/data-protection/our-work/our-work-by-type/guidelines_en",
             f"{_BASE}/our-work/search-publications/our-work-by-type/guidelines_en"),
    15417179: (f"{_BASE}/data-protection/our-work/our-work-by-type/audits_en",
             f"{_BASE}/our-work/search-publications/our-work-by-type/audits_en"),
    15417178: (f"{_BASE}/data-protection/our-role-advisor_en",
             f"{_BASE}/our-work/our-role-advisor_en"),
    15417177: (f"{_BASE}/data-protection/our-role-supervisor_en",
             f"{_BASE}/our-work/our-role-supervisor_en"),
    15417176: (f"{_BASE}/data-protection/data-protection/legislation_en",
             f"{_BASE}/our-work/legal-frameworks/data-protection_en"),
    15417175: (f"{_BASE}/data-protection_en",
             f"{_BASE}/our-work_en"),
    489180: (f"{_BASE}/artificial-intelligence/artificial-intelligence-act_en",
             f"{_BASE}/our-work/our-role-under-ai-act_en"),
    489178: (f"{_BASE}/about/supervisor_en",
             f"{_BASE}/organisation/supervisor_en"),
    489177: (f"{_BASE}/about-edps_en",
             f"{_BASE}/organisation_en"),
}
GONE = {
    15417186: f"{_BASE}/data-protection/our-work/international-cooperation_en",
    489179: f"{_BASE}/about/about-us_en",
}
FIXES.update({i: ("public_url", old, new) for i, (old, new) in MOVED.items()})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    db = SessionLocal()
    changed = 0
    try:
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))
        for row_id, (column, old, new) in FIXES.items():
            held = db.execute(text(f"SELECT {column}, item_type, superseded_by FROM economy_items "
                                   "WHERE id = :i AND body_code = 'edps'"), {"i": row_id}).first()
            if held is None or held[0] != old or held[2] is not None:
                print(f"[INFO] {row_id}: {column} is no longer the wrong value, left as it is")
                continue
            twin = None
            if column == "public_url":
                twin = db.execute(text(
                    "SELECT id FROM economy_items WHERE body_code = 'edps' AND item_type = :t AND public_url = :u "
                    "AND id <> :i AND superseded_by IS NULL"), {"t": held[1], "u": new, "i": row_id}).scalar()
            if twin:
                print(f"[INFO] {row_id}: row {twin} already holds {new!r}; old row marked superseded by it")
                changed += 1
                if args.apply:
                    db.execute(text("UPDATE economy_items SET superseded_by = :n, updated_at = now() WHERE id = :i"),
                               {"n": twin, "i": row_id})
                continue
            print(f"[INFO] {row_id}: {column} {old!r} -> {new!r}")
            changed += 1
            if args.apply:
                extra = ", guid = :n" if column == "public_url" else ""
                db.execute(text(f"UPDATE economy_items SET {column} = :n{extra}, updated_at = now() WHERE id = :i"),
                           {"n": new, "i": row_id})
        for row_id, url in GONE.items():
            held = db.execute(text("SELECT 1 FROM economy_items WHERE id = :i AND body_code = 'edps' "
                                   "AND public_url = :u AND removed_at IS NULL"), {"i": row_id, "u": url}).scalar()
            if held:
                print(f"[INFO] {row_id}: the page answers 404, marked removed ({url})")
                changed += 1
                if args.apply:
                    db.execute(text("UPDATE economy_items SET removed_at = now(), updated_at = now() WHERE id = :i"),
                               {"i": row_id})
        if args.apply:
            db.commit()
    finally:
        db.close()
    print(f"[OK] {changed} row(s) {'changed' if args.apply else 'would change (dry run)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
