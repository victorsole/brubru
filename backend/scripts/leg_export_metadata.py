"""The Publications Office's metadata for one law, as eu_laws stores it (migrations 301, 302). No database imports.

One reading for every writer of the columns: fill_eu_laws_export_metadata.py (the backfill), import_corpus_update.py
(later exports) and, for laws the export does not hold, Cellar through cellar_facts. Fields:
  - authors: work_created_by_agent, the corporate-body codes (COM, CONSIL, EP, a DG...);
  - in_force: resource_legal_in-force; None when the metadata carries no flag (not false);
  - eli: resource_legal_eli, the one the metadata states on the work (one per folder or none). The table builder's
    regex stopped at "(" and cut 701 ELIs short (32014D0026 is .../26(1)/oj);
  - entry_into_force / application_dates / effect_dates: resource_legal_date_entry-into-force, split by the type each
    date carries (fd_335: EV, MA, MA/PART, MA/PROV, APPLICATION, PE, PE/PART); an untyped date or another code (V,
    DATPUB, DATNOT, ECHLET, P, AU+TARD: 19 dates in the export, 11 in eu_laws) stays an entry-into-force date. The
    placeholders 1001-01-01 and 1002-02-02 (260 entries on 235 export folders) are not dates and are dropped;
  - procedures: links to resource/procedure/YYYY_N[A-Z], as YYYY/NNNN[A-Z] (the OEIL reference without its type).
alias and acronym come from Brubru's curated aliases.csv only.
"""
from __future__ import annotations

import csv
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
TABLES = ROOT / "backend/data/leg_2026-10_table"
COLS = ("alias", "acronym", "authors", "in_force", "eli", "entry_into_force", "application_dates", "effect_dates",
        "procedures")
DATE_COLS = ("entry_into_force", "application_dates", "effect_dates")
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
CDM = "{http://publications.europa.eu/ontology/cdm#}"
OWL = "{http://www.w3.org/2002/07/owl#}"
ANN = "{http://publications.europa.eu/ontology/annotation#}"
EIF = "http://publications.europa.eu/ontology/cdm#resource_legal_date_entry-into-force"
DATE_COLUMN = {"EV": "entry_into_force", "MA": "application_dates", "MA/PART": "application_dates",
               "MA/PROV": "application_dates", "APPLICATION": "application_dates", "PE": "effect_dates",
               "PE/PART": "effect_dates"}
PROCEDURE = re.compile(r"/resource/procedure/(\d{4})_0*(\d{1,4})([A-Z]?)$")
SPARQL = "https://publications.europa.eu/webapi/rdf/sparql"


def procedure_number(uri: str) -> Optional[str]:
    """.../resource/procedure/2012_11 -> 2012/0011, .../2011_901A -> 2011/0901A; internal_proc, pegase -> None."""
    m = PROCEDURE.search(uri or "")
    return f"{m[1]}/{int(m[2]):04d}{m[3]}" if m else None


def type_code(text: Optional[str]) -> str:
    """'{EV|http://.../fd_335/EV}' -> 'EV'."""
    return (text or "").strip().strip("{}").split("|")[0]


def place_dates(pairs) -> dict:
    """{column: sorted dates} from (date, type code) pairs; a date with two types sits in both; placeholders dropped."""
    out = {c: set() for c in DATE_COLS}
    for day, code in pairs:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or "") or int(day[:4]) < 1900:
            continue
        out[DATE_COLUMN.get(code, "entry_into_force")].add(day)
    return {c: sorted(v) or None for c, v in out.items()}


