"""/eeas/tenders carries the EEAS's own TED procedures (29 Dec 2026): sole buyer, identified by the notice
as well as named; competition only; one item a procedure; nothing the list already has."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from api.v2.funding import opportunities
from services.scrapers import economy_eeas, eeas_ted
from services.scrapers.economy_common import Item, SourceBlocked, take_partial_reads

UTC = timezone.utc
NAME = "European External Action Service (EEAS)"


def _notice(number, kind="cn-standard", names=(NAME,), ids=("EEAS",), sites=(), procedure=None, **extra):
    return {"publication-number": number, "notice-type": kind, "buyer-name": {"por": list(names)},
            "organisation-identifier-buyer": list(ids), "organisation-internet-address-buyer": list(sites),
            "procedure-identifier": procedure or f"proc-{number}", **extra}


def _row(number, **extra):
    return {"publication_number": number, "title": f"Title {number}", "description": "About <this>",
            "publication_date": datetime(2026, 9, 1), "submission_deadline": None, "contract_folder_id": None, **extra}


@pytest.mark.parametrize("notice, who", [
    (_notice("1-2026"), "own"),
    (_notice("1-2026", ids=(), sites=("https://www.eeas.europa.eu/x",)), "own"),
    (_notice("1-2026", ids=(), sites=()), "name_only"),
    (_notice("1-2026", ids=("echo",), sites=("https://noteeas.europa.eu.example",)), "name_only"),
    (_notice("1-2026", names=(NAME, "DG ECHO")), "joint"),
    (_notice("1-2026", names=("Embassy",)), "other")])
def test_the_buyer_is_the_eeas_only_when_named_and_identified(notice, who):
    assert eeas_ted.buyer(notice) == who


def test_only_own_competitions_not_already_listed_one_a_procedure():
    rows = [_row(n) for n in ("1-2026", "2-2026", "3-2026", "4-2026", "5-2026", "6-2026", "7-2026", "8-2026")]
    notices = {"1-2026": _notice("1-2026", procedure="same"), "2-2026": _notice("2-2026", procedure="same"),
               "3-2026": _notice("3-2026", kind="can-standard"), "4-2026": _notice("4-2026", ids=()),
               "5-2026": _notice("5-2026", procedure="portal-uuid"), "6-2026": _notice("6-2026"),
               "7-2026": _notice("7-2026", kind="pin-only")}
    held = ".../tender-details/portal-uuid-CN see https://ted.europa.eu/en/notice/-/detail/6-2026 and 17-2026"
    chosen, left = eeas_ted.select(rows, notices, held)
    assert [c["publication_number"] for c in chosen] == ["2-2026", "7-2026"]       # 7 is not inside "17-2026"
    assert left == {"not_competition": ["3-2026"], "name_only": ["4-2026"], "held": ["5-2026", "6-2026"],
                    "earlier_notice": ["1-2026"], "not_answered": ["8-2026"], "joint": []}


def test_an_item_carries_the_deadline_ted_states_and_its_status(monkeypatch):
    rows = [_row("1-2026"), _row("2-2026", submission_deadline=datetime(2099, 1, 1, tzinfo=UTC))]
    monkeypatch.setattr(eeas_ted, "read_tables", lambda: (rows, ""))
    monkeypatch.setattr(eeas_ted, "fetch_notices", lambda numbers: {
        "1-2026": _notice("1-2026", **{"deadline-receipt-request": ["2026-09-07T11:00:59-03:00"]}),
        "2-2026": _notice("2-2026")})
    past, ahead = eeas_ted.ted_tenders([])[0]
    assert past.public_url == "https://ted.europa.eu/en/notice/-/detail/1-2026" and past.source_kind == "eeas_ted"
    assert past.extras == {"tender_reference": "proc-1-2026", "status": "closed",
                           "deadline": datetime(2026, 9, 7, tzinfo=UTC)}
    assert ahead.extras["status"] == "open" and past.guid == "1-2026"
    assert "About <this>" in past.body_txt and "About &lt;this&gt;" in past.body_html
    # what this very run already carries is not added again
    own = [Item(body_code="eeas", item_type="tender", title="page", public_url="u",
                body_html='<a href="https://ted.europa.eu/en/notice/-/detail/1-2026">TED</a>')]
    assert [i.guid for i in eeas_ted.ted_tenders(own)[0]] == ["2-2026"]


def test_the_search_is_batched_paced_and_stops_on_a_wall():
    asked, slept = [], []

    def post(url, headers, timeout, json):
        asked.append(json["query"])
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None,
                               json=lambda: {"notices": [{"publication-number": str(len(asked))}]})

    found = eeas_ted.fetch_notices([f"{i}-2026" for i in range(201)], post=post, sleep=slept.append)
    assert sorted(found) == ["1", "2"] and asked[1] == "publication-number IN (200-2026)" and slept == [1.1]
    with pytest.raises(SourceBlocked):
        eeas_ted.fetch_notices(["1-2026"], post=lambda *a, **k: SimpleNamespace(status_code=429))


def test_the_session_is_closed_before_anything_is_fetched(monkeypatch):
    events = []

    class _DB:
        def execute(self, statement):
            sql = str(statement)
            events.append("read")
            if "FROM tenders" in sql:
                return SimpleNamespace(mappings=lambda: [_row("1-2026")])
            assert "<> 'eeas_ted'" in sql          # its own earlier rows must not hide a notice
            return [("u", None, "text")]

        def close(self):
            events.append("closed")

    monkeypatch.setattr(eeas_ted, "SessionLocal", _DB)
    monkeypatch.setattr(eeas_ted, "fetch_notices", lambda numbers: events.append("fetched") or {})
    eeas_ted.ted_tenders([])
    assert events == ["read", "read", "closed", "fetched"]


def test_the_eeas_run_adds_them_and_keeps_its_own_rows_when_ted_fails(monkeypatch):
    monkeypatch.setattr("services.scrapers.agency_procurement.with_portal_notices", lambda body, read: ["own"])
    monkeypatch.setattr(eeas_ted, "ted_tenders", lambda own: (["ted"], {}))
    assert economy_eeas.ingest_eeas_tenders() == ["own", "ted"]

    take_partial_reads()

    def boom(own):
        raise RuntimeError("no answer")

    monkeypatch.setattr(eeas_ted, "ted_tenders", boom)
    assert economy_eeas.ingest_eeas_tenders() == ["own"]
    assert "TED notices could not be read (RuntimeError" in " ".join(take_partial_reads())


def test_funding_opportunities_shows_the_notice_once_and_links_the_eeas_copy(monkeypatch):
    assert "eeas_ted" in str(opportunities._AGENCY_NOT_FT_COPY)
    monkeypatch.setattr(opportunities.ted, "ted_same_as", lambda db, rows, base: {})
    monkeypatch.setattr(opportunities, "live_where", lambda db, alias: [])
    seen = []

    class _DB:
        def execute(self, statement, params):
            seen.append(str(statement))
            return SimpleNamespace(fetchall=lambda: [(7, 99)])

    out = opportunities._same_as(_DB(), [SimpleNamespace(src="ted", rid="7")], "https://x",
                                 {("eeas", "tender"): "/api/v2/eeas/tenders/{item_id}"})
    assert out == {("ted", "7"): ["https://x/api/v2/eeas/tenders/99"]} and "eeas_ted" in seen[0]
