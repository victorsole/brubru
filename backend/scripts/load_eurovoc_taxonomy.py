"""Keep eurovoc_concepts level with EuroVoc at Cellar: domains, microthesauri, descriptors.

Every answer is the union of repeated runs (Cellar answers one query with different row
counts, see services/sync/cellar_union). The whole thesaurus is read each time: about
twenty small queries, and EuroVoc releases about twice a year.

It adds concepts, updates what changed, and marks deprecated concepts with the concept
that replaces them. It never removes a concept, never empties a value the source did not
send this time, and keeps labels added here (Catalan).

    python3.12 scripts/load_eurovoc_taxonomy.py            # dry run
    python3.12 scripts/load_eurovoc_taxonomy.py --apply
"""
from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import JSON, BigInteger, Boolean, Column, DateTime, Integer, MetaData, String, Table, Text, insert, inspect, select, update

from services.sync import cellar_union as cu

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("load_eurovoc_taxonomy")

LANGS = ("en", "es", "fr", "it", "nl")
SCHEME = "<http://eurovoc.europa.eu/100141>"
S_DOMAIN = "<http://eurovoc.europa.eu/schema#Domain>"
S_MT = "<http://eurovoc.europa.eu/schema#MicroThesaurus>"
PREFIXES = cu.PREFIXES + (
    "PREFIX skos: <http://www.w3.org/2004/02/skos/core#>\n"
    "PREFIX dct: <http://purl.org/dc/terms/>\n"
    "PREFIX euvoc: <http://publications.europa.eu/ontology/euvoc#>\n"
)
ROW_CAP = 9000
MIN_DESCRIPTORS = 7000

concepts = Table(
    "eurovoc_concepts", MetaData(),
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True),
    Column("concept_uri", Text, nullable=False, unique=True),
    Column("notation", String(24)), Column("concept_type", String(16), nullable=False),
    Column("labels", JSON, nullable=False), Column("alt_labels", JSON),
    Column("domain_uri", Text), Column("microthesaurus_uri", Text), Column("broader_uri", Text),
    Column("deprecated", Boolean, nullable=False, default=False), Column("replaced_by", Text),
    Column("created_at", DateTime(timezone=True)), Column("updated_at", DateTime(timezone=True)),
)
FIELDS = ("notation", "concept_type", "labels", "domain_uri", "microthesaurus_uri", "broader_uri")
MARKS = ("deprecated", "replaced_by")


def _union(query: str, keys, ask) -> list[dict]:
    try:
        return cu.union_select(PREFIXES + query, keys, ask=ask)
    except cu.UnstableAnswer as exc:
        log.warning("[WARN] Cellar answer did not settle (%s); using the %d rows seen", exc, len(exc.rows))
        return exc.rows


def _bucketed(select_clause: str, where: str, keys, ask) -> list[dict]:
    """The same question in eleven slices, by the last character of the concept's URI.

    Cellar answers at most 10,000 rows and refuses (HTTP 500) a sorted page that reaches past
    them, so paging with OFFSET cannot walk the thesaurus.
    """
    out: list[dict] = []
    slices = [f'FILTER(STRENDS(STR(?c), "{d}"))' for d in "0123456789"] + ['FILTER(!REGEX(STR(?c), "[0-9]$"))']
    for part in slices:
        rows = _union(f"SELECT {select_clause} WHERE {{ {where} . {part} }}", keys, ask)
        if len(rows) >= ROW_CAP:
            raise cu.CellarError(f"a slice returned {len(rows)} rows: the answer may be cut")
        out += rows
    return out


def _labels(rows, uri_key: str) -> dict:
    out: dict = defaultdict(dict)
    for r in rows:
        out[r[uri_key]][r["lg"]] = r["label"]
    return out


def read_source(ask=cu.post_query) -> dict[str, dict]:
    """uri -> the concept as EuroVoc has it now. Absent keys mean 'not sent', not 'empty'."""
    langs = ", ".join(f'"{l}"' for l in LANGS)
    out: dict[str, dict] = {}
    for kind, klass in (("domain", S_DOMAIN), ("microthesaurus", S_MT)):
        rows = _union(f"SELECT ?c ?label (LANG(?label) AS ?lg) WHERE {{ ?c a {klass} ; skos:prefLabel ?label . "
                      f"FILTER(LANG(?label) IN ({langs})) }}", ("c", "lg"), ask)
        for uri, lab in _labels(rows, "c").items():
            out[uri] = {"concept_type": kind, "labels": lab,
                        "notation": (lab.get("en", "") or "").split(" ", 1)[0].strip() or None}
    for r in _union(f"SELECT ?c ?d WHERE {{ ?c a {S_MT} ; euvoc:domain ?d }}", "c", ask):
        out.setdefault(r["c"], {"concept_type": "microthesaurus", "labels": {}})["domain_uri"] = r["d"]

    in_scheme = f"?c a skos:Concept ; skos:inScheme {SCHEME}"
    for lg in LANGS:
        rows = _bucketed("?c ?label", f'{in_scheme} ; skos:prefLabel ?label . FILTER(LANG(?label) = "{lg}")',
                         ("c", "label"), ask)
        for r in rows:
            c = out.setdefault(r["c"], {"concept_type": "descriptor", "labels": {},
                                        "notation": r["c"].rsplit("/", 1)[-1]})
            c["labels"][lg] = r["label"]
    mts = {u for u, c in out.items() if c["concept_type"] == "microthesaurus"}
    for field, pattern in (("microthesaurus_uri", f"{in_scheme} ; skos:inScheme ?o . ?o a {S_MT}"),
                           ("broader_uri", f"{in_scheme} ; skos:broader ?o")):
        seen: dict = defaultdict(set)
        for r in _bucketed("?c ?o", pattern, ("c", "o"), ask):
            seen[r["c"]].add(r["o"])
        for uri, values in seen.items():
            if uri in out:
                out[uri][field + "_all"] = values
    dep = _union(f"SELECT ?c ?r WHERE {{ {in_scheme} ; owl:deprecated ?d . FILTER(STR(?d) IN (\"true\", \"1\")) "
                 f"OPTIONAL {{ ?c dct:isReplacedBy ?r }} }}", ("c", "r"), ask)
    for uri, c in out.items():
        if c["concept_type"] == "descriptor":
            c["deprecated"] = False
    replaced: dict = defaultdict(list)
    for r in dep:
        if r["c"] in out:
            out[r["c"]]["deprecated"] = True
            if r.get("r"):
                replaced[r["c"]].append(r["r"])
    for uri, values in replaced.items():
        out[uri]["replaced_by"] = sorted(values)[0]
    mt_domain = {u: out[u].get("domain_uri") for u in mts}
    for c in out.values():
        c.setdefault("microthesaurus_uri_all", set())
        c.setdefault("broader_uri_all", set())
        c["_mt_domain"] = mt_domain
    return out


