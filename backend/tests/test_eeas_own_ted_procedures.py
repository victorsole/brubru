"""/eeas/tenders carries the EEAS's own TED procedures (29 Dec 2026): sole buyer, identified by the notice
as well as named; competition only; one item a procedure; nothing the list already has."""
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from api.v2.funding import opportunities
from services.scrapers import economy_eeas, eeas_ted
from services.scrapers.economy_common import Item, SourceBlocked, take_partial_reads, take_refusals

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
    assert [c["notice"]["publication-number"] for c in chosen] == ["2-2026", "7-2026"]
    assert left == {"not_competition": ["3-2026"], "name_only": ["4-2026"], "held": ["5-2026", "6-2026"],
                    "same_title": [], "earlier_notice": ["1-2026"], "not_answered": ["8-2026"]}


def test_an_item_carries_the_deadline_ted_states_and_its_status(monkeypatch):
    rows = [_row("1-2026"), _row("2-2026", submission_deadline=datetime(2099, 1, 1, tzinfo=UTC))]
    monkeypatch.setattr(eeas_ted, "read_tables", lambda: (rows, "", []))
    monkeypatch.setattr(eeas_ted, "fetch_notices", lambda numbers: {
        "1-2026": _notice("1-2026", **{"deadline-receipt-request": ["2026-09-07T11:00:59-03:00"]}),
        "2-2026": _notice("2-2026")})
    monkeypatch.setattr(eeas_ted, "fetch_procedures", lambda ids: {})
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
    assert sorted(found) == ["1", "2"] and asked[1] == "publication-number IN (200-2026)" and slept == [1.1, 1.1]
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
            return [("u", None, "text", "t", None)]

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


def test_a_name_only_notice_is_listed_up_to_2023_and_says_so(monkeypatch, capsys):
    old = {"publication_date": datetime(2023, 12, 31)}
    rows = [_row("1-2023", **old), _row("2-2026"), _row("3-2024", publication_date=datetime(2024, 1, 1)),
            _row("4-2022", title="Guards, Lima!", publication_date=datetime(2022, 5, 1)),
            _row("5-2019", title="Guards, Lima!", publication_date=datetime(2019, 5, 1))]
    monkeypatch.setattr(eeas_ted, "read_tables", lambda: (
        rows, "", [SimpleNamespace(title="guards Lima", document_date=datetime(2022, 4, 25, tzinfo=UTC))]))
    monkeypatch.setattr(eeas_ted, "fetch_notices",
                        lambda numbers: {n: _notice(n, ids=()) for n in numbers})
    monkeypatch.setattr(eeas_ted, "fetch_procedures", lambda ids: {})
    items, left = eeas_ted.ted_tenders([])
    assert [i.guid for i in items] == ["1-2023", "5-2019"]          # 5 is three years from the listed one, 4 six days
    assert left["name_only"] == ["2-2026", "3-2024"] and left["same_title"] == ["4-2022"]
    assert "same title as a listed item, not added: 4-2022" in capsys.readouterr().out
    assert all(eeas_ted._BY_NAME in i.body_txt and "carries no buyer identifier" in i.body_html for i in items)


def test_portal_procedures_say_what_they_rest_on(monkeypatch):
    rows = [_portal("none-CN"), _portal("named-CN"), _portal("else-CN"), _portal("own-CN")]
    _portal_db(monkeypatch, rows, [])
    monkeypatch.setattr(eeas_ted, "fetch_procedures", lambda ids: {
        "named": [_notice("2-2026", ids=())], "else": [_notice("3-2026", names=("Embassy",))],
        "own": [_notice("4-2026")]})
    bodies = {i.guid: i.body_txt for i in eeas_ted.portal_history([])}
    assert list(bodies) == ["none-CN", "named-CN", "own-CN"]
    assert eeas_ted._BY_PORTAL in bodies["none-CN"] and eeas_ted._BY_PORTAL_NAME in bodies["named-CN"]
    assert "Matched by" not in bodies["own-CN"]


