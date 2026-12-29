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


def test_a_ted_copy_is_hidden_while_another_row_names_the_procedure_or_notice():
    """The list's own condition, run by a database (sqlite with Postgres's two functions)."""
    import sqlite3

    from api.v2 import economy_endpoints

    db = sqlite3.connect(":memory:")
    db.create_function("strpos", 2, lambda s, x: None if s is None or x is None else s.find(x) + 1)
    db.create_function("concat_ws", -1, lambda sep, *a: sep.join(str(x) for x in a if x is not None))
    db.execute("CREATE TABLE economy_items (id INTEGER, body_code TEXT, item_type TEXT, source_kind TEXT, "
               "public_url TEXT, body_html TEXT, body_txt TEXT, tender_reference TEXT, guid TEXT, removed_at TEXT)")
    rows = [
        (1, "eeas_ted", "ted/1", None, "uuid-a", "1-2026", None),     # the page lists it by procedure
        (2, "html", "page/a", "see tender-details/uuid-a-CN", None, "g", None),
        (3, "eeas_ted", "ted/3", None, "uuid-b", "3-2026", None),     # by the notice number
        (4, "html", "page/b", "TED 3-2026", None, "g", None),
        (5, "eeas_ted", "ted/5", None, "uuid-c", "5-2026", None),     # named only by a removed row
        (6, "html", "page/c", "uuid-c", None, "g", "2026-01-01"),
        (7, "eeas_ted", "ted/7", None, None, "7-2026", None),         # no procedure id, nothing else
        (8, "eeas_ted", "ted/8", None, "uuid-d", "8-2026", None),     # named only by its own kind
        (9, "eeas_ted", "ted/9", "uuid-d", "other", "9-2026", None),
        (10, "eeas_ted", "ted/10", None, "", "10-2026", None),         # an empty reference names nothing
    ]
    db.executemany("INSERT INTO economy_items VALUES (?, 'eeas', 'tender', ?, ?, NULL, ?, ?, ?, ?)", rows)
    condition = economy_endpoints._NO_SECOND_EEAS_COPY.format(live=" AND o.removed_at IS NULL")
    listed = [r[0] for r in db.execute(f"SELECT id FROM economy_items WHERE {condition} ORDER BY id")]
    assert listed == [2, 4, 5, 6, 7, 8, 9, 10]


@pytest.mark.parametrize("body, item_type, applies", [
    ("eeas", "tender", True), ("eeas", "topic", False), ("easa", "tender", False)])
def test_the_list_and_its_count_carry_the_condition_for_eeas_tenders_only(monkeypatch, body, item_type, applies):
    from api.v2 import _removed_column, economy_endpoints

    monkeypatch.setattr(_removed_column, "has_removed_at", lambda db: True)
    monkeypatch.setattr(_removed_column, "has_superseded_by", lambda db: False)
    seen = []

    class _DB:
        def execute(self, statement, params=None):
            seen.append(str(statement))
            return SimpleNamespace(scalar=lambda: 0, fetchall=lambda: [])

    economy_endpoints._list_items(_DB(), body, item_type, None, None, None, "recent", 1, 10, include_removed=True)
    assert len(seen) == 2
    assert [("o.removed_at IS NULL" in s and "eeas_ted" in s) for s in seen] == [applies, applies]


def _portal(reference, **extra):
    return {"tender_reference": reference, "title": f"Title {reference}", "description": "Guards <night>",
            "contract_type": "Services", "published_at": datetime(2022, 3, 1, tzinfo=UTC),
            "deadline": datetime(2022, 4, 1, tzinfo=UTC),
            "source_url": f"https://portal/tender-details/{reference}", **extra}


