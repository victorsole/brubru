"""Council meetings and agendas are read from the Council's public register (15 Dec 2026, B027).

/council-meetings and /council-oj-agendas read a table filled once, on 5 June 2026, and
served nothing after early June. They now read the register papers Brubru collects three
times a day: an agenda is one paper, a meeting is the papers of one configuration and day.

These tests call the real route handlers over a fake session that answers the three
queries the module sends, so a crash in the handlers, the grouping or the envelope shows
here. No database, no network.
"""
from __future__ import annotations

import inspect
import pathlib
import re
import sys
import uuid
from datetime import date, datetime, timezone

import pytest
from fastapi import HTTPException
from starlette.requests import Request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from api.v1 import _council_meetings_from_register as reg  # noqa: E402
from api.v1 import council_register as cr  # noqa: E402


def _ts(day: str) -> datetime:
    return datetime.fromisoformat(day).replace(tzinfo=timezone.utc)


def _paper(ref, title, doc_day, meeting_day, text=""):
    return {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, ref)), "external_id": ref, "title": title,
            "url": f"https://data.consilium.europa.eu/doc/document/{ref}/en/pdf",
            "published_date": _ts(doc_day), "created_at": _ts(doc_day), "updated_at": _ts(doc_day),
            "updated_date": None, "meeting_date": meeting_day, "html_content": text, "summary": None}


GAC = "Council (General Affairs), 16 June 2026"
PAPERS = [
    _paper("CM-3086-2026-INIT", f"Provisional agenda: {GAC}", "2026-06-01", "2026-06-16", "first agenda"),
    _paper("ST-9939-2026-INIT", f"Provisional agenda: {GAC}", "2026-06-15", "2026-06-16", "final agenda"),
    _paper("ST-9939-2026-REV-1", f"Provisional agenda: {GAC}", "2026-06-15", "2026-06-16",
           "PROVISIONAL AGENDA\n\n1. Adoption of the agenda\n\n2. Enlargement"),
    _paper("ST-9940-2026-INIT", f"List of 'A' items: {GAC}", "2026-06-15", "2026-06-16", "a items"),
    _paper("CM-3320-2026-INIT", f"List of adopted 'A' items: {GAC}", "2026-06-16", "2026-06-16",
           "LIST OF ADOPTED 'A' ITEMS\n\nCouncil Decision on the fisheries partnership"),
    _paper("ST-10669-2026-INIT", f"Draft minutes: {GAC}", "2026-07-01", "2026-06-16", "minutes"),
    # A two-day session: the stored date is the first day, the adopted list is dated the second.
    _paper("ST-9410-2026-INIT", "Provisional agenda: Council (Justice and Home Affairs), 4 and 5 June 2026",
           "2026-06-03", "2026-06-04", "JHA agenda"),
    _paper("CM-3160-2026-INIT", "List of adopted 'A' items: Council (Justice and Home Affairs), 5 June 2026",
           "2026-06-05", "2026-06-05", "JHA adopted"),
    # Two formations of one configuration on the same day stay two meetings.
    _paper("ST-15000-2026-INIT", "Provisional agenda: Council (Foreign Affairs), 17 November 2026",
           "2026-11-13", "2026-11-17", "FAC agenda"),
    _paper("ST-15001-2026-INIT", "Provisional agenda: Council (Foreign Affairs/Defence), 17 November 2026",
           "2026-11-13", "2026-11-17", "FAC defence agenda"),
    _paper("ST-16744-2026-INIT", "Provisional agenda: Council (Environment), 11 December 2026",
           "2026-12-10", "2026-12-11", "Environment agenda: Regulation 2023/0123(COD) for a general approach"),
    # A meeting whose agenda Brubru does not hold.
    _paper("ST-16543-2026-INIT", "List of 'A' items: Council (Economic and Financial Affairs), 11 December 2026",
           "2026-12-10", "2026-12-11", "ECOFIN a items"),
]


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def scalars(self):
        return iter(self._rows)


class _Query:
    def filter(self, *a, **k):
        return self

    def first(self):
        return None