def test_an_empty_answer_for_many_procedures_lists_nothing(monkeypatch):
    _portal_db(monkeypatch, [_portal(f"p{i}-CN") for i in range(10)], [])
    monkeypatch.setattr(eeas_ted, "fetch_procedures", lambda ids: {})
    with pytest.raises(RuntimeError, match="no notice for any of 10"):
        eeas_ted.portal_history([])


def test_the_loader_writes_only_new_rows_and_never_takes_a_stored_reference():
    from scripts import load_eeas_own_procedures as loader

    def item(url, ref):
        return Item(body_code="eeas", item_type="tender", title="t", public_url=url,
                    extras={"tender_reference": ref})

    new = loader.new_items([item("held", "r1"), item("a", "r2"), item("b", "r3"), item("b", "r3")],
                           [("held", "r1", "{}"), ("other", "r2", "{}")])
    assert [(i.public_url, i.extras["tender_reference"]) for i in new] == [("a", None), ("b", "r3")]


@pytest.mark.parametrize("faults, writes", [(["EEAS: TED refused"], 0), ([], 1)])
def test_the_loader_backs_up_then_writes_and_writes_nothing_on_a_wall(monkeypatch, tmp_path, faults, writes):
    from scripts import load_eeas_own_procedures as loader

    written = []
    one = Item(body_code="eeas", item_type="tender", title="t", public_url="new", source_kind="eeas_ted")
    monkeypatch.setattr(eeas_ted, "portal_history", lambda own: [])
    monkeypatch.setattr(eeas_ted, "ted_tenders", lambda own: ([one], {}))
    monkeypatch.setattr(loader, "take_refusals", lambda: faults)
    monkeypatch.setattr(loader, "take_partial_reads", lambda: [])
    monkeypatch.setattr(loader, "stored_rows", lambda: [("held", None, '{"id": 1}')])
    monkeypatch.setattr(loader, "write", lambda items: written.append(items) or len(items))
    assert loader.main([]) == (1 if faults else 0) and written == []
    assert loader.main(["--apply", "--backup", str(tmp_path)]) == (1 if faults else 0)
    assert len(written) == writes and len(list(tmp_path.iterdir())) == writes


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
               "public_url TEXT, body_html TEXT, body_txt TEXT, creation_date TEXT, removed_at TEXT, deadline TEXT)")
    db.execute("CREATE TABLE ft_calls_for_tenders (tender_reference TEXT, is_test INTEGER)")
    return db


A, B, C, D = (f"{c * 8}-{c * 4}-{c * 4}-{c * 4}-{c * 12}" for c in "abcd")


def _page(db, i, linked, created="2026-01-01", body_code="eeas", kind="html", removed=None, url=None, item="tender",
          deadline=None, words=""):
    link = f'<a href="https://p/screen/opportunities/tender-details/{linked}">F&amp;T</a>' if linked else "none"
    db.execute("INSERT INTO economy_items VALUES (?,?,?,?,?,?,?,?,?,?)",
               (i, body_code, item, kind, url or f"https://eeas/{i}", link, words, created, removed, deadline))


def test_two_pages_of_one_procedure_are_listed_once():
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
    e, f, g = (f"{c * 8}-{c * 4}-{c * 4}-{c * 4}-{c * 12}" for c in "ef0")
    _page(db, 12, e, words="x" * 900)                                     # longer, but no deadline
    _page(db, 13, e, created="2026-05-01", deadline="2026-11-03")          # the deadline wins
    _page(db, 14, f, words="stub")
    _page(db, 15, f, created="2026-05-01", words="the full invitation")    # then the longest text
    _page(db, 16, g, deadline="2026-01-01", words="stub")
    _page(db, 17, g, created="2026-05-01", deadline="2026-01-01", words="the full invitation")
    condition = economy_endpoints._ONE_EEAS_ITEM_A_PROCEDURE.replace("__LIVE__", " AND o.removed_at IS NULL")
    listed = [r[0] for r in db.execute(f"SELECT id FROM economy_items WHERE body_code='eeas' AND {condition}")]
    assert sorted(listed) == [3, 4, 5, 6, 7, 8, 9, 11, 13, 15, 17]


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
    assert ["ORDER BY o.deadline IS NULL" in s and "<> 'eeas_ted' AND o.removed_at IS NULL) d" in s
            for s in seen] == [applies, applies]


