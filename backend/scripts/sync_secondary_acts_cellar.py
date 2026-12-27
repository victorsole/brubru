"""Check delegated and implementing acts against the Official Journal as Cellar records it,
and fill the law each act comes from where Brubru has none.

Three things, per act type:

1. reports published acts (corrigenda aside) that secondary_acts does not hold, split by
   author (Commission or Council). It reports them; it does not insert them.
2. fills `parent_celex`, only where it is empty, from Cellar's basic act, only when Cellar
   gives exactly one and that law resolves by its own address.
3. `--all-parents` does the same for every held act without a parent, not only the window.

Every Cellar answer is the union of repeated runs; nothing is removed. RegDel's value,
where it has one, is never touched.

    python3.12 scripts/sync_secondary_acts_cellar.py                      # dry run
    python3.12 scripts/sync_secondary_acts_cellar.py --apply
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func

from models.w4_entities import SecondaryAct
from services.sync import cellar_union as cu

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("sync_secondary_acts_cellar")

TYPES = {"delegated": ("REG_DEL", "DIR_DEL", "DEC_DEL"), "implementing": ("REG_IMPL", "DIR_IMPL", "DEC_IMPL")}
_RT = "<http://publications.europa.eu/resource/authority/resource-type/{}>"
_BASE_RE = re.compile(r"^3\d{4}[RLD]\d{4}$")
BATCH = 40


def _union(query: str, keys, ask) -> list[dict]:
    try:
        return cu.union_select(cu.PREFIXES + query, keys, ask=ask)
    except cu.UnstableAnswer as exc:
        log.warning("[WARN] Cellar answer did not settle (%s); using the %d rows seen", exc, len(exc.rows))
        return exc.rows


def published(act_type: str, start: date, end: date, ask=cu.post_query) -> list[dict]:
    """Acts of one type published in the Official Journal between two days: celex, ref."""
    values = " ".join(_RT.format(t) for t in TYPES[act_type])
    first, out = start, {}
    while first <= end:
        last = min(end, date(first.year + (first.month == 12), first.month % 12 + 1, 1) - timedelta(days=1))
        rows = _union(
            "SELECT ?celex (SAMPLE(?ms) AS ?ref) WHERE { VALUES ?t { " + values + " } "
            "?w cdm:work_has_resource-type ?t ; cdm:official-journal-act_date_publication ?d ; "
            "cdm:resource_legal_id_celex ?celex . OPTIONAL { ?w cdm:resource_legal_manuscript_ref ?ms } "
            f'FILTER(?d >= "{first.isoformat()}"^^xsd:date && ?d <= "{last.isoformat()}"^^xsd:date) }} '
            "GROUP BY ?celex", "celex", ask)
        out.update({r["celex"]: r for r in rows})
        first = last + timedelta(days=1)
    return list(out.values())


def author(ref: str | None) -> str:
    if (ref or "").startswith("C("):
        return "Commission"
    return "Council" if (ref or "").startswith("ST") else "unknown"


def basic_acts(celexes: list[str], ask=cu.post_query, sleep=None) -> dict[str, str]:
    """act celex -> its one basic act. Acts with none or several are left out."""
    found: dict[str, set] = {}
    for i in range(0, len(celexes), BATCH):
        values = " ".join(f"<http://publications.europa.eu/resource/celex/{c}>" for c in celexes[i:i + BATCH])
        rows = _union(
            f"SELECT ?s ?base WHERE {{ VALUES ?s {{ {values} }} ?w owl:sameAs ?s ; "
            "cdm:resource_legal_based_on_resource_legal ?b . ?b cdm:resource_legal_id_celex ?base }",
            ("s", "base"), ask)
        for r in rows:
            found.setdefault(r["s"].rsplit("/", 1)[-1], set()).add(r["base"])
        (sleep or __import__("time").sleep)(cu.PACE_SECONDS)
    return {act: next(iter(b)) for act, b in found.items() if len(b) == 1 and _BASE_RE.match(next(iter(b)))}


def run(session_factory, *, types: list[str], start: date, end: date, all_parents: bool,
        apply: bool, ask=cu.post_query) -> int:
    rc = 0
    for act_type in types:
        source = published(act_type, start, end, ask)
        if not source:
            log.error("[ERROR] %s: Cellar returned no published act for %s..%s", act_type, start, end)
            rc = 1
            continue
        session = session_factory()
        try:
            rows = session.query(SecondaryAct.id, SecondaryAct.celex, SecondaryAct.parent_celex).filter(
                SecondaryAct.act_type == act_type, SecondaryAct.celex.isnot(None)).all()
        finally:
            session.close()
        held = {r.celex: r for r in rows}
        missing = [r for r in source if r["celex"] not in held]
        corrigenda = [r for r in missing if "R(" in r["celex"]]
        acts = [r for r in missing if "R(" not in r["celex"]]
        by_author = Counter(author(r.get("ref")) for r in acts)
        log.info("[INFO] %s %s..%s: source=%d held=%d missing=%d (corrigenda %d, acts %d %s)",
                 act_type, start, end, len(source), len(source) - len(missing), len(missing),
                 len(corrigenda), len(acts), dict(by_author))
        for r in sorted(acts, key=lambda x: x["celex"]):
            log.info("  missing %s %s %s", r["celex"], author(r.get("ref")), r.get("ref", ""))

        empty = [r for r in rows if not r.parent_celex and (all_parents or r.celex in {s["celex"] for s in source})]
        parents = basic_acts(sorted(r.celex for r in empty), ask)
        real = cu.confirm_uris(set(parents.values()), ask=ask) if parents else set()
        fills = [(r, parents[r.celex]) for r in empty if parents.get(r.celex) in real]
        log.info("[%s] %s: acts without a parent law=%d, fill=%d", "APPLY" if apply else "DRY-RUN",
                 act_type, len(empty), len(fills))
        for r, parent in fills[:5]:
            log.info("  fill %s parent_celex=%s", r.celex, parent)
        if apply and fills:
            session = session_factory()
            try:
                for i, (r, parent) in enumerate(fills, 1):
                    session.query(SecondaryAct).filter(
                        SecondaryAct.id == r.id, SecondaryAct.parent_celex.is_(None)
                    ).update({"parent_celex": parent, "last_updated": func.now()}, synchronize_session=False)
                    if i % 200 == 0:
                        session.commit()
                session.commit()
                log.info("[OK] %s: filled %d", act_type, len(fills))
            finally:
                session.close()
    return rc


def main(argv: list[str] | None = None) -> int:
    today = datetime.now(timezone.utc).date()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write; without it nothing is written")
    ap.add_argument("--dry-run", action="store_true", help="the default")
    ap.add_argument("--type", action="append", choices=sorted(TYPES), help="repeatable; default both")
    ap.add_argument("--from", dest="start", type=date.fromisoformat, help="default: 45 days ago")
    ap.add_argument("--to", dest="end", type=date.fromisoformat, default=today)
    ap.add_argument("--all-parents", action="store_true", help="fill every empty parent, not only the window's")
    a = ap.parse_args(argv)
    if a.apply and a.dry_run:
        ap.error("--apply and --dry-run exclude each other")
    from core.database import SessionLocal

    return run(SessionLocal, types=a.type or sorted(TYPES), start=a.start or today - timedelta(days=45),
               end=a.end, all_parents=a.all_parents, apply=a.apply)


if __name__ == "__main__":
    sys.exit(main())