def _portal_db(monkeypatch, rows, pages, events=None):
    class _DB:
        def execute(self, statement):
            sql = str(statement)
            if "FROM ft_calls_for_tenders" in sql:
                assert "status = 'closed'" in sql and "is_test IS NOT TRUE" in sql
                return SimpleNamespace(mappings=lambda: rows)
            assert "removed_at IS NULL" in sql and "<> 'eeas_ted'" in sql
            return pages

        def close(self):
            events is None or events.append("closed")

    monkeypatch.setattr(eeas_ted, "SessionLocal", _DB)
    # TED shows every one of them as the EEAS's own, unless a test says otherwise
    monkeypatch.setattr(eeas_ted, "fetch_procedures", lambda ids: {i: [_notice("1-2026")] for i in ids})


def test_closed_portal_procedures_are_listed_once_unless_a_page_names_them(monkeypatch):
    rows = [_portal("aaa-CN"), _portal("bbb"), _portal("ccc-CN"), _portal("ddd-CN"), _portal("ddd-PIN"),
            _portal("eee-CN"), _portal("old-CN", published_at=datetime(2017, 1, 1, tzinfo=UTC),
                                       deadline=datetime(2017, 2, 1, tzinfo=UTC)),
            _portal("run-CN"), _portal("fff-CN")]
    pages = [("https://eeas/page", '<a href="https://portal/tender-details/aaa-CN">portal</a>', None, None, "html"),
             (rows[2]["source_url"], None, "ccc-CN", "EEAS/DEL/2022/OP/1", "eeas_ft_notice")]
    events = []
    _portal_db(monkeypatch, rows, pages, events)
    own = [Item(body_code="eeas", item_type="tender", title="t", public_url="u", body_txt="procedure bbb",
                source_kind="html"),
           Item(body_code="eeas", item_type="tender", title="t", public_url="https://portal/tender-details/run-CN",
                body_txt="follows procedure eee", source_kind="eeas_ft_notice")]     # a portal text names nothing
    items = eeas_ted.portal_history(own)
    assert [i.guid for i in items] == ["ccc-CN", "ddd-CN", "eee-CN", "fff-CN"] and events == ["closed"]
    held, fresh = items[0], items[2]
    assert held.extras["tender_reference"] == "EEAS/DEL/2022/OP/1"      # the reference the stored row has
    assert fresh.extras == {"tender_reference": "eee-CN", "status": "closed",
                            "deadline": datetime(2022, 4, 1, tzinfo=UTC)}
    assert fresh.public_url == rows[5]["source_url"] and fresh.source_kind == "eeas_ft_notice"
    assert "Guards <night>" in fresh.body_txt and "Guards &lt;night&gt;" in fresh.body_html


def test_the_eeas_job_adds_the_portal_history_before_it_asks_ted(monkeypatch):
    from services.scrapers import agency_procurement

    own = Item(body_code="eeas", item_type="tender", title="page", public_url="u")
    past = Item(body_code="eeas", item_type="tender", title="portal", public_url="v")
    asked = []
    monkeypatch.setattr(agency_procurement, "with_portal_notices", lambda *a, **k: [own])
    monkeypatch.setattr(eeas_ted, "portal_history", lambda items: [past])
    monkeypatch.setattr(eeas_ted, "ted_tenders", lambda items: (asked.append(list(items)) or [], {}))
    take_partial_reads()
    assert economy_eeas.ingest_eeas_tenders() == [own, past] and asked == [[own, past]]

    def broken(items):
        raise RuntimeError("no table")

    monkeypatch.setattr(eeas_ted, "portal_history", broken)
    assert economy_eeas.ingest_eeas_tenders() == [own]
    assert "closed portal procedures could not be read" in take_partial_reads()[0]


def _sqlite_with_postgres_functions():
    import re
    import sqlite3

    db = sqlite3.connect(":memory:")
    db.create_function("concat_ws", -1, lambda sep, *a: sep.join(str(x) for x in a if x is not None))
    db.create_function("substring", 2, lambda s, p: (m.group(1) if (m := re.search(p, s or "")) else None))
    db.execute("CREATE TABLE economy_items (id INTEGER, body_code TEXT, item_type TEXT, source_kind TEXT, "
               "public_url TEXT, body_html TEXT, body_txt TEXT, creation_date TEXT, removed_at TEXT)")
    db.execute("CREATE TABLE ft_calls_for_tenders (tender_reference TEXT, is_test INTEGER)")
    return db