def rdf_facts(corpus_path: Path, folder: str) -> dict:
    """Every metadata column but alias and acronym, as one folder's RDF states it; None where it states nothing."""
    root = ET.parse(Path(corpus_path) / folder / "tree_non_inferred.rdf").getroot()

    def lit(tag):
        return [e.text.strip() for e in root.iter(CDM + tag) if (e.text or "").strip()]

    def res(tag):
        return sorted({e.get(RDF + "resource") for e in root.iter(CDM + tag) if e.get(RDF + "resource")})

    typed = {}
    for d in root.findall(RDF + "Description"):
        p, t = d.find(OWL + "annotatedProperty"), d.find(OWL + "annotatedTarget")
        if p is None or p.get(RDF + "resource") != EIF or t is None or not (t.text or "").strip():
            continue
        k = d.find(ANN + "type_of_date")
        typed.setdefault(t.text.strip(), set()).add(type_code(k.text if k is not None else ""))
    pairs = [(day, code) for day in set(lit("resource_legal_date_entry-into-force")) for code in (typed.get(day) or {""})]
    flag = (lit("resource_legal_in-force") or [""])[0].lower()
    elis = sorted(set(lit("resource_legal_eli")))
    out = place_dates(pairs)
    out.update(authors=[u.rsplit("/", 1)[-1] for u in res("work_created_by_agent")] or None,
               in_force={"true": True, "false": False}.get(flag),
               eli=elis[0] if len(elis) == 1 else None,
               procedures=sorted({p for p in map(procedure_number, res("work_part_of_dossier")) if p}) or None)
    return out


OEIL_PAIRS_SQL = ("SELECT oeil_procedure_ref, celex_numbers FROM legislative_carriages "
                  "WHERE oeil_procedure_ref IS NOT NULL AND celex_numbers IS NOT NULL")


def oeil_procedures(pairs) -> dict:
    """{CELEX: {YYYY/NNNN[A]}} from (oeil_procedure_ref, celex_numbers) rows of legislative_carriages (OEIL_PAIRS_SQL),
    Brubru's Legislative Observatory data: 288 of 288 agree with Cellar (16 Oct 2026)."""
    out = {}
    for ref, celexes in pairs:
        m = re.match(r"\s*(\d{4})/0*(\d{1,4})([A-Z]?)\(", ref or "")
        for c in (celexes or []) if m else []:
            out.setdefault(c, set()).add(f"{m[1]}/{int(m[2]):04d}{m[3]}")
    return out


def merged(column: str, stored, read):
    """What a later export's read of one column stores over the stored value (audit of 16 Oct 2026): the export states
    less than the backfill gathered, so a read never blanks a value, procedures are merged, and a set in_force is left
    to refresh_eu_laws_in_force.py, its daily owner. Returns the stored value when nothing should change."""
    if column == "in_force" and stored is not None:
        return stored
    if column == "procedures":
        return sorted(set(stored or []) | set(read or [])) or None
    return stored if read is None else read


def export_metadata(corpus_path: Path, uuid: str, celex: Optional[str] = None) -> dict:
    """The importer's call: rdf_facts for the folder (celex kept for the signature callers use)."""
    return rdf_facts(corpus_path, uuid)


def folder_of_celex() -> dict:
    """{CELEX: folder} for every export folder (one CELEX each); a folder with text wins over one without. The 11
    without text that eu_laws holds (Directive 2001/83/EC, Regulation 726/2004...) carry full metadata too."""
    out = {}
    with (TABLES / "leg_2026-10_folders.csv").open(encoding="utf-8-sig") as fh:
        for r in sorted(csv.DictReader(fh), key=lambda r: r["has_text"] == "yes"):
            if r["celex"]:
                out[r["celex"]] = r["folder"]
    return out


def aliases() -> dict:
    """{CELEX: (alias, acronym)} from Brubru's curated aliases.csv."""
    with (TABLES / "aliases.csv").open(encoding="utf-8-sig") as fh:
        return {r["celex"]: ((r.get("alias") or "").strip() or None, (r.get("acronym") or "").strip() or None)
                for r in csv.DictReader(fh)}


