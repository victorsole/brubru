#!/usr/bin/env python3.12
"""
Recurring ingest of new Official Journal legislation (L and C series) from Cellar into eu_laws.

Why this exists
---------------
Found 15 September 2026: eu_laws had no recurring ingest. Its rows came from
the November 2025 Publications Office bulk export (LEG_2025-11) plus hand
one-shots, so 1,856 OJ L regulations, directives and decisions published since
then were missing, including the Digital Omnibus on AI. The scheduled
sync_eurlex_via_sparql.py was meant to write new acts to legislative_carriages,
never to eu_laws (it never wrote a row; retired 17 Oct 2026).

What it does
------------
1. Asks Cellar SPARQL for the sector-3 acts (legal acts, every type) in the OJ
   L series whose OJ publication date falls in the window, one calendar month
   per query and paged with OFFSET, so nothing is truncated by a LIMIT.
2. Keeps the CELEX shapes eu_laws holds (the rule of migration 299): 3 + year +
   type letter + number, an optional "(NN)" and corrigendum "R(NN)" suffixes.
   Until 17 Oct 2026 it kept 3YYYY[RLD]NNNN only, so 150 acts with an English
   text published since 1 Nov 2025 never arrived: 117 budget acts (B), 23
   Commission recommendations (H), 7 corrigenda and 3 others. International
   agreements (sector 2) are not legal acts of the corpus and stay out.
3. Skips CELEX already in eu_laws (checked against the full candidate list,
   not a sample).
4. Skips acts that have no English title. Publications Office metadata lags up
   to two working days, and most corrigenda (930 of 937 since 1 Nov 2025)
   correct other language versions only, so they never get one. They are NOT
   written with a placeholder: the hot tier's rolling window (--days 14) picks
   one up if its English title appears within 14 days of publication; after
   that only a --since backfill does.
5. Inserts a row with xml_path = cellar://..., the same convention as the
   one-shot ingests, with the Publications Office's metadata in its own
   columns (authors, in_force, eli, the three date columns, procedures), read
   by leg_export_metadata.cellar_facts like the backfill of 16 Oct 2026, plus
   the OEIL references of legislative_carriages. extra_metadata keeps what has
   no column (oj_publication_date, eea_relevance, responsible_dg, amends,
   based_on, cellar_work); in_force, eli and entry_into_force are no longer
   copied there (a missing flag was stored as false, so 228 rows contradicted
   the column). The hot tier then runs fetch_eu_law_bodies.py, which stores the
   text (body_txt, body_html) of every row still without one.
6. Catch-up: the metadata of a new act can follow days later, so every run
   re-reads the laws it inserted in the last 7 days with any metadata column
   empty, and those of the last 30 days still without authors or ELI (dates and
   procedures may simply not exist: most recommendations and budget acts carry
   none, so re-asking for them for a month would be noise). It fills the empty
   columns only, keeping the change signal (a fill is not a change of the
   record, Victor's rule of 16 Oct 2026). in_force, once set, belongs to
   refresh_eu_laws_in_force.py.
7. Records a sync_runs row (source_key eu_laws_cellar): degraded when an act
   was inserted without its metadata (Cellar down, out of time, or silent on
   that act), failed and a non-zero exit on failure, so a broken run is visible
   rather than silent.

8. Two additions of 10 Dec 2026 (O264), after a measurement against Cellar:
   - The C series. Legal acts are also published there: Council decisions
     appointing members of boards and committees, Council recommendations on
     fiscal plans, ESRB recommendations. Their CELEX number has five digits
     with a leading zero (32026D06409). The query asked for OJ L only, so of
     334 such regulations, directives and decisions of 2024 to 2026 the table
     held the 266 of the bulk export and none published after it.
   - A second source for the same question. Cellar's SPARQL stops listing an
     act while it re-indexes it after a modification: the 11 acts of Friday
     4 Dec 2026 were not listed from that afternoon until Monday evening, and
     a 504 failed a whole run on 5 Dec. Brubru's own Official Journal table
     (oj_entries, filled each morning from the OJ's daily list) had them at
     08:13 on the day. Every run now also reads the window's legal acts from
     that table, loads from it whatever SPARQL did not list, and still runs
     when SPARQL is down. A row loaded this way gets its Cellar metadata from
     the catch-up of step 6.

Idempotent: a re-run inserts nothing it has already inserted.

Usage (from backend/):
    python3.12 scripts/sync_eu_laws_from_cellar.py                 # dry-run, last 14 days
    python3.12 scripts/sync_eu_laws_from_cellar.py --apply
    python3.12 scripts/sync_eu_laws_from_cellar.py --since 2025-11-01 --apply   # backfill
    python3.12 scripts/sync_eu_laws_from_cellar.py --celex 32006R1907 --apply   # one named act, of any age

--celex (5 Nov 2026) loads named acts whatever their date. REACH itself had no row: the export describes it but has no text
for it, so it was never loaded, and the common name REACH found nothing. Older acts carry no OJ date at Cellar, so such a row
starts without an OJ reference and fill_eu_laws_oj_reference.py gives it one.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
import uuid as _uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

from psycopg2.extras import execute_values  # noqa: E402
from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402
from scripts.leg_export_metadata import (OEIL_PAIRS_SQL, Budget, CellarDown, cellar_facts,  # noqa: E402
                                         oeil_procedures)
from scripts.leg_folder import act_date  # noqa: E402
from services.oj_citation import act_citation  # noqa: E402
from services.sync.freshness import record_run  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("eu-laws-cellar")

SPARQL_URL = "https://publications.europa.eu/webapi/rdf/sparql"
SOURCE_KEY = "eu_laws_cellar"
PAGE = 500
# migration 299's rule for a sector-3 CELEX: the shapes eu_laws holds
CELEX_RE = re.compile(r"^3(\d{4})([A-Z])(\d{1,6})(\(\d{2}\))?((?:R\(\d{2}\))*)$")
SPARQL_CELEX = r"^3[0-9]{4}[A-Z][0-9]{1,6}(\\([0-9]{2}\\))?(R\\([0-9]{2}\\))*$"
TYPE_LABEL = {"R": "Regulation", "L": "Directive", "D": "Decision"}
# doc_type_normalized as the corpus spells it (measured 17 Oct 2026): a corrigendum of an R/L/D takes its act's label,
# any other corrigendum "Corrigendum"; H "Recommendation", A "Opinion"; other letters the title's own kind, else "Other"
_KIND_RE = re.compile(r"\b(Regulation|Directive|Decision|Recommendation|Agreement)\b")
META_COLS = ("authors", "in_force", "eli", "entry_into_force", "application_dates", "effect_dates", "procedures")
# the catch-up fills these; in_force is filled daily by refresh_eu_laws_in_force.py, its one writer after the insert
FILL_COLS = tuple(c for c in META_COLS if c != "in_force")
CATCH_UP_DAYS = 30      # re-read a recent law still without authors or ELI
CATCH_UP_ANY_DAYS = 7   # re-read a recent law with any metadata column empty
CELLAR_BUDGET_SECONDS = 600
# "Commission Implementing Regulation (EU) 2026/123 of ..." -> "Commission Implementing Regulation"
# "Council Decision (CFSP) 2026/45 of ..."                -> "Council Decision (CFSP)"
_DOC_TYPE_RE = re.compile(r"^(.*?)\s+(?:\((?:EU|Euratom|EU, Euratom)\)\s+)?(?:No\s+)?\d{4}/\d+")


def _sparql(query: str, retries: int = 3) -> List[Dict[str, str]]:
    last: Optional[Exception] = None
    for attempt in range(retries):
        try:
            r = httpx.post(
                SPARQL_URL,
                data={"query": query, "format": "application/sparql-results+json"},
                timeout=120,
            )
            r.raise_for_status()
            return [
                {k: v["value"] for k, v in b.items()}
                for b in r.json()["results"]["bindings"]
            ]
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning(f"SPARQL attempt {attempt + 1} failed: {type(e).__name__}: {e}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"Cellar SPARQL failed after {retries} attempts: {last}")


def _month_windows(since: date, until: date):
    start = since
    while start <= until:
        nxt = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
        end = min(until, nxt - timedelta(days=1))
        yield start, end
        start = end + timedelta(days=1)


OJ_SERIES = ("L", "C")
# In the C series only the binding kinds are taken: regulations, directives and decisions. The series also carries
# recommendations, opinions and agencies' budget statements under sector-3 numbers (about 1,400 since October 2023);
# whether eu_laws should hold those is a separate decision (register O264), not a side effect of this job.
C_SERIES_KINDS = "RLD"


def discover(since: date, until: date) -> List[Dict[str, str]]:
    """Every sector-3 act published in the OJ's L or C series in [since, until], deduplicated by CELEX."""
    out: Dict[str, Dict[str, str]] = {}
    for series in OJ_SERIES:
        _discover_series(series, since, until, out)
    return list(out.values())