A, B, C, D = (f"{c * 8}-{c * 4}-{c * 4}-{c * 4}-{c * 12}" for c in "abcd")


def _page(db, i, linked, created="2026-01-01", body_code="eeas", kind="html", removed=None, url=None, item="tender"):
    link = f'<a href="https://p/screen/opportunities/tender-details/{linked}">F&amp;T</a>' if linked else "none"
    db.execute("INSERT INTO economy_items VALUES (?,?,?,?,?,?,NULL,?,?)",
               (i, body_code, item, kind, url or f"https://eeas/{i}", link, created, removed))


def test_two_pages_of_one_procedure_are_listed_once_and_the_oldest_stays():
    from api.v2 import economy_endpoints

    db = _sqlite_with_postgres_functions()
    _page(db, 9, f"{A}-CN", created="2026-01-01")            # oldest by date, not by id
    _page(db, 2, f"{A}-CN", created="2026-02-01")
    _page(db, 3, f"{B}-CN", removed="2026-03-01")            # the elder is gone: the other is listed
    _page(db, 4, B, created="2026-02-01")
    _page(db, 5, None)
    _page(db, 6, None)                                        # no link: never folded together
    _page(db, 7, f"{C}-CN", kind="eeas_ted", created="2025-01-01")    # a TED copy is no elder
    _page(db, 8, f"{C}-CN")
    _page(db, 10, f"{D}-CN", body_code="easa", created="2025-01-01")  # another body's row is no elder
    _page(db, 11, f"{D}-CN")
    condition = economy_endpoints._ONE_EEAS_ITEM_A_PROCEDURE.replace("__LIVE__", " AND o.removed_at IS NULL")
    listed = [r[0] for r in db.execute(f"SELECT id FROM economy_items WHERE body_code='eeas' AND {condition}")]
    assert sorted(listed) == [3, 4, 5, 6, 7, 8, 9, 11]


def test_an_eeas_page_that_links_the_portal_tender_is_folded_into_it():
    db = _sqlite_with_postgres_functions()
    db.executemany("INSERT INTO ft_calls_for_tenders VALUES (?,?)", [(f"{A}-CN", 0), (f"{B}-CN", 1)])
    _page(db, 1, f"{A}-CN")
    _page(db, 2, f"{B}-CN")                        # the portal row is a test row: the page stays
    _page(db, 3, f"{C}-CN")                        # a tender the table lacks: stays
    _page(db, 4, None)
    _page(db, 5, f"{A}-CN", body_code="easa")      # the rule is the EEAS's
    _page(db, 6, f"{A}-CN", item="grant")
    start = "NOT (economy_items.body_code = 'eeas'"
    clause = str(opportunities._AGENCY_NOT_FT_COPY)
    one = clause[clause.index(start):clause.index("AND NOT (coalesce")]
    assert [r[0] for r in db.execute(f"SELECT id FROM economy_items WHERE {one} ORDER BY id")] == [2, 3, 4, 5, 6]


def test_the_folded_page_is_in_the_portal_items_same_as(monkeypatch):
    from api.v2.funding import opportunities as o

    asked = []

    class _DB:
        def execute(self, statement, params=None):
            sql = str(statement)
            asked.append(sql)
            hit = [("ft-1", 77, "eeas", "tender")] if "tender-details/([0-9A-Za-z-]+)" in sql else []
            return SimpleNamespace(fetchall=lambda: hit)

    monkeypatch.setattr(o, "live_where", lambda db, alias: [f"{alias}.removed_at IS NULL"])
    out = o._same_as(_DB(), [SimpleNamespace(src="ft_tender", rid="ft-1")], "https://b",
                     {("eeas", "tender"): "/eeas/tenders/{item_id}"})
    assert out == {("ft_tender", "ft-1"): ["https://b/eeas/tenders/77"]}
    joined = next(s for s in asked if "tender-details/([0-9A-Za-z-]+)" in s)
    assert "removed_at IS NULL" in joined and "IS DISTINCT FROM x.tender_reference" in joined