ECHO = "Comisión Europea, DG ECHO"


def test_a_joint_procedure_is_listed_and_says_with_whom(monkeypatch):
    events = []
    _portal_db(monkeypatch, [_portal(r) for r in ("own-CN", "joint-CN", "later-CN", "noid", "mute-CN")], [], events)
    said = {"own": [_notice("1-2026"), _notice("2-2026", names=("Embassy",), ids=())],
            "joint": [_notice("3-2026", names=(NAME, "DG <ECHO>"))],
            "later": [_notice("4-2026"), _notice("5-2026", kind="can-standard", names=(NAME, ECHO))],
            "mute": [_notice("6-2026", ids=())]}

    def ask(ids):
        assert events == ["closed"] and ids == ["own", "joint", "later", "noid", "mute"]
        return said

    monkeypatch.setattr(eeas_ted, "fetch_procedures", ask)
    own, joint, later, noid, mute = eeas_ted.portal_history([])
    assert [own.guid, joint.guid, later.guid, noid.guid, mute.guid] == ["own-CN", "joint-CN", "later-CN",
                                                                       "noid", "mute-CN"]
    assert "Joint procurement" not in own.body_txt + own.body_html + own.summary
    assert "\nJoint procurement: the EEAS buys with DG <ECHO>\n" in joint.body_txt
    assert "Joint procurement: the EEAS buys with DG &lt;ECHO&gt;" in joint.body_html
    assert later.summary.endswith("joint procurement") and f"buys with {ECHO}" in later.body_txt


def test_the_partners_are_those_of_the_fullest_notice_once_each():
    notices = [_notice("1-2026", names=(NAME, "A"), **{"publication-date": "2026-03-01"}),
               _notice("2-2026", names=(NAME, "B", "C\nD", "B"), **{"publication-date": "2026-01-01"}),
               _notice("3-2026", names=(NAME, "E", "F", "G"), **{"publication-date": "2025-01-01"})]
    assert eeas_ted.partners(notices) == ["E", "F", "G"]
    assert eeas_ted.partners(notices[:2]) == ["B", "C D"]
    assert eeas_ted.partners([notices[0], _notice("4-2026", names=(NAME, "Z"), **{"publication-date": "2026-04-01"})]) == ["Z"]
    assert eeas_ted.partners([_notice("1-2026")]) == [] == eeas_ted.partners([])


def _open(procedure, kind="eeas_ft_notice"):
    return Item(body_code="eeas", item_type="tender", title="t", body_txt="t", body_html="<p>t</p>",
                public_url=f"https://portal/tender-details/{procedure}-CN", source_kind=kind)


def test_open_portal_notices_say_with_whom_the_eeas_buys():
    items = [_open("aaa"), _open("bbb"), _open("ccc", kind="html")]
    asked = []

    def ask(ids):
        asked.extend(ids)
        return {"aaa": [_notice("1-2026", names=(NAME, ECHO))], "bbb": [_notice("2-2026")]}

    assert eeas_ted.label_open_notices(items, ask=ask) == 1 and asked == ["aaa", "bbb"]
    assert items[0].body_txt == f"t\nJoint procurement: the EEAS buys with {ECHO}"
    assert items[0].body_html == f"<p>t</p><p>Joint procurement: the EEAS buys with {ECHO}</p>"
    assert items[1].body_txt == items[2].body_txt == "t"
    assert eeas_ted.label_open_notices([items[2]], ask=lambda ids: pytest.fail("nothing to ask")) == 0
    marked = [_open("ddd")]
    eeas_ted.label_open_notices(marked, ask=lambda ids: {"ddd": [_notice("3-2026", names=(NAME, "A <b>"))]})
    assert "buys with A &lt;b&gt;</p>" in marked[0].body_html