class FakeSession:
    """Answers the module's three statements the way Postgres would on PAPERS."""

    def __init__(self, papers):
        self.papers = papers
        self.statements = []

    def execute(self, stmt, params=None):
        sql, params = str(stmt), params or {}
        self.statements.append(sql)
        if "extra_metadata->>'meeting_date'" in sql:
            rx = re.compile(params["rx"])
            return _Result([{k: p[k] for k in ("id", "external_id", "title", "url", "published_date",
                                               "created_at", "updated_at", "updated_date", "meeting_date")}
                            for p in self.papers if rx.search(p["title"])])
        if sql.startswith("SELECT id FROM institutional_publications"):
            q = (params.get("q") or "").strip("%").lower()
            proc = (params.get("p") or "").strip("%").lower()
            out = []
            for p in self.papers:
                if p["id"] not in params["ids"]:
                    continue
                if q and not any(q in (p[k] or "").lower() for k in ("title", "external_id", "html_content")):
                    continue
                if proc and proc not in (p["html_content"] or "").lower():
                    continue
                out.append(p["id"])
            return _Result(out)
        if sql.startswith("SELECT id, html_content, summary"):
            return _Result([{"id": p["id"], "html_content": p["html_content"], "summary": p["summary"]}
                            for p in self.papers if p["id"] in params["ids"]])
        raise AssertionError(f"unexpected statement: {sql[:80]}")

    def query(self, *a, **k):
        return _Query()

    def rollback(self):
        pass


def _request(path):
    return Request({"type": "http", "method": "GET", "path": path, "query_string": b"", "headers": [],
                    "server": ("test", 443), "scheme": "https"})


def _meetings(db, **kw):
    args = dict(q=None, council_configuration=None, interinstitutional_ref=None, published_from=None,
                published_to=None, updated_from=None, updated_to=None, limit=25, page=1)
    args.update(kw)
    r = cr.list_council_meetings(request=_request("/api/v1/council-meetings"), user=None, db=db, **args)
    return r.model_dump()


def _agendas(db, **kw):
    args = dict(q=None, council_configuration=None, interinstitutional_ref=None, published_from=None,
                published_to=None, updated_from=None, updated_to=None, limit=25, page=1)
    args.update(kw)
    r = cr.list_council_oj_agendas(request=_request("/api/v1/council-oj-agendas"), user=None, db=db, **args)
    return r.model_dump()


# ------------------------------------------------------------------ the pieces

def test_the_sql_title_pattern_matches_every_kind_of_paper():
    # The pattern travels as a bound parameter: doubled quotes would be two quote
    # characters, and matched only the agendas and the minutes (615 of 1,282 papers).
    assert "''" not in reg._SQL_TITLE
    for kind in reg.KINDS:
        assert re.search(reg._SQL_TITLE, f"{kind}: Council (General Affairs), 16 June 2026"), kind
    assert not re.search(reg._SQL_TITLE, "Provisional agenda: Coreper (Part 2), 16 December 2026")


@pytest.mark.parametrize("name, code, part, display", [
    ("General Affairs", "GAC", None, "General Affairs Council"),
    ("Foreign Affairs/Trade", "FAC", "Trade", "Foreign Affairs Council (Trade)"),
    ("General Affairs/ Cohesion", "GAC", "Cohesion", "General Affairs Council (Cohesion)"),
    ("Foreign Affairs with Defence Ministers", "FAC", "Defence", "Foreign Affairs Council (Defence)"),
    ("Competitiveness (Internal Market, Industry, Research and Space)", "COMPET", None, "Competitiveness Council"),
    ("Economic and Financial Affairs/Budget", "ECOFIN", "Budget", "Economic and Financial Affairs Council (Budget)"),
    ("Something New", None, None, "Council (Something New)"),
])
def test_configuration_names_map_to_the_codes_the_other_routes_use(name, code, part, display):
    assert reg.configuration(name) == (code, part, display)


def test_a_reference_is_printed_the_way_the_council_prints_it():
    assert reg.reference("ST-9939-2026-REV-1") == "ST 9939 2026 REV 1"


def test_papers_group_into_meetings():
    by_key = {m.key: m for m in reg.group_meetings(reg.load_papers(FakeSession(PAPERS)))}
    assert set(by_key) == {"gac-2026-06-16", "jha-2026-06-04", "fac-2026-11-17", "fac-defence-2026-11-17",
                           "envi-2026-12-11", "ecofin-2026-12-11"}
    jha = by_key["jha-2026-06-04"]
    assert jha.end == date(2026, 6, 5) and len(jha.papers) == 2, "the second day's paper joins the session"
    assert by_key["gac-2026-06-16"].latest(reg.AGENDA).external_id == "ST-9939-2026-REV-1"
    assert by_key["ecofin-2026-12-11"].latest(reg.AGENDA) is None


# ------------------------------------------------------------------ the routes