def _pick(current, values: set):
    """Keep what is stored while the source still says it; otherwise a stable choice."""
    if not values:
        return current
    return current if current in values else sorted(values)[0]


def merged(source: dict, old: dict | None) -> dict:
    old = old or {}
    row = {
        "concept_type": source["concept_type"],
        "notation": source.get("notation") or old.get("notation"),
        "labels": {**(old.get("labels") or {}), **source["labels"]},
        "broader_uri": _pick(old.get("broader_uri"), source["broader_uri_all"]),
        "microthesaurus_uri": _pick(old.get("microthesaurus_uri"), source["microthesaurus_uri_all"]),
        "domain_uri": source.get("domain_uri") or old.get("domain_uri"),
        "deprecated": source.get("deprecated", False),
        "replaced_by": source.get("replaced_by") or (old.get("replaced_by") if source.get("deprecated") else None),
    }
    if row["concept_type"] == "descriptor" and row["microthesaurus_uri"]:
        row["domain_uri"] = source["_mt_domain"].get(row["microthesaurus_uri"]) or row["domain_uri"]
    return row


def plan(held: dict[str, dict], source: dict[str, dict]) -> tuple[list[dict], list[tuple[str, dict]]]:
    inserts, updates = [], []
    for uri, s in source.items():
        old = held.get(uri)
        row = merged(s, old)
        if old is None:
            inserts.append({"concept_uri": uri, **row})
            continue
        # A column the table does not have yet (before the migration) counts as its default.
        changes = {k: v for k, v in row.items() if old.get(k, False if k == "deprecated" else None) != v}
        if changes:
            updates.append((uri, changes))
    return inserts, updates


def run(session_factory, *, apply: bool, ask=cu.post_query, minimum: int = MIN_DESCRIPTORS) -> int:
    source = read_source(ask)
    kinds = Counter(c["concept_type"] for c in source.values())
    log.info("[INFO] EuroVoc at Cellar: %s, deprecated %d", dict(kinds),
             sum(1 for c in source.values() if c.get("deprecated")))
    if kinds["descriptor"] < minimum:
        log.error("[ERROR] only %d descriptors read (expected at least %d): refusing", kinds["descriptor"], minimum)
        return 1
    session = session_factory()
    try:
        # Before migration 351 the two mark columns do not exist: read without them.
        have = {c["name"] for c in inspect(session.connection()).get_columns("eurovoc_concepts")}
        cols = [c for c in concepts.columns if c.name in have]
        held = {r["concept_uri"]: dict(r) for r in session.execute(select(*cols)).mappings()}
        inserts, updates = plan(held, source)
        fields = Counter(k for _, ch in updates for k in ch)
        log.info("[%s] held=%d insert=%d update=%d by field=%s not_in_source=%d",
                 "APPLY" if apply else "DRY-RUN", len(held), len(inserts), len(updates), dict(fields),
                 len(set(held) - set(source)))
        for row in inserts[:5]:
            log.info("  insert %s %s | %s", row["concept_type"], row["concept_uri"], row["labels"].get("en"))
        for uri, changes in updates[:5]:
            log.info("  update %s %s", uri, sorted(changes))
        if apply:
            if not set(MARKS) <= have:
                log.error("[ERROR] migration 351 is not applied: the deprecated columns are missing")
                return 1
            now = datetime.now(timezone.utc)
            for i in range(0, len(inserts), 500):
                session.execute(insert(concepts), [{**r, "created_at": now, "updated_at": now} for r in inserts[i:i + 500]])
            for uri, changes in updates:
                session.execute(update(concepts).where(concepts.c.concept_uri == uri).values(updated_at=now, **changes))
            session.commit()
            log.info("[OK] inserted=%d updated=%d", len(inserts), len(updates))
    finally:
        session.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write; without it nothing is written")
    ap.add_argument("--dry-run", action="store_true", help="the default")
    a = ap.parse_args(argv)
    if a.apply and a.dry_run:
        ap.error("--apply and --dry-run exclude each other")
    from core.database import SessionLocal

    return run(SessionLocal, apply=a.apply)


if __name__ == "__main__":
    sys.exit(main())
