"""Give every legislative OEIL procedure Brubru holds a row the OEIL endpoint can serve.

`oeil_procedures` holds procedure pages that `legislative_carriages` (what /legislative/oeil
reads) never received, so the API answered nothing for them. This creates the missing carriage
from the stored page. It never changes or removes an existing carriage: a procedure that already
has one (Legislative Train, EUR-Lex) keeps it and its id.

It also reports the labels on the European Parliament Open Data list that Brubru holds nowhere.
That list includes labels OEIL does not serve, so a label is a gap only once OEIL answers for it.

    python3.12 scripts/sync_oeil_carriages_from_procedures.py                  # dry run
    python3.12 scripts/sync_oeil_carriages_from_procedures.py --apply
    python3.12 scripts/sync_oeil_carriages_from_procedures.py --no-ep-list
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import JSON, Boolean, Integer, String, column, select, table

from models.legislative_train import (
    CarriageSourceEnum, CarriageStatusEnum, LegislativeCarriage,
)
from services.scrapers.oeil_probe import fetch_epod_union
from services.scrapers.oeil_procedure_parser import infer_carriage_status
from services.scrapers.oeil_sync_service import PROCEDURE_TYPE_TO_TEXT_TYPE
from services.tracking.policy_area_classifier import classify

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("sync_oeil_carriages_from_procedures")

TYPES = ("COD", "CNS", "APP", "NLE")
FIRST_YEAR = 2024
_PROC = table(
    "oeil_procedures",
    column("procedure_ref", String), column("procedure_year", Integer), column("procedure_type", String),
    column("title", String), column("oeil_status", String), column("key_events", JSON),
    column("public_url", String), column("served", Boolean),
    column("body_txt", String), column("body_html", String),
)


def file_id_for(reference: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[/()]", "-", reference.lower())).strip("-")


def carriage_from(row, now: datetime) -> LegislativeCarriage:
    events = [{"date": e.get("date"), "event_type": e.get("event"), "description": e.get("reference") or None}
              for e in (row.key_events or [])]
    status = infer_carriage_status([e["event_type"] for e in events], row.oeil_status) or "tabled"
    if "lapsed or withdrawn" in (row.oeil_status or "").lower():
        status = "withdrawn"
    return LegislativeCarriage(
        id=uuid.uuid4(), file_id=file_id_for(row.procedure_ref), title=row.title,
        current_status=CarriageStatusEnum(status), text_type=PROCEDURE_TYPE_TO_TEXT_TYPE[row.procedure_type],
        oeil_procedure_ref=row.procedure_ref, source=CarriageSourceEnum.OEIL_DIRECT,
        url=row.public_url, oeil_text_body=row.body_txt, oeil_html_body=row.body_html,
        oeil_key_events=events, oeil_body_fetched_at=now.replace(tzinfo=None),
        scraped_at=now, first_seen=now, last_updated=now,
        policy_areas=classify(row.title or "", "", committee=None),
    )


def missing_rows(session, types, first_year: int) -> list:
    """Served procedures with a page and no carriage at all."""
    held = {r[0] for r in session.query(LegislativeCarriage.oeil_procedure_ref).all()}
    rows = session.execute(select(_PROC).where(
        _PROC.c.served.is_(True), _PROC.c.procedure_type.in_(types),
        _PROC.c.procedure_year >= first_year)).all()
    return sorted((r for r in rows
                   if r.procedure_ref not in held and r.title and len(r.body_txt or "") >= 200),
                  key=lambda r: r.procedure_ref)


def unheld_labels(session, types, years, epod=fetch_epod_union) -> tuple[list[str], bool]:
    held = {r[0] for r in session.query(LegislativeCarriage.oeil_procedure_ref).all()}
    held |= {r[0] for r in session.execute(select(_PROC.c.procedure_ref)).all()}
    held |= {(h or "").replace("R(", "(") for h in held}
    unheld, complete = [], True
    for year in years:
        labels, total = epod(year)
        if not labels:
            raise RuntimeError(f"EP Open Data returned no procedure for {year}")
        complete = complete and len(labels) >= (total or 0)
        unheld += [x for x in labels if x.endswith(tuple(f"({t})" for t in types)) and x not in held and x.replace("R(", "(") not in held]
    return sorted(unheld), complete


def run(session_factory, *, apply: bool = False, types=TYPES, first_year: int = FIRST_YEAR,
        ep_years=None, epod=fetch_epod_union) -> int:
    session = session_factory()
    try:
        rows = missing_rows(session, types, first_year)
        taken = {r[0] for r in session.query(LegislativeCarriage.file_id).all()}
        now = datetime.now(timezone.utc)
        new = [r for r in rows if file_id_for(r.procedure_ref) not in taken]
        clash = [r.procedure_ref for r in rows if file_id_for(r.procedure_ref) in taken]
        by_type = {t: sum(r.procedure_type == t for r in new) for t in types}
        log.info("[INFO] carriages to create=%d %s file_id clashes=%d %s%s", len(new), by_type,
                 len(clash), clash[:5], "" if apply else " (DRY RUN)")
        log.info("[INFO] sample: %s", [r.procedure_ref for r in new[:5]])
        if apply and new:
            session.add_all([carriage_from(r, now) for r in new])
            session.commit()
            log.info("[OK] created %d", len(new))
        if ep_years:
            unheld, complete = unheld_labels(session, types, ep_years, epod)
            log.info("[INFO] EP list %s: %d labels held nowhere (list complete: %s), OEIL not asked",
                     list(ep_years), len(unheld), complete)
            log.info("[INFO] to ask OEIL: scripts/sync_oeil_procedures.py --refs %s", " ".join(unheld[:5]))
    finally:
        session.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    this_year = datetime.now(timezone.utc).year
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="the default")
    ap.add_argument("--from-year", type=int, default=FIRST_YEAR)
    ap.add_argument("--no-ep-list", action="store_true")
    a = ap.parse_args(argv)
    from core.database import SessionLocal

    return run(SessionLocal, apply=a.apply and not a.dry_run, first_year=a.from_year,
               ep_years=None if a.no_ep_list else (this_year - 1, this_year))


if __name__ == "__main__":
    sys.exit(main())