@pytest.mark.parametrize("error, goes_on", [(SourceBlocked("429"), False), (RuntimeError("500"), True)])
def test_open_notices_stay_listed_when_ted_cannot_be_asked(monkeypatch, error, goes_on):
    from services.scrapers import agency_procurement

    own, history = _open("aaa"), _open("old")
    asked = []
    monkeypatch.setattr(agency_procurement, "with_portal_notices", lambda *a, **k: [own])

    def refuse(items):
        raise error

    monkeypatch.setattr(eeas_ted, "label_open_notices", refuse)
    monkeypatch.setattr(eeas_ted, "portal_history", lambda items: asked.append("history") or [history])
    monkeypatch.setattr(eeas_ted, "ted_tenders", lambda items: (asked.append("ted") or [], {}))
    take_partial_reads(), take_refusals()
    got = economy_eeas.ingest_eeas_tenders()
    assert got == ([own, history] if goes_on else [own]) and asked == (["history", "ted"] if goes_on else [])
    partial, blocked = take_partial_reads(), take_refusals()
    said, silent = (partial, blocked) if goes_on else (blocked, partial)     # a refusal is not a partial read
    assert "without their joint buyers" in said[0] and silent == [] and own.body_txt == "t"


def test_the_item_serves_every_buyer_from_the_text_line():
    from api.v2 import economy_endpoints as ee

    row = SimpleNamespace(id=1, body_code="eeas", item_type="tender", title="t", summary=None, source_kind="x",
                          public_url="u", document_date=None, creation_date=None, updated_at=None,
                          tender_reference=None, status=None, deadline=None, buys_with=f"{ECHO}; FPI")
    item = ee._row_to_item(row, with_body=False, procurement=True)
    assert item.contracting_authority == f"European External Action Service (EEAS); {ECHO}; FPI"
    assert ee.FundingProcurementItem(**item.model_dump()).contracting_authority == item.contracting_authority
    row.buys_with = None
    assert ee._row_to_item(row, with_body=False, procurement=True).contracting_authority is None
    pattern = ee._PROCUREMENT_COLS.split("substring(body_txt, '")[1].split("')")[0]
    text = eeas_ted._portal_item(_portal("x-CN"), "x-CN", None, None, datetime.now(UTC), [ECHO, "FPI"]).body_txt
    assert re.search(pattern, text).group(1) == f"{ECHO}; FPI"
    assert "body_code = 'eeas'" in ee._PROCUREMENT_COLS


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
    assert found == {"p0": [a, b], "p40": [c]} and asked == [(40, 1), (40, 2), (1, 1)] and slept == [1.1, 1.1, 1.1]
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
    take_partial_reads(), take_refusals()
    assert economy_eeas.ingest_eeas_tenders() == [own]
    assert "TED refused" in take_refusals()[0] and take_partial_reads() == []


def test_a_joint_ted_notice_is_listed_and_says_with_whom(monkeypatch):
    rows = [_row("1-2026"), _row("2-2026"), _row("3-2026")]
    monkeypatch.setattr(eeas_ted, "read_tables", lambda: (rows, "", []))
    monkeypatch.setattr(eeas_ted, "fetch_notices", lambda numbers: {
        "1-2026": _notice("1-2026", names=(NAME, ECHO)), "2-2026": _notice("2-2026"), "3-2026": _notice("3-2026")})
    asked = []
    later = {"proc-2-2026": [_notice("9-2026", kind="can-standard", names=(NAME, "FPI"))]}   # its award is joint
    monkeypatch.setattr(eeas_ted, "fetch_procedures", lambda ids: asked.extend(ids) or later)
    first, second, third = eeas_ted.ted_tenders([])[0]
    assert asked == ["proc-1-2026", "proc-2-2026", "proc-3-2026"]
    assert f"\nJoint procurement: the EEAS buys with {ECHO}\n" in first.body_txt and ECHO in first.body_html
    assert "\nJoint procurement: the EEAS buys with FPI\n" in second.body_txt
    assert "Joint procurement" not in third.body_txt

    def refused(ids):
        raise SourceBlocked("429")

    take_partial_reads(), take_refusals()
    monkeypatch.setattr(eeas_ted, "fetch_procedures", refused)
    first, second, third = eeas_ted.ted_tenders([])[0]
    assert ECHO in first.body_txt and "Joint procurement" not in second.body_txt
    assert "without their procedures' joint buyers" in take_refusals()[0] and take_partial_reads() == []