# Cellar, for laws the export does not hold and for the facts that change after it (in force, procedures). One small
# query per group, so a law with several authors, dates and dossiers does not multiply the rows of the others; each
# call carries a control law and counts only if the control comes back as expected.
CONTROL = "32016R0679"  # GDPR: procedure 2012/0011, in force, created by CONSIL and EP, entered into force 2016-05-24
GROUPS = {
    "dossier": ("?c ?s ?f ?v", "OPTIONAL { ?d cdm:dossier_contains_work ?w . ?d owl:sameAs ?s } "
                            "OPTIONAL { ?w cdm:resource_legal_in-force ?f } "
                            "OPTIONAL { ?w cdm:resource_legal_date_end-of-validity ?v }"),
    "work": ("?c ?a ?e", "OPTIONAL { ?w cdm:work_created_by_agent ?a } OPTIONAL { ?w cdm:resource_legal_eli ?e }"),
    "dates": ("?c ?d ?t", "?w cdm:resource_legal_date_entry-into-force ?d . OPTIONAL { ?ax owl:annotatedSource ?w ; "
                          "owl:annotatedProperty cdm:resource_legal_date_entry-into-force ; owl:annotatedTarget ?d ; "
                          "ann:type_of_date ?t }"),
}


class CellarDown(RuntimeError):
    """Cellar failed the control on several calls in a row, or the time budget ran out: stop, do not split further."""


class SlowDown(Exception):
    """Cellar answered, but not with a result: an HTTP 429 or 503, or a page that is not JSON. Since about 10 Dec 2026
    the Publications Office's SPARQL endpoint does this after a burst of a couple of hundred quick calls, for about a
    minute (14 Dec, from the Mac: the in-force reads stopped after ~275 calls in 6 minutes, the next run's first call got
    an answer that was not JSON, and a minute later the same batches answered). Read as the server asking us to slow
    down; what it actually sends is logged (Budget.notes) so the next run shows it."""


class Budget:
    """Stops a run cleanly: after FAILS_IN_A_ROW failed calls (the endpoint is down or walled, so splitting batches
    would only multiply the calls) or once `seconds` are spent (the caller's timeout must never cut the run blind).

    `pace` is the least time between the starts of two calls and `pause` the wait after a "slow down" answer; both 0 by
    default, which keeps a job's earlier behaviour (a slow-down answer then counts as a failed call). With a pause,
    a slow-down answer is waited out (pause, then twice the pause) and asked again, and the pace doubles for the rest
    of the run; it is never counted as Cellar down, and PAUSES_IN_A_ROW of them in a row stop the run as unreachable."""
    FAILS_IN_A_ROW = 4
    PAUSES_IN_A_ROW = 3
    MAX_PACE = 8.0

    def __init__(self, seconds: Optional[float] = None, pace: float = 0.0, pause: float = 0.0):
        self.deadline = time.monotonic() + seconds if seconds else None
        self.failed = 0
        self.pace = pace
        self.pause = pause
        self.paused = 0      # slow-down answers in a row
        self.pauses = 0      # slow-down answers this run, for the report
        self.notes = []      # what the first failed calls actually received, for the report
        self.slowed_out = False   # stopped because Cellar kept asking to slow down, or its pause outran the budget
        self._last = None

    @property
    def unreachable(self) -> bool:
        """The run stopped because Cellar refused (down, walled, or kept asking to slow down), not for lack of time."""
        return self.failed >= self.FAILS_IN_A_ROW or self.slowed_out

    def check(self):
        if self.deadline and time.monotonic() > self.deadline:
            raise CellarDown("time budget spent")

    def turn(self):
        """Wait for this call's turn under the pace, then check the time budget."""
        if self.pace and self._last is not None:
            wait = self._last + self.pace - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        self.check()
        self._last = time.monotonic()

    def note(self, what: str):
        if len(self.notes) < 5:
            self.notes.append(what)

    def slow_down(self, what: str):
        """Cellar asked us to slow down: wait, then ask again more slowly."""
        self.note(what)
        self.paused += 1
        self.pauses += 1
        if self.paused >= self.PAUSES_IN_A_ROW:
            self.slowed_out = True
            raise CellarDown(f"Cellar answered 'slow down' {self.paused} times in a row (last: {what})")
        wait = self.pause * self.paused
        if self.deadline and time.monotonic() + wait > self.deadline:
            self.slowed_out = True
            raise CellarDown(f"time budget spent waiting for Cellar to answer (last: {what})")
        time.sleep(wait)
        self.pace = min(max(self.pace * 2, 1.0), self.MAX_PACE)

    def result(self, ok: bool):
        self.failed = 0 if ok else self.failed + 1
        if self.failed >= self.FAILS_IN_A_ROW:
            raise CellarDown(f"{self.failed} calls in a row failed the control law")

    def report(self) -> str:
        """One line for the run's log: the pauses taken and what the failed calls received."""
        if not (self.pauses or self.notes):
            return ""
        return (f"Cellar asked to slow down {self.pauses} times (pace now {self.pace:.1f} s); "
                f"failed calls received: {'; '.join(self.notes) or 'nothing recorded'}")