def wanted(celex: str, series: str) -> bool:
    """A sector-3 legal act of a kind this job loads from that series."""
    m = CELEX_RE.match(celex or "")
    return bool(m) and (series != "C" or m.group(2) in C_SERIES_KINDS)


def _discover_series(series: str, since: date, until: date, out: Dict[str, Dict[str, str]]) -> None:
    shape = SPARQL_CELEX if series != "C" else SPARQL_CELEX.replace("[A-Z]", f"[{C_SERIES_KINDS}]", 1)
    for w_from, w_to in _month_windows(since, until):
        offset = 0
        while True:
            q = f"""
            PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
            SELECT ?work ?celex ?pub ?ojn ?ojy ?docdate ?title ?eea ?dg WHERE {{
              ?work cdm:official-journal-act_part_of_collection_document
                    <http://publications.europa.eu/resource/authority/document-collection/OJ-{series}> .
              ?work cdm:official-journal-act_date_publication ?pub .
              FILTER(STR(?pub) >= "{w_from.isoformat()}" && STR(?pub) <= "{w_to.isoformat()}")
              ?work cdm:resource_legal_id_celex ?celex .
              FILTER(REGEX(STR(?celex), "{shape}"))
              OPTIONAL {{ ?work cdm:official-journal-act_number ?ojn . }}
              OPTIONAL {{ ?work cdm:official-journal-act_year ?ojy . }}
              OPTIONAL {{ ?work cdm:work_date_document ?docdate . }}
              OPTIONAL {{ ?work cdm:resource_legal_eea ?eea . }}
              OPTIONAL {{ ?work cdm:resource_legal_responsibility_of_agent ?dg . }}
              OPTIONAL {{
                ?expr cdm:expression_belongs_to_work ?work ;
                      cdm:expression_uses_language
                      <http://publications.europa.eu/resource/authority/language/ENG> ;
                      cdm:expression_title ?title .
              }}
            }}
            ORDER BY ?celex
            LIMIT {PAGE} OFFSET {offset}
            """
            rows = _sparql(q)
            for r in rows:
                c = r.get("celex", "")
                if not wanted(c, series):
                    continue
                r["series"] = series
                prev = out.get(c)
                # multiple OPTIONAL matches multiply rows; keep the one with a title
                if prev is None or (not prev.get("title") and r.get("title")):
                    out[c] = r
            log.info(f"  OJ {series} {w_from}..{w_to} offset {offset}: {len(rows)} rows")
            if len(rows) < PAGE:
                break
            offset += PAGE