def test_a_refusal_of_the_ted_notices_themselves_is_blocked_not_partial(monkeypatch):
    from services.scrapers import agency_procurement

    own = Item(body_code="eeas", item_type="tender", title="page", public_url="u")
    monkeypatch.setattr(agency_procurement, "with_portal_notices", lambda *a, **k: [own])
    monkeypatch.setattr(eeas_ted, "portal_history", lambda items: [])

    def refused(items):
        raise SourceBlocked("eeas/tender (TED search): HTTP 429")

    monkeypatch.setattr(eeas_ted, "ted_tenders", refused)
    monkeypatch.setattr(eeas_ted, "label_open_notices", lambda items: 0)
    take_partial_reads(), take_refusals()
    assert economy_eeas.ingest_eeas_tenders() == [own]
    assert "HTTP 429" in take_refusals()[0] and take_partial_reads() == []


def test_every_procurement_item_says_who_buys_and_a_grant_call_does_not():
    import sqlite3

    from api.v2 import economy_endpoints as ee

    db = sqlite3.connect(":memory:")
    db.create_function("substring", 2, lambda s, p: (m.group(1) if (m := re.search(p, s or "")) else None))
    db.execute("CREATE TABLE economy_bodies (code TEXT, name TEXT)")
    db.executemany("INSERT INTO economy_bodies VALUES (?,?)",
                   [("eeas", "European External Action Service"), ("frontex", "Frontex")])
    db.execute("CREATE TABLE economy_items (body_code TEXT, item_type TEXT, body_txt TEXT, tender_reference TEXT, "
               "status TEXT, deadline TEXT)")
    joint = eeas_ted._joint_line([ECHO, "FPI"])
    db.executemany("INSERT INTO economy_items (body_code, item_type, body_txt) VALUES (?,?,?)", [
        ("frontex", "tender", None), ("frontex", "eoi_call", None), ("eeas", "framework", None),
        ("eeas", "tender", f"x\n{joint}\ny"), ("frontex", "tender", joint), ("frontex", "grant", None),
        ("frontex", "call", None)])
    db.row_factory = sqlite3.Row
    got = []
    for r in db.execute(f"SELECT body_code{ee._PROCUREMENT_COLS} FROM economy_items"):
        row = SimpleNamespace(id=1, body_code=r["body_code"], item_type="tender", title="t", summary=None,
                              source_kind="x", public_url="u", document_date=None, creation_date=None,
                              updated_at=None, tender_reference=None, status=None, deadline=None,
                              buys_with=r["buys_with"], buyer=r["buyer"])
        got.append(ee._row_to_item(row, with_body=False, procurement=True).contracting_authority)
    eeas = "European External Action Service (EEAS)"
    assert got == ["Frontex", "Frontex", eeas, f"{eeas}; {ECHO}; FPI",
                   "Frontex", None, None]


