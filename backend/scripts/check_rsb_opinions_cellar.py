"""Which Regulatory Scrutiny Board opinions does Cellar list that rsb_opinions lacks?

A check only: it writes nothing. The rows are written by sync_rsb_register_opinions.py from
the Commission's register, which lists an opinion before Cellar does and prints the date the
Board gave it. Cellar's date is the day the document went out, so it is never copied into
opinion_date. References are compared without leading zeros (SEC(2026)0309 is SEC(2026)309).

    python3.12 scripts/check_rsb_opinions_cellar.py                 # this year and last
    python3.12 scripts/check_rsb_opinions_cellar.py --year 2026
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.w4_entities import RSBOpinion
from services.sync import cellar_union as cu

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("check_rsb_opinions_cellar")

_TYPE = "<http://publications.europa.eu/resource/authority/resource-type/OPIN_IMPACT_ASSESS>"
_SEC = re.compile(r"SEC\((\d{4})\)\s*0*(\d+)")


def key(reference: str) -> str | None:
    m = _SEC.search(reference or "")
    return f"SEC({m.group(1)}){m.group(2)}" if m else None


def cellar_opinions(year: int, ask=cu.post_query) -> list[dict]:
    query = cu.PREFIXES + (
        'SELECT ?w ?d (GROUP_CONCAT(DISTINCT STR(?i); separator="|") AS ?ids) WHERE { '
        f"?w cdm:work_has_resource-type {_TYPE} ; cdm:work_date_document ?d . "
        "OPTIONAL { ?w cdm:work_id_document ?i } "
        f'FILTER(?d >= "{year}-01-01"^^xsd:date && ?d <= "{year}-12-31"^^xsd:date) }} GROUP BY ?w ?d')
    try:
        return cu.union_select(query, "w", ask=ask)
    except cu.UnstableAnswer as exc:
        log.warning("[WARN] Cellar answer did not settle (%s); the union is a lower bound", exc)
        return exc.rows


def run(session_factory, *, years: list[int], ask=cu.post_query) -> int:
    works = [w for y in years for w in cellar_opinions(y, ask)]
    if not works:
        log.error("[ERROR] Cellar returned no opinion for %s: refusing to report a clean check", years)
        return 1
    session = session_factory()
    try:
        held = {key(r[0]) for r in session.query(RSBOpinion.opinion_reference).all()} - {None}
    finally:
        session.close()
    listed = {key(w.get("ids", "")): w for w in works}
    unnumbered = sum(1 for w in works if not key(w.get("ids", "")))
    listed.pop(None, None)
    missing = sorted(set(listed) - held)
    log.info("[INFO] years=%s cellar=%d with SEC number=%d without=%d held=%d missing=%d",
             years, len(works), len(listed), unnumbered, len(set(listed) & held), len(missing))
    for ref in missing:
        log.info("  missing %s (Cellar date %s) %s", ref, listed[ref].get("d"), listed[ref]["w"])
    if missing:
        print(f"[SYNC_STATUS] degraded: Cellar lists {len(missing)} Board opinion(s) rsb_opinions lacks: "
              f"{', '.join(missing[:10])}", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    this_year = datetime.now(timezone.utc).year
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--year", type=int, action="append", help="repeatable; default this year and last")
    ap.add_argument("--dry-run", action="store_true", help="accepted: this script never writes")
    a = ap.parse_args(argv)
    from core.database import SessionLocal

    return run(SessionLocal, years=a.year or [this_year - 1, this_year])


if __name__ == "__main__":
    sys.exit(main())
