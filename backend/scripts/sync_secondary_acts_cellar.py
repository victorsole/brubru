"""Check delegated and implementing acts against the Official Journal as Cellar records it,
and fill the law each act comes from where Brubru has none.

The window is the acts published in the last 45 days, plus any act Cellar modified in the
last 7.

Three things, per act type:

1. reports published acts (corrigenda aside) that secondary_acts does not hold, split by
   author (Commission or Council). It inserts one kind only: the Commission's implementing
   decisions, which the register does not list when no committee was involved. Council acts
   are never inserted.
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
RECONCILE_FROM = date(2026, 1, 1)    # the whole span the backfill covers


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


def modified(act_type: str, since: datetime, ask=cu.post_query) -> list[dict]:
    """Acts of one type published in the Official Journal that Cellar modified since `since`,
    however long ago they were published: celex, ref."""
    values = " ".join(_RT.format(t) for t in TYPES[act_type])
    return _union(
        "SELECT ?celex (SAMPLE(?ms) AS ?ref) WHERE { VALUES ?t { " + values + " } "
        "?w cdm:work_has_resource-type ?t ; cmr:lastModificationDate ?m ; "
        "cdm:official-journal-act_date_publication ?d ; cdm:resource_legal_id_celex ?celex . "
        "OPTIONAL { ?w cdm:resource_legal_manuscript_ref ?ms } "
        f'FILTER(?m >= "{since.strftime("%Y-%m-%dT%H:%M:%SZ")}"^^xsd:dateTime) }} GROUP BY ?celex', "celex", ask)


def author(ref: str | None) -> str:
    if (ref or "").startswith("C("):
        return "Commission"
    return "Council" if (ref or "").startswith("ST") else "unknown"


_C_NUMBER = re.compile(r"^C\((\d{4})\)\s*0*(\d+)")
_DECISION = re.compile(r"^3\d{4}D\d{4}$")
_EURLEX = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{}"


def c_number(ref: str | None) -> str | None:
    m = _C_NUMBER.match((ref or "").strip())
    return f"C({m.group(1)}){m.group(2)}" if m else None


def commission_decisions(missing: list[dict], held_references: set[str]) -> list[dict]:
    """The missing Commission implementing decisions that can be stored: a Commission number
    no row already has. A row with that number and no CELEX is the same act, which the text
    job gives its CELEX."""
    taken, out = set(held_references), []
    for r in sorted(missing, key=lambda x: x["celex"]):
        number = c_number(r.get("ref"))
        if number and _DECISION.match(r["celex"]) and number not in taken:
            taken.add(number)
            out.append(dict(r, number=number))
    return out


def describe(celexes: list[str], ask=cu.post_query, sleep=None) -> dict[str, dict]:
    """celex -> {title, adopted, published}, fields merged across runs."""
    found: dict[str, dict] = {}
    for i in range(0, len(celexes), BATCH):
        values = " ".join(f'"{c}"^^xsd:string' for c in celexes[i:i + BATCH])
        rows = _union(
            "SELECT ?celex ?title ?adopted ?published WHERE { VALUES ?celex { " + values + " } "
            "?w cdm:resource_legal_id_celex ?celex . "
            "OPTIONAL { ?w cdm:work_date_document ?adopted } "
            "OPTIONAL { ?w cdm:official-journal-act_date_publication ?published } "
            "OPTIONAL { ?e cdm:expression_belongs_to_work ?w ; cdm:expression_uses_language "
            "<http://publications.europa.eu/resource/authority/language/ENG> ; cdm:expression_title ?title } }",
            ("celex", "title", "adopted", "published"), ask)
        for r in rows:
            entry = found.setdefault(r["celex"], {"title": "", "adopted": "", "published": ""})
            for key in entry:
                value = r.get(key, "")
                if value and (not entry[key] or value < entry[key]):
                    entry[key] = value
        (sleep or __import__("time").sleep)(cu.PACE_SECONDS)
    return found


def decision_row(item: dict, meta: dict) -> SecondaryAct:
    day = lambda v: date.fromisoformat(v[:10]) if v else None
    return SecondaryAct(
        act_type="implementing", reference=item["number"], celex=item["celex"], title=meta["title"],
        status="published", adoption_date=day(meta["adopted"]), publication_date=day(meta["published"]),
        source_url=_EURLEX.format(item["celex"]), ep_scrutiny={}, council_scrutiny={}, policy_areas=[])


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
        apply: bool, ask=cu.post_query, passes: int = 1, reconcile: bool = False,
        modified_since: datetime | None = None) -> int:
    rc = 0
    findings = 0
    for act_type in types:
        source = list(cu.read_passes(
            lambda: {r["celex"]: r for r in published(act_type, start, end, ask)}, passes).values())
        if not source:
            log.error("[ERROR] %s: Cellar returned no published act for %s..%s", act_type, start, end)
            rc = 1
            continue
        if modified_since:
            seen = {r["celex"] for r in source}
            older = [r for r in modified(act_type, modified_since, ask) if r["celex"] not in seen]
            log.info("[INFO] %s: modified since %s and published before the window: %d",
                     act_type, modified_since.date(), len(older))
            source += older
        session = session_factory()
        try:
            rows = session.query(SecondaryAct.id, SecondaryAct.celex, SecondaryAct.parent_celex).filter(
                SecondaryAct.act_type == act_type, SecondaryAct.celex.isnot(None)).all()
            # both act types: reference is unique across the table
            references = {r[0] for r in session.query(SecondaryAct.reference).all()}
            celex_anywhere = {r[0] for r in session.query(SecondaryAct.celex).all() if r[0]}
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

        if act_type == "delegated":
            findings += len(acts)         # reported, never inserted here: the register lists them

        if act_type == "implementing":
            new = commission_decisions([r for r in acts if r["celex"] not in celex_anywhere], references)
            meta = describe([r["celex"] for r in new], ask) if new else {}
            titled = [r for r in new if meta.get(r["celex"], {}).get("title")]
            by_month = Counter((meta[r["celex"]]["published"] or "")[:7] for r in titled)
            log.info("[%s] Commission implementing decisions: insert=%d, left out without an English title=%d, "
                     "by month of publication %s", "APPLY" if apply else "DRY-RUN", len(titled),
                     len(new) - len(titled), dict(sorted(by_month.items())))
            findings += len(titled)
            for r in titled[:5]:
                log.info("  insert %s %s %s", r["number"], r["celex"], meta[r["celex"]]["title"][:90])
            if apply and titled:
                session = session_factory()
                try:
                    session.add_all([decision_row(r, meta[r["celex"]]) for r in titled])
                    session.commit()
                    log.info("[OK] implementing: inserted %d decisions", len(titled))
                finally:
                    session.close()

        empty = [r for r in rows if not r.parent_celex and (all_parents or r.celex in {s["celex"] for s in source})]
        parents: dict = {}
        for _ in range(2 if all_parents else passes):
            parents.update(basic_acts(sorted(r.celex for r in empty if r.celex not in parents), ask))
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
    if reconcile and findings:
        print(f"[SYNC_STATUS] degraded: secondary acts reconcile found {findings} published act(s) the table "
              f"lacked (Commission implementing decisions {'inserted' if apply else 'not written, dry run'}; "
              "delegated acts only reported)", flush=True)
    return rc


def main(argv: list[str] | None = None) -> int:
    today = datetime.now(timezone.utc).date()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write; without it nothing is written")
    ap.add_argument("--dry-run", action="store_true", help="the default")
    ap.add_argument("--type", action="append", choices=sorted(TYPES), help="repeatable; default both")
    ap.add_argument("--from", dest="start", type=date.fromisoformat, help="default: 45 days ago")
    ap.add_argument("--to", dest="end", type=date.fromisoformat, default=today)
    ap.add_argument("--modified-days", type=int, default=7,
                    help="also read acts Cellar modified in these days; 0 skips (--reconcile skips it)")
    ap.add_argument("--all-parents", action="store_true", help="fill every empty parent, not only the window's")
    ap.add_argument("--reconcile", action="store_true",
                    help="weekly: read everything from January 2026 twice; report degraded if anything was missing")
    a = ap.parse_args(argv)
    if a.apply and a.dry_run:
        ap.error("--apply and --dry-run exclude each other")
    from core.database import SessionLocal

    start = a.start or (RECONCILE_FROM if a.reconcile else today - timedelta(days=45))
    days = 0 if a.reconcile or a.start else a.modified_days
    since = datetime.now(timezone.utc) - timedelta(days=days) if days else None
    return run(SessionLocal, modified_since=since, types=a.type or sorted(TYPES), start=start,
               end=a.end, all_parents=a.all_parents, apply=a.apply,
               passes=2 if a.reconcile or a.start else 1, reconcile=a.reconcile)   # a backfill reads twice


if __name__ == "__main__":
    sys.exit(main())