# The legal acts of the window as Brubru's own Official Journal table lists them (scripts that fill oj_entries read the
# OJ's daily list each morning). English rows only: the title is the act's English title, as Cellar would give it.
OJ_TABLE_SQL = text("""
    SELECT DISTINCT ON (celex) celex, oj_date, series, oj_number, title
      FROM oj_entries
     WHERE language = 'en' AND series IN ('L', 'C')
       AND oj_date BETWEEN :since AND :until
       AND celex ~ :shape
     ORDER BY celex, oj_date
""")
PG_CELEX = r"^3[0-9]{4}[A-Z][0-9]{1,6}(\([0-9]{2}\))?(R\([0-9]{2}\))*$"
_OJ_NUMBER_RE = re.compile(r"^(?:[A-Z]/)?(\d{4})/(\d+)$")


def oj_table_rows(db_rows) -> List[Dict[str, str]]:
    """oj_entries rows in the shape discover() returns. No `work`: Cellar has not been asked about these."""
    out = []
    for r in db_rows:
        celex = (r["celex"] or "").strip()
        if not wanted(celex, r["series"]) or not (r["title"] or "").strip():
            continue
        row = {"celex": celex, "pub": r["oj_date"].isoformat()[:10], "title": r["title"].strip(),
               "series": r["series"], "discovered_in": "oj_entries"}
        m = _OJ_NUMBER_RE.match((r["oj_number"] or "").strip())
        if m:  # "2026/2650" in the L series, "C/2026/6409" in the C series
            row["ojy"], row["ojn"] = m.group(1), m.group(2)
        out.append(row)
    return out