@pytest.mark.parametrize("body, applies", [("eeas", True), ("easa", False)])
def test_the_eeas_tender_list_and_count_keep_one_item_a_procedure(monkeypatch, body, applies):
    from api.v2 import _removed_column, economy_endpoints

    monkeypatch.setattr(_removed_column, "has_removed_at", lambda db: True)
    monkeypatch.setattr(_removed_column, "has_superseded_by", lambda db: False)
    seen = []

    class _DB:
        def execute(self, statement, params=None):
            seen.append(str(statement))
            return SimpleNamespace(scalar=lambda: 0, fetchall=lambda: [])

    economy_endpoints._list_items(_DB(), body, "tender", None, None, None, "recent", 1, 10)
    assert ["ORDER BY o.creation_date, o.id" in s and "<> 'eeas_ted' AND o.removed_at IS NULL) d" in s
            for s in seen] == [applies, applies]


def test_a_joint_or_unconfirmed_procedure_is_not_listed_from_the_portal(monkeypatch):
    events = []
    _portal_db(monkeypatch, [_portal(r) for r in ("own-CN", "joint-CN", "later-CN", "noid", "mute-CN")], [], events)
    said = {"own": [_notice("1-2026"), _notice("2-2026", names=("Embassy",), ids=())],
            "joint": [_notice("3-2026", names=(NAME, "DG ECHO"))],
            "later": [_notice("4-2026"), _notice("5-2026", kind="can-standard", names=(NAME, "DG ECHO"))],
            "mute": [_notice("6-2026", ids=())]}

    def ask(ids):
        assert events == ["closed"] and ids == ["own", "joint", "later", "noid", "mute"]
        return said

    monkeypatch.setattr(eeas_ted, "fetch_procedures", ask)
    assert [i.guid for i in eeas_ted.portal_history([])] == ["own-CN"]


def _answer(notices, total=None, status=200):
    return SimpleNamespace(status_code=status, raise_for_status=lambda: None,
                           json=lambda: {"notices": notices,
                                         "totalNoticeCount": len(notices) if total is None else total})


def test_procedures_are_asked_of_ted_in_batches_and_pages_paced():
    asked, slept = [], []
    a, b, c = (_notice(f"{i}-2026", procedure=p) for i, p in ((1, "p0"), (2, "p0"), (3, "p40")))
    answers = [_answer([a], total=2), _answer([b], total=2), _answer([c])]

    def post(url, headers, timeout, json):
        asked.append((len(json["query"].split("(")[1].split()), json["page"]))
        return answers[len(asked) - 1]

    found = eeas_ted.fetch_procedures([f"p{i}" for i in range(41)], post=post, sleep=slept.append)
    assert found == {"p0": [a, b], "p40": [c]} and asked == [(40, 1), (40, 2), (1, 1)] and slept == [1.1, 1.1]
    with pytest.raises(SourceBlocked):
        eeas_ted.fetch_procedures(["p"], post=lambda *a, **k: _answer([], status=429))
    with pytest.raises(RuntimeError):
        eeas_ted.fetch_procedures(["p"], post=lambda *a, **k: _answer([], total=3))


def test_a_ted_refusal_on_the_history_stops_ted_for_the_run(monkeypatch):
    from services.scrapers import agency_procurement

    own = Item(body_code="eeas", item_type="tender", title="page", public_url="u")
    monkeypatch.setattr(agency_procurement, "with_portal_notices", lambda *a, **k: [own])

    def refused(items):
        raise SourceBlocked("429")

    monkeypatch.setattr(eeas_ted, "portal_history", refused)
    monkeypatch.setattr(eeas_ted, "ted_tenders", lambda items: pytest.fail("TED asked again after its refusal"))
    take_partial_reads()
    assert economy_eeas.ingest_eeas_tenders() == [own]
    assert "TED refused" in take_partial_reads()[0]