def test_a_refusal_does_not_rewrite_a_stored_joint_line(monkeypatch):
    """The notice comes back without the line; the sync's own body rule keeps the stored, longer text."""
    import sqlite3

    from scripts import sync_economy
    from services.scrapers import agency_procurement

    stored, fresh = _open("aaa"), _open("aaa")
    eeas_ted.label_open_notices([stored], ask=lambda ids: {"aaa": [_notice("1-2026", names=(NAME, ECHO))]})
    monkeypatch.setattr(agency_procurement, "with_portal_notices", lambda *a, **k: [fresh])

    def refused(items):
        raise SourceBlocked("429")

    monkeypatch.setattr(eeas_ted, "label_open_notices", refused)
    take_partial_reads()
    [again] = economy_eeas.ingest_eeas_tenders()
    assert again.summary == stored.summary and again.title == stored.title

    db = sqlite3.connect(":memory:")
    db.create_function("btrim", 1, lambda s: None if s is None else s.strip())
    db.create_function("octet_length", 1, lambda s: None if s is None else len(s.encode()))
    db.execute("CREATE TABLE economy_items (body_txt TEXT, body_html TEXT, title TEXT)")
    db.execute("CREATE TABLE EXCLUDED (body_txt TEXT, body_html TEXT, title TEXT, item_type TEXT)")
    db.execute("INSERT INTO economy_items VALUES (?,?,?)", (stored.body_txt, stored.body_html, stored.title))
    db.execute("INSERT INTO EXCLUDED VALUES (?,?,?, 'tender')", (again.body_txt, again.body_html, again.title))
    for column in ("body_txt", "body_html"):
        assert not db.execute(f"SELECT {sync_economy._wins(column)} FROM economy_items, EXCLUDED").fetchone()[0]


def test_the_loaders_write_goes_through_the_syncs_upsert_without_marking_the_feed_read(monkeypatch):
    import sys

    from scripts import load_eeas_own_procedures as loader
    monkeypatch.syspath_prepend(str(__import__("pathlib").Path(loader.__file__).parent))
    import sync_economy

    sent = []

    class _Db:
        def __init__(self, autocommit):
            self.cur = SimpleNamespace(execute=lambda *a: None, fetchall=lambda: [])

        def commit(self):
            sent.append("commit")

        def rollback(self):
            pass

    monkeypatch.setitem(sync_economy.INGESTORS, ("eeas", "tender"), sync_economy.INGESTORS[("eeas", "tender")])
    monkeypatch.setattr(sync_economy, "_record_feed_reads", lambda db, rows: sent.append("feed read"))
    monkeypatch.setattr(sync_economy, "ChunkedDb", _Db)
    monkeypatch.setattr(sync_economy, "execute_values",
                        lambda cur, sql, rows, **kw: sent.append([r[4] for r in rows]) or [(True,)] * len(rows))
    item = Item(body_code="eeas", item_type="tender", title="Guards in Lima", public_url="https://x/1",
                document_date=datetime(2022, 3, 1, tzinfo=UTC), source_kind="eeas_ted", guid="1-2022")
    assert loader.write([item]) == 1 and sent == [["https://x/1"], "commit"]


def test_the_loader_refuses_to_write_without_a_backup_folder(monkeypatch):
    from scripts import load_eeas_own_procedures as loader

    monkeypatch.setattr(eeas_ted, "portal_history", lambda own: pytest.fail("read before refusing"))
    with pytest.raises(SystemExit) as refused:
        loader.main(["--apply"])
    assert refused.value.code == 2


def _old(number, title, published="2022-03-07", **extra):
    return _notice(number, ids=(), **{"publication-date": f"{published}+02:00", "notice-title": {"eng": title},
                                      "procedure-identifier": None, **extra})


