"""Rows of curated topic pages whose address died (28 Dec 2026): moved rows are pointed at the new row,
gone rows are marked removed_at. One-off; dry run by default, --apply writes. No network.

A moved page's new row is stored by that body's topic run; until it is there the old row is left alone,
so run this after the runs, and again if any line says "waiting"."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402

_EPSO = "https://selection.eu-careers.europa.eu/en"
_EC = "https://eu-careers.europa.eu"
_EDPS = "https://www.edps.europa.eu"

# (body, old address, new address)
MOVED = [
    ("esdc", "https://www.esdc.europa.eu/configurations/war-colleges-initiative_en",
     "https://www.esdc.europa.eu/configurations/european-war-colleges-initiative_en"),
    ("enisa", "https://www.enisa.europa.eu/topics/incident-management",
     "https://www.enisa.europa.eu/topics/eu-incident-response-and-cyber-crisis-management"),
    ("epso", f"{_EPSO}/salary-and-benefits", f"{_EC}/benefits-and-pay/salary-and-allowances_en"),
    ("epso", f"{_EPSO}/eu-careers/benefits", f"{_EC}/benefits-and-pay_en"),
    ("epso", f"{_EPSO}/job-opportunities/traineeships", f"{_EC}/working-us/traineeships_en"),
    ("edps", f"{_EDPS}/data-protection/our-work/international-cooperation_en", f"{_EDPS}/our-work/cooperation_en"),
]
# (body, address): 404 or 410 with no page that replaces it
GONE = [
    ("eccc", "https://cybersecurity-centre.europa.eu/strategic-agenda_en"),
    ("eas", "https://commission.europa.eu/persons/christiane-keutgens_en"),
    ("edps", f"{_EDPS}/about/about-us_en"),
    ("epso", f"{_EPSO}/eu-careers/why-an-eu-career"),
    ("epso", f"{_EPSO}/working-and-living-brussels-and-luxembourg"),
    ("epso", f"{_EPSO}/selection-procedures-contract-staff-positions"),
    ("epso", f"{_EPSO}/equal-opportunities/equal-opportunities"),
    ("epso", f"{_EPSO}/equal-opportunities/diversity-inclusion"),
    ("euaa", "https://www.euaa.europa.eu/operations/country-operations"),
    ("euaa", "https://www.euaa.europa.eu/operations/resettlement"),
]

_ROW = text("SELECT id, superseded_by, removed_at FROM economy_items "
            "WHERE body_code = :b AND item_type = 'topic' AND public_url = :u")


def run(db, apply: bool) -> list[str]:
    out = []
    for body, old, new in MOVED:
        row = db.execute(_ROW, {"b": body, "u": old}).mappings().first()
        if not row or row["superseded_by"] is not None:
            out.append(f"skip    {body} {old}: {'not held' if not row else 'already replaced'}")
            continue
        kept = db.execute(_ROW, {"b": body, "u": new}).mappings().first()
        if not kept:
            out.append(f"waiting {body} {row['id']} {old} -> {new} (new page not stored yet)")
            continue
        out.append(f"replace {body} {row['id']} {old} -> {kept['id']} {new}")
        if apply:
            db.execute(text("UPDATE economy_items SET superseded_by = :k, updated_at = now() WHERE id = :i"),
                       {"k": kept["id"], "i": row["id"]})
    for body, old in GONE:
        row = db.execute(_ROW, {"b": body, "u": old}).mappings().first()
        if not row or row["removed_at"] is not None:
            out.append(f"skip    {body} {old}: {'not held' if not row else 'already removed'}")
            continue
        out.append(f"remove  {body} {row['id']} {old}")
        if apply:
            db.execute(text("UPDATE economy_items SET removed_at = now(), updated_at = now() WHERE id = :i"),
                       {"i": row["id"]})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    db = SessionLocal()
    try:
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))
        lines = run(db, args.apply)
        if args.apply:
            db.commit()
    finally:
        db.close()
    print("\n".join(lines))
    print(f"[OK] {'written' if args.apply else 'dry run: nothing written'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