def merge_sources(from_cellar: List[Dict[str, str]], from_oj_table: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Cellar's row wins where both list an act; the OJ table adds the acts Cellar's SPARQL did not list."""
    seen = {r["celex"] for r in from_cellar}
    return from_cellar + [r for r in from_oj_table if r["celex"] not in seen]


RESOLVER_URL = "https://publications.europa.eu/resource/celex/{celex}"


def cellar_resolves(celex: str) -> Optional[bool]:
    """Does the Publications Office know this CELEX? True, False, or None when it could not be asked.

    The resolver answers from the repository itself, not from the SPARQL index, so it knows an act the index has
    stopped listing (303 for all five acts checked on 10 Dec 2026 while SPARQL listed none of them).
    """
    try:
        r = httpx.head(RESOLVER_URL.format(celex=celex), headers={"Accept": "application/rdf+xml"},
                       follow_redirects=False, timeout=40)
    except httpx.HTTPError:
        return None
    if r.status_code in (301, 302, 303):
        return True
    if r.status_code == 404:
        return False
    return None


def confirm_oj_only(rows: List[Dict[str, str]], resolves=None) -> tuple:
    """(confirmed, refused, unasked) among the acts only the OJ table lists.

    oj_entries.celex is not always the act's CELEX: 137 of its L-series rows of May to September 2026 carry a number
    built from the OJ number (a directive filed as 3YYYYD..., UN regulations and joint-committee decisions filed in
    sector 3), none of which the Publications Office knows. So a row from that table is loaded only once the
    resolver confirms its number. An unanswered question defers the act to the next run; it never guesses.
    """
    resolves = resolves or cellar_resolves
    confirmed, refused, unasked = [], [], []
    for r in rows:
        if r.get("discovered_in") != "oj_entries":
            confirmed.append(r)
            continue
        known = resolves(r["celex"])
        (confirmed if known else refused if known is False else unasked).append(r if known else r["celex"])
    return confirmed, refused, unasked


def discover_celex(celexes: List[str]) -> List[Dict[str, str]]:
    """Named acts, whatever their date. By the typed literal: a FILTER on the string took 4.5 s an act and more."""
    out: Dict[str, Dict[str, str]] = {}
    for celex in celexes:
        rows = _sparql(f"""
        PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
        SELECT ?work ?pub ?ojn ?ojy ?docdate ?title ?eea ?dg ?coll WHERE {{
          ?work cdm:resource_legal_id_celex "{celex}"^^<http://www.w3.org/2001/XMLSchema#string> .
          OPTIONAL {{ ?work cdm:official-journal-act_part_of_collection_document ?coll .
                     FILTER(STRENDS(STR(?coll), "/OJ-L") || STRENDS(STR(?coll), "/OJ-C")) }}
          OPTIONAL {{ ?work cdm:official-journal-act_date_publication ?pub . }}
          OPTIONAL {{ ?work cdm:official-journal-act_number ?ojn . }}
          OPTIONAL {{ ?work cdm:official-journal-act_year ?ojy . }}
          OPTIONAL {{ ?work cdm:work_date_document ?docdate . }}
          OPTIONAL {{ ?work cdm:resource_legal_eea ?eea . }}
          OPTIONAL {{ ?work cdm:resource_legal_responsibility_of_agent ?dg . }}
          OPTIONAL {{
            ?expr cdm:expression_belongs_to_work ?work ;
                  cdm:expression_uses_language
                  <http://publications.europa.eu/resource/authority/language/ENG> ;
                  cdm:expression_title ?title .
          }}
        }}
        LIMIT 20
        """)
        for r in rows:
            r["celex"] = celex
            r["series"] = "C" if (r.get("coll") or "").endswith("/OJ-C") else "L"
            prev = out.get(celex)
            if prev is None or (not prev.get("title") and r.get("title")):
                out[celex] = r
        if not rows:
            log.warning(f"[WARN] {celex}: Cellar does not know this act")
    return list(out.values())


def relations(works: List[str]) -> Dict[str, Dict[str, List[str]]]:
    """amends / based_on CELEX lists per work, in batches."""
    rel: Dict[str, Dict[str, List[str]]] = {}
    for i in range(0, len(works), 60):
        batch = works[i:i + 60]
        values = " ".join(f"<{w}>" for w in batch)
        q = f"""
        PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
        SELECT ?work ?kind ?celex WHERE {{
          VALUES ?work {{ {values} }}
          {{ ?work cdm:resource_legal_amends_resource_legal ?t . BIND("amends" AS ?kind) }}
          UNION
          {{ ?work cdm:resource_legal_based_on_resource_legal ?t . BIND("based_on" AS ?kind) }}
          ?t cdm:resource_legal_id_celex ?celex .
        }}
        """
        for r in _sparql(q):
            d = rel.setdefault(r["work"], {"amends": [], "based_on": []})
            if r["celex"] not in d[r["kind"]]:
                d[r["kind"]].append(r["celex"])
    return rel


def normalized_type(celex: str, title: str) -> str:
    """doc_type_normalized, as the corpus spells it for each kind of sector-3 act."""
    m = CELEX_RE.match(celex)
    letter, corrigendum = m.group(2), bool(m.group(5))
    if letter in TYPE_LABEL:
        return TYPE_LABEL[letter]
    if corrigendum:
        return "Corrigendum"
    if letter == "H":
        return "Recommendation"
    if letter == "A":
        return "Opinion"
    head = re.split(r"\d{4}/\d+", title or "", maxsplit=1)[0]
    k = _KIND_RE.search(head)
    return k.group(1) if k else "Other"


def doc_type_from_title(title: str, type_letter: str, celex: Optional[str] = None) -> str:
    m = _DOC_TYPE_RE.match(title or "")
    if m and 0 < len(m.group(1)) <= 120:
        return m.group(1).strip()
    if type_letter in TYPE_LABEL:
        return TYPE_LABEL[type_letter]
    return normalized_type(celex, title) if celex else "Other"


def oj_reference(celex: str, pub: str, oj_number: Optional[str] = None, oj_year: Optional[str] = None,
                 series: str = "L") -> Optional[str]:
    """"OJ L, YYYY/N, d.m.yyyy" (services/oj_citation.py, the form of every writer of the column). The Official
    Journal's own number when Cellar states it: a corrigendum is published under a number of its own
    (32026D1106R(01) is OJ L 2026/90858), not its act's."""
    if not pub:  # An older act: Cellar states no OJ date for it, so this leaves it to fill_eu_laws_oj_reference.py.
        return None
    m = CELEX_RE.match(celex)
    y, n = m.group(1), int(m.group(3))
    if oj_number and str(oj_number).isdigit():
        y, n = (str(oj_year) if oj_year and str(oj_year).isdigit() else pub[:4]), int(oj_number)
    return act_citation(series if series in OJ_SERIES else "L", y, n, date.fromisoformat(pub[:10]))


def document_date(docdate: Optional[str], pub: str, title: str, celex: Optional[str] = None) -> Optional[str]:
    """Adoption date, guarded against Cellar data errors.

    The date the title gives the act wins (leg_folder.act_date): Cellar held
    work_date_document 2029-09-10 for 32026R2053 ("of 10 September 2026") and
    2021-11-21 for 32024D2955 ("of 21 November 2024"). A corrigendum keeps
    Cellar's date, its own publication. Without a title date, Cellar's, unless
    it is later than the OJ publication date (an act cannot be adopted after it
    is published); failing that, the publication date.
    """
    pub = (pub or "")[:10]
    d = (docdate or "")[:10]
    return act_date(celex, title, d if d and (not pub or d <= pub) else None) or pub or None


def metadata_columns(facts: Optional[Dict], oeil: Optional[set] = None) -> Dict:
    """The seven metadata columns from cellar_facts (one law) and its OEIL references; None where unknown."""
    f = facts or {}
    procs = sorted(set(f.get("procedures") or []) | set(oeil or [])) or None
    return {"authors": f.get("authors"), "in_force": f.get("in_force"), "eli": f.get("eli"),
            "entry_into_force": f.get("entry_into_force"), "application_dates": f.get("application_dates"),
            "effect_dates": f.get("effect_dates"), "procedures": procs}


def build_row(r: Dict[str, str], rel: Dict[str, List[str]], classify, facts: Optional[Dict] = None,
              oeil: Optional[set] = None) -> Dict:
    celex = r["celex"]
    m = CELEX_RE.match(celex)
    year, letter, number = int(m.group(1)), m.group(2), int(m.group(3))
    title = r["title"].strip()
    doc_type = doc_type_from_title(title, letter, celex)
    # in_force, eli and entry_into_force have their own columns (metadata_columns): no second copy here
    meta = {
        "oj_publication_date": r.get("pub", "")[:10],
        "eea_relevance": r.get("eea") in ("1", "true"),
        "responsible_dg": (r.get("dg") or "").rsplit("/", 1)[-1] or None,
        "amends": rel.get("amends", []),
        "based_on": rel.get("based_on", []),
        "cellar_work": r.get("work"),
        "oj_series": r.get("series") or "L",
        # "oj_entries" when Cellar's SPARQL did not list the act and Brubru's own OJ table did
        "discovered_in": r.get("discovered_in") or "cellar",
        "ingested_by": "sync_eu_laws_from_cellar",
    }
    doc_date = document_date(r.get("docdate"), r.get("pub", ""), title, celex)
    return {
        "uuid": str(_uuid.uuid4()),
        "celex": celex,
        "doc_type": doc_type,
        "doc_type_normalized": normalized_type(celex, title),
        "title": title,
        "date": doc_date,
        "oj": oj_reference(celex, r.get("pub", ""), r.get("ojn"), r.get("ojy"), r.get("series") or "L"),
        "area": classify(title, rel.get("amends", []) + rel.get("based_on", [])),
        "basis": [],
        "xml": f"cellar://publications.europa.eu/resource/celex/{celex}",
        "cv": f"OJ_{date.today():%Y-%m}",
        "year": year,
        "letter": letter,
        "number": number,
        "meta": json.dumps(meta),
        **metadata_columns(facts, oeil),
    }


def make_classifier(db, rel: Dict[str, Dict[str, List[str]]], keywords: Dict[str, List]):
    """policy_area for a new act, same taxonomy as the existing eu_laws rows.

    1. Inherit the most common policy_area of the acts it amends or is based on
       (the citation-propagation strategy of final_classification.py). An
       implementing regulation belongs to the area of its basic act.
    2. Otherwise score the title against final_classification's keyword map,
       on WHOLE WORDS. Its own scorer uses substring counts, so "ets" fires
       inside "markets" and "euro" inside "European".
    3. Otherwise NULL. A wrong area is worse than none.
    """
    refs = sorted({c for d in rel.values() for k in ("amends", "based_on") for c in d[k] if c[:1] == "3"})
    area_of: Dict[str, str] = {}
    for i in range(0, len(refs), 1000):
        for c, a in db.execute(
            text("SELECT celex, policy_area FROM eu_laws WHERE celex = ANY(:c) AND policy_area IS NOT NULL"),
            {"c": refs[i:i + 1000]},
        ):
            area_of[c] = a
    patterns = {
        area: [(re.compile(r"\b" + re.escape(kw) + r"\b"), w) for kw, w in kws]
        for area, kws in keywords.items()
    }

    def classify(title: str, linked: List[str]) -> Optional[str]:
        votes: Dict[str, int] = {}
        for c in linked:
            if c in area_of:
                votes[area_of[c]] = votes.get(area_of[c], 0) + 1
        if votes:
            return max(sorted(votes), key=votes.get)
        t = (title or "").lower()
        scores = {}
        for area, pats in patterns.items():
            total = sum(w * min(len(p.findall(t)), 3) for p, w in pats)
            if total:
                scores[area] = total
        if scores and max(scores.values()) >= 2.0:
            return max(sorted(scores), key=scores.get)
        return None

    return classify


INSERT_SQL = text(
    """
    INSERT INTO eu_laws
        (uuid, celex, doc_type, doc_type_normalized, title, date, oj_reference,
         policy_area, legal_basis, xml_path, is_primary_legislation,
         corpus_version, corpus_status, celex_year, celex_type, celex_number,
         extra_metadata, authors, in_force, eli, entry_into_force, application_dates, effect_dates, procedures)
    SELECT :uuid, :celex, :doc_type, :doc_type_normalized, :title, CAST(:date AS date), :oj,
           :area, :basis, :xml, true,
           :cv, 'active', :year, :letter, :number, CAST(:meta AS jsonb),
           CAST(:authors AS text[]), CAST(:in_force AS boolean), :eli, CAST(:entry_into_force AS date[]),
           CAST(:application_dates AS date[]), CAST(:effect_dates AS date[]), CAST(:procedures AS text[])
    WHERE NOT EXISTS (SELECT 1 FROM eu_laws WHERE celex = :celex)
    """
)


CATCH_UP_SQL = text(
    f"SELECT id, celex, {', '.join(FILL_COLS)} FROM eu_laws "
    "WHERE extra_metadata->>'ingested_by' = 'sync_eu_laws_from_cellar' "
    # a law whose notice is not yet published lacks its authors and ELI; dates and procedures may simply not exist
    # (most recommendations and budget acts carry none), so they are re-asked for a week, not a month
    "AND ((created_at > now() - make_interval(days => :days) AND (authors IS NULL OR eli IS NULL)) "
    "OR (created_at > now() - make_interval(days => :any_days) AND ("
    + " OR ".join(f"{c} IS NULL" for c in FILL_COLS) + ")))"
)
FILL_SQL = ("UPDATE eu_laws e SET " + ", ".join(f"{c} = coalesce(e.{c}, v.{c})" for c in FILL_COLS)
            + f" FROM (VALUES %s) AS v (id, {', '.join(FILL_COLS)}) WHERE e.id = v.id AND ("
            + " OR ".join(f"(e.{c} IS NULL AND v.{c} IS NOT NULL)" for c in FILL_COLS) + ") RETURNING e.id")
FILL_TEMPLATE = "(%s, %s::text[], %s, %s::date[], %s::date[], %s::date[], %s::text[])"


def unread_gap(todo, facts: Dict):
    """The run's debt when Cellar gave no metadata for some acts it inserts, else None. cellar_facts leaves out a
    law Cellar did not answer for (unknown, never "none"); the row is inserted without it and the catch-up re-reads
    it, so the run is degraded, not a success (audit of 17 Oct 2026)."""
    unread = [r["celex"] for r in todo if r["celex"] not in facts]
    if not unread:
        return None
    return (f"Cellar gave no metadata for {len(unread)} of {len(todo)} acts inserted "
            f"({', '.join(unread[:5])}{', ...' if len(unread) > 5 else ''}); a later run's catch-up fills it")


def catch_up_fills(rows, facts: Dict, oeil: Dict) -> list:
    """(id, {column: value}) for each law whose EMPTY columns the sources now fill; a set column is never changed."""
    out = []
    for r in rows:
        read = metadata_columns(facts.get(r["celex"]), oeil.get(r["celex"]))
        fill = {c: (read[c] if r[c] is None else None) for c in FILL_COLS}
        if any(v is not None for v in fill.values()):
            out.append((r["id"], fill))
    return out


def catch_up(db, oeil: Dict, apply: bool, budget: Budget) -> int:
    """Fill the metadata the Publications Office published after the insert, keeping the change signal."""
    rows = db.execute(CATCH_UP_SQL, {"days": CATCH_UP_DAYS, "any_days": CATCH_UP_ANY_DAYS}).mappings().all()
    db.rollback()  # no transaction open while Cellar is read
    if not rows:
        log.info("catch-up: no recent law lacks its metadata")
        return 0
    facts = cellar_facts([r["celex"] for r in rows], groups=("dossier", "work", "dates"), log=log.info, budget=budget)
    fills = catch_up_fills(rows, facts, oeil)
    log.info(f"catch-up: {len(rows)} recent laws lack metadata, {len(fills)} can be filled now")
    if not apply or not fills:
        return 0
    db.execute(text("SELECT set_config('brubru.keep_change_signal', txid_current()::text, true)"))
    cur = db.connection().connection.cursor()
    values = [(i, *[f[c] for c in FILL_COLS]) for i, f in fills]
    n = len(execute_values(cur, FILL_SQL, values, template=FILL_TEMPLATE, page_size=len(values), fetch=True))
    db.commit()
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description="Ingest new OJ L acts from Cellar into eu_laws")
    ap.add_argument("--days", type=int, default=14, help="Rolling window when --since is not given")
    ap.add_argument("--since", type=str, help="YYYY-MM-DD, OJ publication date (backfill)")
    ap.add_argument("--until", type=str, help="YYYY-MM-DD, default today")
    ap.add_argument("--celex", action="append", help="A named act of any age, instead of the window. Repeat for more.")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    until = date.fromisoformat(args.until) if args.until else date.today()
    since = date.fromisoformat(args.since) if args.since else until - timedelta(days=args.days)
    started = datetime.now(timezone.utc)
    log.info(f"Window {since} .. {until} (OJ publication date), apply={args.apply}")

    db = SessionLocal()
    try:
        from scripts.eu_law_policy_keywords import AGGRESSIVE_KEYWORDS

        discovery_gap = None
        if args.celex:
            found = discover_celex(args.celex)
            log.info(f"Cellar: {len(found)} of {len(args.celex)} named acts")
        else:
            try:
                from_cellar = discover(since, until)
            except RuntimeError as e:  # Cellar's SPARQL is down: the OJ table still says what was published
                from_cellar = []
                discovery_gap = f"Cellar's list of the window could not be read ({e}); acts taken from oj_entries only"
                log.warning(f"[WARN] {discovery_gap}")
            from_oj = oj_table_rows(db.execute(
                OJ_TABLE_SQL, {"since": since, "until": until, "shape": PG_CELEX}).mappings().all())
            db.rollback()
            found = merge_sources(from_cellar, from_oj)
            log.info(f"Cellar: {len(from_cellar)} legal acts in the OJ L and C series in the window | "
                     f"oj_entries: {len(from_oj)} | listed by oj_entries only: {len(found) - len(from_cellar)}")
            if not found and discovery_gap:
                raise RuntimeError(discovery_gap)

        existing = set()
        celexes = [r["celex"] for r in found]
        for i in range(0, len(celexes), 1000):
            chunk = celexes[i:i + 1000]
            existing |= {
                c for (c,) in db.execute(
                    text("SELECT celex FROM eu_laws WHERE celex = ANY(:c)"), {"c": chunk}
                )
            }
        db.rollback()  # no transaction open while the resolver and Cellar are read
        missing, refused, unasked = confirm_oj_only([r for r in found if r["celex"] not in existing])
        if refused:
            log.info(f"listed by oj_entries under a CELEX the Publications Office does not know, not loaded: "
                     f"{len(refused)} ({', '.join(refused[:5])}{', ...' if len(refused) > 5 else ''})")
        if unasked:
            discovery_gap = discovery_gap or (f"{len(unasked)} acts listed by oj_entries only could not be confirmed "
                                             f"at the resolver ({', '.join(unasked[:5])}); the next run asks again")
            log.warning(f"[WARN] {discovery_gap}")
        no_title = [r["celex"] for r in missing if not (r.get("title") or "").strip()]
        todo = [r for r in missing if (r.get("title") or "").strip()]
        log.info(
            f"already in eu_laws: {len(existing)} | missing: {len(missing)} "
            f"| no English title (deferred; most are corrigenda of other language versions): {len(no_title)} "
            f"| to insert: {len(todo)}"
        )

        works = [r["work"] for r in todo if r.get("work")]
        try:
            rel = relations(works) if works else {}
        except RuntimeError as e:  # amends / based_on are side information: their absence must not stop the insert
            rel = {}
            discovery_gap = discovery_gap or f"relations not read ({e})"
            log.warning(f"[WARN] {discovery_gap}")
        classify = make_classifier(db, rel, AGGRESSIVE_KEYWORDS)
        oeil = oeil_procedures(db.execute(text(OEIL_PAIRS_SQL)).fetchall())
        db.rollback()  # no transaction open while Cellar is read
        budget = Budget(CELLAR_BUDGET_SECONDS)
        facts, metadata_gap = {}, None
        if todo:
            try:
                facts = cellar_facts([r["celex"] for r in todo], groups=("dossier", "work", "dates"),
                                     log=log.info, budget=budget)
            except CellarDown as e:
                metadata_gap = f"Cellar metadata unavailable ({e}): {len(todo)} acts inserted without it"
                log.warning(f"[WARN] {metadata_gap}; a later run's catch-up fills it")
        rows = [build_row(r, rel.get(r.get("work"), {}), classify, facts.get(r["celex"]), oeil.get(r["celex"]))
                for r in todo]
        if not metadata_gap and unread_gap(todo, facts):
            metadata_gap = unread_gap(todo, facts)
            log.warning(f"[WARN] {metadata_gap}")
        with_meta = sum(1 for row in rows if row["authors"] or row["eli"])
        log.info(f"metadata read for {with_meta} of {len(rows)} acts")

        for row in rows[:15]:
            log.info(f"  {row['celex']} | {row['doc_type']} | {row['oj']} | {row['area']} | {row['title'][:70]}")
        if len(rows) > 15:
            log.info(f"  ... and {len(rows) - 15} more")

        if not args.apply and args.celex:
            log.info("[DRY-RUN] nothing written. Re-run with --apply")
            return 0

        if not args.apply:
            try:
                catch_up(db, oeil, False, budget)
            except CellarDown as e:
                log.warning(f"[WARN] catch-up not measured: {e}")
            log.info("[DRY-RUN] nothing written. Re-run with --apply")
            return 0

        inserted = 0
        for i in range(0, len(rows), 200):
            for row in rows[i:i + 200]:
                inserted += db.execute(INSERT_SQL, row).rowcount
            db.commit()

        # Count what actually persisted, not what was attempted.
        persisted = db.execute(
            text("SELECT count(*) FROM eu_laws WHERE celex = ANY(:c)"),
            {"c": [r["celex"] for r in rows]},
        ).scalar() if rows else 0
        log.info(f"[OK] inserted {inserted}; {persisted}/{len(rows)} of this run's acts now present")
        if persisted != len(rows):
            raise RuntimeError(f"persisted {persisted} of {len(rows)} rows")

        if args.celex:  # By hand, for named acts: it is not the day's run, so it records no run and leaves the catch-up to it.
            return 0

        try:
            filled = catch_up(db, oeil, True, budget)
            log.info(f"[OK] catch-up filled the metadata of {filled} recent laws (updated_at kept)")
        except CellarDown as e:
            db.rollback()
            metadata_gap = metadata_gap or f"catch-up stopped: {e}"
            log.warning(f"[WARN] {metadata_gap}")

        # an insert without its metadata is a run that still owes work: degraded, visible on /sync/health
        record_run(
            db, source_key=SOURCE_KEY, tier="daily", status="degraded" if (metadata_gap or discovery_gap) else "success",
            items_added=inserted, started_at=started, error="; ".join(g for g in (discovery_gap, metadata_gap) if g) or None,
        )
        return 0
    except Exception as e:  # noqa: BLE001
        db.rollback()
        log.error(f"[ERROR] {type(e).__name__}: {e}")
        if args.apply:
            record_run(
                db, source_key=SOURCE_KEY, tier="daily", status="failed",
                error=f"{type(e).__name__}: {e}", started_at=started,
            )
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