def read_sparql(req, timeout: float, budget: Budget) -> list:
    """Send one SPARQL request in its turn and return the result rows. A 429 or 503, or an answer that is not a
    result, is a request to slow down: with a pause in the budget it is waited out and asked again, otherwise it raises
    like any failed call. What a failed call received goes into budget.notes, so a run's log says which limit it met
    (14 Dec 2026: the jobs swallowed every error, and a timeout, a 403 and a slow-down all read as "Cellar down")."""
    while True:
        budget.turn()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
                status = getattr(r, "status", None)
                ctype = (getattr(r, "headers", None) or {}).get("Content-Type", "")
            try:
                rows = json.loads(body)["results"]["bindings"]
            except (ValueError, KeyError, TypeError):
                raise SlowDown(f"HTTP {status} {ctype[:40]}, {len(body)} bytes, not a result: {body[:80]!r}")
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503):
                budget.note(f"HTTP {e.code}")
                raise
            after = e.headers.get("Retry-After") if e.headers else None
            slow = SlowDown(f"HTTP {e.code}" + (f", Retry-After {after}" if after else ""))
        except SlowDown as e:
            slow = e
        except Exception as e:  # noqa: BLE001 -- noted, then raised as before
            budget.note(f"{type(e).__name__}: {str(e)[:80]}")
            raise
        else:
            budget.paused = 0
            return rows
        if not budget.pause:
            budget.note(str(slow))
            raise slow
        budget.slow_down(str(slow))


def _parse(group: str, rows: list) -> dict:
    got = {}
    for b in rows:
        g = got.setdefault(b["c"]["value"], {"procedures": set(), "flags": set(), "authors": set(), "elis": set(), "pairs": set(), "ends": set()})
        v = lambda k: b.get(k, {}).get("value")
        if group == "dossier":
            if procedure_number(v("s") or ""):
                g["procedures"].add(procedure_number(v("s")))
            if v("f"):
                g["flags"].add(v("f"))
            if v("v"):
                g["ends"].add(v("v")[:10])
        elif group == "work":
            if v("a"):
                g["authors"].add(v("a").rsplit("/", 1)[-1])
            if v("e"):
                g["elis"].add(v("e"))
        elif v("d"):
            g["pairs"].add((v("d")[:10], type_code(v("t"))))
    return got


def _control_ok(group: str, g: Optional[dict]) -> bool:
    if not g:
        return False
    if group == "dossier":
        return "2012/0011" in g["procedures"] and g["flags"] == {"1"}
    if group == "work":
        return {"CONSIL", "EP"} <= g["authors"] and "http://data.europa.eu/eli/reg/2016/679/oj" in g["elis"]
    return ("2016-05-24", "EV") in g["pairs"]


def _call(group: str, batch: list, budget: Budget) -> tuple:
    """One query for `batch` plus the control law: (the control came back as expected, what Cellar returned)."""
    sel, pattern = GROUPS[group]
    values = " ".join(f'"{c}"^^<http://www.w3.org/2001/XMLSchema#string>' for c in batch + [CONTROL])
    q = ("PREFIX cdm: <http://publications.europa.eu/ontology/cdm#> PREFIX owl: <http://www.w3.org/2002/07/owl#> "
         "PREFIX ann: <http://publications.europa.eu/ontology/annotation#> "
         f"SELECT {sel} WHERE {{ VALUES ?c {{ {values} }} ?w cdm:resource_legal_id_celex ?c . {pattern} }}")
    try:
        req = urllib.request.Request(SPARQL + "?" + urllib.parse.urlencode({"query": q, "format": "application/sparql-results+json"}),
                                     headers={"Accept": "application/sparql-results+json"})
        got = _parse(group, read_sparql(req, 60, budget))
    except CellarDown:
        raise
    except Exception:
        got = {}
    ok = _control_ok(group, got.get(CONTROL))
    budget.result(ok)
    return ok, got