def test_the_meetings_route_serves_each_meeting_with_its_papers_and_text():
    out = _meetings(FakeSession(PAPERS))
    assert out["total"] == 6
    ids = [m["id"] for m in out["data"]]
    assert ids[:2] == ["envi-2026-12-11", "ecofin-2026-12-11"], "newest first, then by key"
    gac = next(m for m in out["data"] if m["id"] == "gac-2026-06-16")
    assert gac["title"] == "General Affairs Council, 16 June 2026"
    assert gac["council_configuration"] == "GAC" and gac["meeting_date"] == date(2026, 6, 16)
    assert gac["document_ref"] == "ST 9939 2026 REV 1" and gac["document_date"] == date(2026, 6, 16)
    assert [d["kind"] for d in gac["documents"]][0] == "Provisional agenda" and len(gac["documents"]) == 6
    assert "2. Enlargement" in gac["body_txt"], "the latest agenda's text"
    assert "fisheries partnership" in gac["body_txt"], "the adopted 'A' items"
    assert "first agenda" not in gac["body_txt"], "older agenda versions are listed, not repeated"
    assert gac["public_url"].endswith("ST-9939-2026-REV-1/en/pdf")
    assert gac["creation_date"] is not None and gac["updated_date"] is not None


def test_the_meetings_route_filters():
    db = FakeSession(PAPERS)
    assert [m["id"] for m in _meetings(db, council_configuration="fac")["data"]] == \
        ["fac-defence-2026-11-17", "fac-2026-11-17"]
    assert [m["id"] for m in _meetings(db, council_configuration="ENV")["data"]] == ["envi-2026-12-11"]
    assert [m["id"] for m in _meetings(db, interinstitutional_ref="2023/0123(COD)")["data"]] == ["envi-2026-12-11"]
    assert [m["id"] for m in _meetings(db, q="fisheries")["data"]] == ["gac-2026-06-16"]
    window = _meetings(db, published_from=date(2026, 6, 1), published_to=date(2026, 6, 30))
    assert sorted(m["id"] for m in window["data"]) == ["gac-2026-06-16", "jha-2026-06-04"]
    page2 = _meetings(db, limit=4, page=2)
    assert page2["total"] == 6 and len(page2["data"]) == 2


def test_the_agendas_route_serves_one_item_per_agenda_paper():
    out = _agendas(FakeSession(PAPERS))
    assert out["total"] == 7, "every agenda paper and version, no A-item lists or minutes"
    first = out["data"][0]
    assert first["document_ref"] == "ST 16744 2026 INIT" and first["council_configuration"] == "ENVI"
    assert first["meeting_date"] == date(2026, 12, 11) and first["document_date"] == date(2026, 12, 10)
    assert "general approach" in first["body_txt"]
    gac = [a["document_ref"] for a in _agendas(FakeSession(PAPERS), council_configuration="GAC")["data"]]
    assert gac == ["ST 9939 2026 REV 1", "ST 9939 2026 INIT", "CM 3086 2026 INIT"]


def test_the_item_routes_find_by_key_reference_or_paper_id_and_404_otherwise():
    db = FakeSession(PAPERS)
    got = cr.get_council_meeting(item_id="gac-2026-06-16", user=None, db=db)
    assert got.id == "gac-2026-06-16"
    paper_id = PAPERS[4]["id"]
    assert cr.get_council_meeting(item_id=paper_id, user=None, db=db).id == "gac-2026-06-16"
    for ref in ("ST 9939 2026 REV 1", "ST-9939-2026-REV-1", PAPERS[2]["id"]):
        assert cr.get_council_oj_agenda(item_id=ref, user=None, db=db).document_ref == "ST 9939 2026 REV 1"
    for call, raw in ((cr.get_council_meeting, "gac-1999-01-01"), (cr.get_council_oj_agenda, "ST-1-2026-INIT")):
        with pytest.raises(HTTPException) as e:
            call(item_id=raw, user=None, db=db)
        assert e.value.status_code == 404


def test_the_four_handlers_run_off_the_event_loop_in_v1_and_v2():
    # O213: production runs one server process; a handler that never awaits must be a plain
    # function so FastAPI runs it in its thread pool. The register read is a 70-500 ms pass.
    from api.v2.council import council_register as v2
    for module in (cr, v2):
        for name in ("list_council_meetings", "get_council_meeting", "list_council_oj_agendas", "get_council_oj_agenda"):
            assert not inspect.iscoroutinefunction(getattr(module, name)), f"{module.__name__}.{name} is async"
