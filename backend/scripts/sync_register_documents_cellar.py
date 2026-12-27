"""Commission communications, staff working documents and proposals from the Publications Office.

Since 27 Dec 2026 this is the only writer of proposals (PC) and joint communications (JC), from
July 2024; the EUR-Lex feed no longer adds them. The register table (commission_documents) had never held a communication (CELEX 5YYYYDC...) and
missed many staff working documents (5YYYYSC...). This adds the ones Cellar lists and the table
lacks. It never changes or removes a row. A row that already has the same document number but no
CELEX is taken to be the document and left alone. Text is added afterwards by
fetch_register_bodies_from_cellar.py.

    python3.12 scripts/sync_register_documents_cellar.py                       # dry run, last 90 days
    python3.12 scripts/sync_register_documents_cellar.py --from 2024-07-01     # dry run of the backfill
    python3.12 scripts/sync_register_documents_cellar.py --apply
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.commission_document import CommissionDocument
from services.sync import cellar_union as cu

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("sync_register_documents_cellar")

# CELEX letters -> (register doc_type, reference prefix).
TYPES = {"DC": ("COM", "COM"), "SC": ("SWD", "SWD"), "PC": ("COM", "COM"), "JC": ("JOIN", "JOIN")}
DEFAULT_TYPES = ("DC", "SC", "PC", "JC")
# Proposals and joint communications are taken over from July 2024; earlier ones are not added.
_PROPOSALS = ("PC", "JC")
PROPOSALS_FROM = "2024-07-01"
RECONCILE_FROM = date(2024, 7, 1)    # the whole span the backfill covers
# A "(01)" CELEX is a further document under the same number; "R(01)" is a corrigendum, kept for
# proposals and joint communications only.
_CELEX = re.compile(r"^5(\d{4})(DC|SC|PC|JC)(\d{4})((?:\(\d\d\))?(?:R\(\d\d\))?)$")
# A further document is kept only if its title says it is what its CELEX letters say: Cellar files
# scrutiny board opinions and meeting conclusions that way too.
_FURTHER = {"SC": ("COMMISSION STAFF WORKING DOCUMENT",), "DC": ("COMMUNICATION", "REPORT FROM THE COMMISSION")}
_PORTAL = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{}"


def reference_of(celex: str) -> str:
    year, letters, number, further = _CELEX.match(celex).groups()
    return f"{TYPES[letters][1]}({year}) {int(number)}{further or ''}"


def months(start: date, end: date):
    first = start
    while first <= end:
        next_month = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
        yield first, min(end, next_month - timedelta(days=1))
        first = next_month


def read_cellar(start: date, end: date, types, ask=cu.post_query) -> tuple[dict[str, dict], int]:
    """celex -> {date, title}, and how many listed works have a suffixed CELEX (left out)."""
    found: dict[str, dict] = {}
    other: set[str] = set()
    pattern = "^5[0-9]{4}(" + "|".join(types) + ")"
    for first, last in months(start, end):
        query = cu.PREFIXES + (
            "SELECT ?celex ?date ?title WHERE { ?w cdm:resource_legal_id_celex ?celex ; "
            "cdm:work_date_document ?date . OPTIONAL { ?e cdm:expression_belongs_to_work ?w ; "
            "cdm:expression_uses_language <http://publications.europa.eu/resource/authority/language/ENG> ; "
            "cdm:expression_title ?title . } "
            f'FILTER(?date >= "{first.isoformat()}"^^xsd:date && ?date <= "{last.isoformat()}"^^xsd:date) '
            f'FILTER(REGEX(STR(?celex), "{pattern}")) }}')
        try:
            rows = cu.union_select(query, ("celex", "date", "title"), ask=ask)
        except cu.UnstableAnswer as exc:
            log.warning("[WARN] %s: Cellar answer did not settle; using the %d rows seen", first, len(exc.rows))
            rows = exc.rows
        for r in rows:
            match = _CELEX.match(r["celex"])
            if not match or ("R(" in match.group(4) and match.group(2) not in _PROPOSALS):
                other.add(r["celex"])
                continue
            entry = found.setdefault(r["celex"], {"date": "", "title": ""})
            for key in entry:
                value = r.get(key, "")
                if value and (not entry[key] or value < entry[key]):
                    entry[key] = value
    for celex in [c for c in found if _CELEX.match(c).group(2) in _PROPOSALS
                  and found[c]["date"][:10] < PROPOSALS_FROM]:
        del found[celex]
    for celex in [c for c in found if _CELEX.match(c).group(4) and _CELEX.match(c).group(2) not in _PROPOSALS]:
        wanted = _FURTHER.get(_CELEX.match(celex).group(2), ())
        if not found[celex]["title"].upper().startswith(wanted or ("\0",)):
            other.add(celex)
            del found[celex]
    return found, len(other)


def split(found: dict[str, dict], celexes: set[str], references: set[str]):
    """(to insert, held under the number only, without an English title)."""
    compact = {re.sub(r"\s+", "", r or "") for r in references}
    new, by_number, untitled = [], [], []
    for celex in sorted(found):
        if celex in celexes:
            continue
        if re.sub(r"\s+", "", reference_of(celex)) in compact or celex in compact:
            by_number.append(celex)
        elif not found[celex]["title"] and "R(" not in celex:
            untitled.append(celex)
        else:
            new.append(celex)
    return new, by_number, untitled


def document(celex: str, meta: dict, now: datetime) -> CommissionDocument:
    day = datetime.fromisoformat(meta["date"][:10])  # naive midnight: the day Cellar states, unshifted
    return CommissionDocument(
        id=uuid.uuid4(), reference=reference_of(celex), # a corrigendum with no English title takes the placeholder complete_commission_documents.py fills
        title=" ".join(meta["title"].split()) or f"CELEX:{celex}",
        doc_type=TYPES[_CELEX.match(celex).group(2)][0], publication_date=day, languages=["EN"],
        portal_url=_PORTAL.format(celex), celex=celex, scraped_at=now, first_seen=now, last_updated=now)


def run(session_factory, *, start: date, end: date, types=DEFAULT_TYPES, apply: bool = False,
        ask=cu.post_query, passes: int = 1, reconcile: bool = False) -> int:
    counts = []

    def one_pass():
        rows, left_out = read_cellar(start, end, types, ask)
        counts.append(left_out)
        return rows

    found = cu.read_passes(one_pass, passes)
    suffixed = max(counts)
    if not found:
        log.error("[ERROR] Cellar returned no document for %s..%s", start, end)
        return 1
    session = session_factory()
    try:
        held = session.query(CommissionDocument.celex, CommissionDocument.reference).all()
        new, by_number, untitled = split(found, {c for c, _ in held if c}, {r for _, r in held})
        first_of: dict[str, str] = {}      # `reference` is unique: one row per reference
        for c in new:
            first_of.setdefault(reference_of(c), c)
        if len(first_of) < len(new):
            log.warning("[WARN] %d CELEX share a reference with another new one and are left out",
                        len(new) - len(first_of))
            new = sorted(first_of.values())
        letters = lambda items: dict(Counter(_CELEX.match(c).group(2) for c in items))
        log.info("[%s] %s..%s source=%d %s held=%d insert=%d %s held under the number only=%d "
                 "no English title=%d corrigenda and other suffixed CELEX left out=%d", "APPLY" if apply else "DRY-RUN",
                 start, end, len(found), letters(found),
                 len(found) - len(new) - len(by_number) - len(untitled), len(new), letters(new),
                 len(by_number), len(untitled), suffixed)
        per_month = Counter((found[c]["date"][:7], _CELEX.match(c).group(2)) for c in new)
        for month in sorted({m for m, _ in per_month}):
            log.info("  %s insert %s", month, {t: per_month[(month, t)] for t in types if per_month[(month, t)]})
        for c in new[-5:]:
            log.info("  e.g. %s %s %s", reference_of(c), c, found[c]["title"][:90])
        if apply and new:
            now = datetime.now()
            for i in range(0, len(new), 200):
                session.add_all([document(c, found[c], now) for c in new[i:i + 200]])
                session.commit()
            log.info("[OK] inserted %d", len(new))
        if reconcile and new:
            print(f"[SYNC_STATUS] degraded: register reconcile found {len(new)} document(s) the table lacked"
                  f" ({'inserted' if apply else 'not written, dry run'})", flush=True)
    finally:
        session.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    today = datetime.now(timezone.utc).date()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write; without it nothing is written")
    ap.add_argument("--dry-run", action="store_true", help="the default")
    ap.add_argument("--from", dest="start", type=date.fromisoformat, help="default: 90 days ago")
    ap.add_argument("--to", dest="end", type=date.fromisoformat, default=today)
    ap.add_argument("--type", action="append", choices=sorted(TYPES), help="repeatable; default DC, SC, PC and JC")
    ap.add_argument("--reconcile", action="store_true",
                    help="weekly: read everything from July 2024 twice; report degraded if anything was missing")
    a = ap.parse_args(argv)
    from core.database import SessionLocal

    start = a.start or (RECONCILE_FROM if a.reconcile else today - timedelta(days=90))
    return run(SessionLocal, start=start, end=a.end,
               types=tuple(a.type or DEFAULT_TYPES), apply=a.apply and not a.dry_run,
               passes=2 if a.reconcile or a.start else 1, reconcile=a.reconcile)   # a backfill reads twice


if __name__ == "__main__":
    sys.exit(main())