def _cellar_answers(group: str, budget: Budget) -> bool:
    """The control law asked alone. It tells a Cellar that is down from a batch Cellar cannot answer in time: rows
    6720-6799 of eu_laws timed out at 60 s every night from 24 Nov 2026 while the control alone answered in under a
    second, and the retry plus the first halving made four failures in a row, so the in-force refresh stopped at 19%
    for four nights calling Cellar unreachable. A control that answers resets the count of failures in a row."""
    return _call(group, [], budget)[0]


def _ask(group: str, batch: list, budget: Budget) -> dict:
    ok, got = _call(group, batch, budget)
    if not ok:
        return {}
    # "seen": Cellar returned the law at all (an unknown CELEX gives no row); its facts may still be empty
    return {c: {**got[c], "seen": True} if c in got else {"procedures": set(), "flags": set(), "authors": set(),
                                                          "elis": set(), "pairs": set(),
                                                          "ends": set(), "seen": False} for c in batch}


def _ask_or_split(group: str, batch: list, budget: Budget) -> dict:
    """Split in halves a batch Cellar does not answer: Cellar times out on some batches of 80 that answer at once in
    tens (16 Oct 2026). After a failed batch the control is asked alone: if it answers, Cellar is up and the batch is
    the problem, so it is split at once (asking it again would cost another 60 s timeout); if it does not, the batch
    is asked once more, and four failed calls in a row raise CellarDown via the budget. A law that fails alone is
    left out: unknown, never "none"."""
    for attempt in range(2):
        got = _ask(group, batch, budget)
        if got:
            return got
        if _cellar_answers(group, budget):
            break
        time.sleep(3 * (attempt + 1))
    if len(batch) == 1:
        return {}
    mid = len(batch) // 2
    return {**_ask_or_split(group, batch[:mid], budget), **_ask_or_split(group, batch[mid:], budget)}


def cellar_facts(celexes: list, groups=("dossier",), cache: Optional[Path] = None, batch: int = 80, log=print,
                 budget: Optional[Budget] = None) -> dict:
    """{CELEX: {column: value}} from Cellar for the asked groups ('dossier': procedures, in_force; 'work': authors,
    eli; 'dates': the three date columns). With a cache file, only laws missing from it are asked; a law Cellar does
    not answer for is absent (unknown)."""
    store = json.loads(cache.read_text()) if cache and cache.exists() else {}
    budget = budget or Budget()
    for group in groups:
        todo = [c for c in celexes if group not in store.get(c, {})]
        for i in range(0, len(todo), batch):
            for c, g in _ask_or_split(group, todo[i:i + batch], budget).items():
                if group == "dossier":
                    flag = next(iter(g["flags"])) if len(g["flags"]) == 1 else None
                    part = {"procedures": sorted(g["procedures"]) or None, "in_force": {"1": True, "0": False}.get(flag),
                            "end_validity": sorted(g.get("ends") or []) or None, "seen": g["seen"]}
                elif group == "work":
                    part = {"authors": sorted(g["authors"]) or None, "eli": next(iter(g["elis"])) if len(g["elis"]) == 1 else None}
                else:
                    part = place_dates(g["pairs"])
                store.setdefault(c, {})[group] = part
            if cache and ((i // batch) % 25 == 24 or i + batch >= len(todo)):
                cache.write_text(json.dumps(store))
                log(f"[INFO]   Cellar {group}: {min(i + batch, len(todo))} of {len(todo)} asked")
    return {c: {k: v for part in store[c].values() for k, v in part.items()}
            for c in celexes if c in store and all(g in store[c] for g in groups)}
