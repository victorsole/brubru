"""Create the carriages of six adopted files that had none (29 Dec 2026).

2020/0104 (Recovery and Resilience Facility), 2020/0265 (MiCA), 2022/0219 (EDIRPA),
2023/0109 (Cyber Solidarity), 2022/0068 (EU-UK agreements rules) and 2023/0201 (MFF
amendment). The scheduled stand-in job (sync_oeil_carriages_from_procedures) only creates
files from 2024 on, so these never come back by themselves.

Every value is read at run time: the procedure page on OEIL (title, stage, events,
committees, rapporteur, page body) and Cellar, which must hold each final act CELEX the
page links before it is stored. A value that could not be read stays NULL. The row is
built by the stand-in job's own carriage_from, so it has the same shape.

train_id and legislative_train_url are not set: the existing mechanism
(legislative_train_narrative.enrich_carriage_from_url) takes them from a Train file page
that names the procedure, and no such page was read.

Run:  python3.12 scripts/add_missing_oeil_carriages.py            # dry-run
      python3.12 scripts/add_missing_oeil_carriages.py --apply
A reference that already has a carriage is refused, so a second run inserts nothing.
One request per second; any answer that is not the page stops the run.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

from sqlalchemy import or_  # noqa: E402

from core.database import SessionLocal, engine  # noqa: E402
from models.legislative_train import LegislativeCarriage  # noqa: E402
from scripts.sync_oeil_carriages_from_procedures import carriage_from, file_id_for  # noqa: E402
from scripts.update_carriage_statuses_from_oeil import final_act_celex  # noqa: E402
from services.scrapers.oeil_body_scraper import parse_body  # noqa: E402
from services.scrapers.oeil_procedure_parser import carriage_fields_from_procedure  # noqa: E402
from services.scrapers.oeil_scraper import OEILScraper, classify_oeil_response  # noqa: E402
from services.scrapers.user_agent import BOT_UA  # noqa: E402
from services.tracking.policy_area_classifier import classify  # noqa: E402

PAGE_URL = "https://oeil.europarl.europa.eu/oeil/en/procedure-file?reference="
CELLAR_URL = "https://publications.europa.eu/webapi/rdf/sparql"

# reference -> words its OEIL title must contain, so a wrong number cannot create a row.
FILES = {
    "2020/0104(COD)": "recovery and resilience facility",
    "2020/0265(COD)": "markets in crypto-assets",
    "2022/0219(COD)": "edirpa",
    "2023/0109(COD)": "cybersecurity threats",
    "2022/0068(COD)": "withdrawal agreement",
    "2023/0201(APP)": "multiannual financial framework",
}


class Stop(Exception):
    """The source did not give the page: end the run, ask it nothing more."""


def exists(db, ref: str) -> bool:
    return db.query(LegislativeCarriage.id).filter(or_(
        LegislativeCarriage.oeil_procedure_ref == ref,
        LegislativeCarriage.file_id.in_([ref, file_id_for(ref)]),
    )).first() is not None


def fetch_page(client: httpx.Client, ref: str) -> str:
    r = client.get(PAGE_URL + ref)
    if classify_oeil_response(r.status_code, r.text, r.headers.get("location")) != "ok":
        raise Stop(f"OEIL answered HTTP {r.status_code} for {ref}")
    return r.text


def celex_at_cellar(client: httpx.Client, celex: list[str]) -> set[str]:
    """The CELEX numbers Cellar holds, out of the ones asked."""
    if not celex:
        return set()
    values = " ".join(f'"{c}"^^<http://www.w3.org/2001/XMLSchema#string>' for c in celex)
    query = ("PREFIX cdm: <http://publications.europa.eu/ontology/cdm#> "
             "SELECT DISTINCT ?celex WHERE { "
             f"VALUES ?celex {{ {values} }} ?work cdm:resource_legal_id_celex ?celex . }}")
    r = client.get(CELLAR_URL, params={"query": query, "format": "application/sparql-results+json"})
    if r.status_code != 200:
        raise Stop(f"Cellar answered HTTP {r.status_code}")
    return {b["celex"]["value"] for b in r.json()["results"]["bindings"]}


def build(ref: str, html: str, now: datetime) -> tuple[LegislativeCarriage, list[str]]:
    """The carriage as the page states it, and the final act CELEX still to be confirmed."""
    page = OEILScraper().parse_procedure_html(html, ref, PAGE_URL + ref)
    info = page.basic_info
    title = (info.title or "").strip()
    if FILES[ref] not in title.lower():
        raise ValueError(f"{ref}: OEIL title {title!r} is not the expected file")
    events = [{"date": e.date.isoformat() if e.date else None, "event": e.event_type,
               "reference": e.description} for e in page.key_events.events]
    body = parse_body(html)
    row = SimpleNamespace(
        procedure_ref=ref, procedure_type=ref[ref.index("(") + 1:-1], title=title,
        oeil_status=info.status, key_events=events, public_url=PAGE_URL + ref,
        body_txt=(body.text_body or None) if body else None,
        body_html=(body.html_body or None) if body else None,
    )
    carriage = carriage_from(row, now)
    for column, value in carriage_fields_from_procedure(page).items():
        setattr(carriage, column, value)
    carriage.policy_areas = classify(title, "", committee=carriage.lead_committee or None)
    return carriage, final_act_celex(html)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="insert the rows (default: dry-run)")
    args = ap.parse_args(argv)
    engine.echo = False

    db = SessionLocal()
    try:
        todo = [ref for ref in FILES if not exists(db, ref)]
    finally:
        db.close()
    for ref in FILES:
        if ref not in todo:
            print(f"[SKIP] {ref}: a carriage already exists")

    built: list[LegislativeCarriage] = []
    errors = 0
    try:
        with httpx.Client(headers={"User-Agent": BOT_UA}, timeout=60, follow_redirects=False) as client:
            for ref in todo:
                html = fetch_page(client, ref)
                try:
                    carriage, linked = build(ref, html, datetime.now(timezone.utc))
                except ValueError as exc:
                    print(f"[ERROR] {exc}")
                    errors += 1
                    continue
                time.sleep(1.0)
                held = celex_at_cellar(client, linked)
                carriage.celex_numbers = sorted(held) or None
                if set(linked) - held:
                    print(f"[INFO] {ref}: not found at Cellar, left out: {sorted(set(linked) - held)}")
                built.append(carriage)
                time.sleep(1.0)
    except (Stop, httpx.HTTPError) as exc:
        print(f"[SYNC_STATUS] degraded: {exc}; nothing written")
        return 1

    for c in built:
        print(f"\n{c.oeil_procedure_ref}  file_id={c.file_id}")
        print(f"  title: {c.title}")
        print(f"  status={c.current_status.value}  type={c.text_type.value}  lead={c.lead_committee}  "
              f"opinions={c.opinion_committees}")
        print(f"  rapporteur={'read' if c.rapporteur_name else 'NULL'}  appointed={c.rapporteur_appointed}  "
              f"events={len(c.oeil_key_events or [])}  body_chars={len(c.oeil_text_body or '')}")
        print(f"  celex={c.celex_numbers}  policy_areas={c.policy_areas}  train=NULL")

    if not args.apply:
        print(f"\nDRY RUN: would insert {len(built)} carriage(s); nothing written")
        return 1 if errors else 0

    db = SessionLocal()
    try:
        new = [c for c in built if not exists(db, c.oeil_procedure_ref)]
        refs = [c.oeil_procedure_ref for c in new]
        db.add_all(new)
        db.commit()
        found = db.query(LegislativeCarriage).filter(
            LegislativeCarriage.oeil_procedure_ref.in_(refs)).count() if refs else 0
    finally:
        db.close()
    print(f"\nAPPLY: inserted {len(refs)} carriage(s), {found} read back")
    return 1 if errors or found != len(refs) else 0


if __name__ == "__main__":
    raise SystemExit(main())