def test_name_only_notices_are_taken_by_number_once_per_title_and_only_with_what_ted_gives():
    answer = {n["publication-number"]: n for n in [
        _old("1-2022", "Kenya-Nairobi: Guards", **{"deadline-receipt-request": ["2022-04-01T12:00:00+02:00"]}),
        _old("2-2022", "Kenya-Nairobi: Guards", published="2022-03-01"),      # six days earlier, same title
        _old("3-2019", "Kenya-Nairobi: Guards", published="2019-02-01"),      # three years before: its own
        _old("4-2022", "Peru-Lima: Cleaning"),                                # a portal row has the title
        _old("5-2022", "Chile-Santiago: Cars"),                               # a row already names it
        _old("6-2026", "Own", published="2026-03-01"),
        {**_old("7-2022", "x"), "notice-title": None}]}
    stored = [("Cleaning", "2022-03-07", "u"), ("other", None, "see TED 5-2022")]
    numbers = [*answer, "8-2022"]
    asked = []
    items, left = eeas_ted.named_items(numbers, stored, fetch=lambda ns, fields: asked.append(fields) or answer)
    assert "notice-title" in asked[0] and [i.guid for i in items] == ["1-2022", "3-2019"]
    assert left["same_title"] == [("4-2022", "Peru-Lima: Cleaning", "Cleaning"),
                                  ("2-2022", "Kenya-Nairobi: Guards", "Kenya-Nairobi: Guards")]
    assert left["held"] == ["5-2022"] and left["not_name_only"] == ["6-2026"]
    assert left["not_answered"] == ["8-2022"] and left["no_title"] == ["7-2022"]
    first, old = items
    assert first.public_url == "https://ted.europa.eu/en/notice/-/detail/1-2022" and first.source_kind == "eeas_ted"
    assert first.extras == {"tender_reference": None, "status": "closed",
                            "deadline": datetime.fromisoformat("2022-04-01T12:00:00+02:00")}
    assert old.extras["deadline"] is None and old.extras["status"] is None and "Deadline" not in old.body_txt
    assert eeas_ted._BY_NAME in first.body_txt and "Buyer: European External Action Service (EEAS)" in first.body_txt
    assert first.title == "Kenya-Nairobi: Guards" and first.document_date == datetime(2022, 3, 7, tzinfo=UTC)


@pytest.mark.parametrize("answered", [True, False])
def test_the_loader_adds_the_listed_notices_and_stops_when_ted_answers_short(monkeypatch, capsys, answered):
    from scripts import load_eeas_own_procedures as loader

    written = []
    monkeypatch.setattr(eeas_ted, "portal_history", lambda own: [])
    monkeypatch.setattr(eeas_ted, "ted_tenders", lambda own: ([], {}))
    monkeypatch.setattr(loader, "stored_rows", lambda: [("u", None, '{"title": "t", "public_url": "u"}')])
    monkeypatch.setattr(loader, "write", lambda items: written.extend(items) or len(items))
    monkeypatch.setattr(loader, "take_refusals", lambda: [])
    monkeypatch.setattr(loader, "take_partial_reads", lambda: [])
    numbers = __import__("json").loads(loader._NAMED.read_text())
    assert len(numbers) == len(set(numbers)) == 148
    monkeypatch.setattr(eeas_ted, "fetch_notices", lambda ns, fields: {
        n: _old(n, f"Title {i}") for i, n in enumerate(ns) if answered or i})
    out = loader.main(["--apply", "--backup", "/nonexistent"] if not answered else ["--show", "1"])
    text = capsys.readouterr().out
    assert written == [] and out == (0 if answered else 1)
    assert ('148 listed, 148 to add' in text and '"guid"' in text) if answered else "nothing written" in text


def test_a_same_title_notice_300_days_apart_is_another_procedure():
    answer = {"1-2022": _old("1-2022", "Qatar-Doha: Security", published="2022-06-21")}
    stored = [("Security", "2023-04-17", "u")]                              # 300 days later
    fetch = lambda ns, fields: answer
    items, left = eeas_ted.named_items(["1-2022"], stored, fetch=fetch)
    assert [i.guid for i in items] == ["1-2022"] and left["same_title"] == []
    near = [("Security", "2022-07-05", "u")]                                # 14 days: the same
    assert eeas_ted.named_items(["1-2022"], near, fetch=fetch)[0] == []


def test_a_past_deadline_gives_closed_and_one_to_come_open():
    answer = {n: _old(n, n, **{"deadline-receipt-request": [d]}) for n, d in
              (("1-2022", "2022-04-01T12:00:00+02:00"), ("2-2022", "2099-01-01T00:00:00+01:00"))}
    items, _ = eeas_ted.named_items(list(answer), [], fetch=lambda ns, fields: answer)
    assert {i.guid: i.extras["status"] for i in items} == {"1-2022": "closed", "2-2022": "open"}
