"""European Council and Eurogroup meetings come from the Council's own meeting feeds (16 Dec 2026).

/euco-meetings and /eurogroup-meetings served 4 and 5 meetings a browser scrape wrote once, on 5 June
2026. scripts/sync_council_meeting_feeds.py now reads the Council's feeds (euco, euros, eurog) daily
into council_feed_meetings, keyed on the Council's page id, and the routes read that table, with the
European Council's register papers matched to each summit.

The job's pieces are tested on synthetic feeds; the routes are the real v1 and v2 handlers over a fake
session that answers the module's statements the way Postgres would. No database, no network.
"""
from __future__ import annotations

import pathlib
import re
import sys
import uuid
from datetime import date, datetime, timezone

import pytest
from fastapi import FastAPI, HTTPException
from starlette.requests import Request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from api.v1 import _council_feed_meetings as feed  # noqa: E402
from api.v1 import european_council as ec_v1  # noqa: E402
from api.v1 import eurogroup as eg_v1  # noqa: E402
from api.v2.european_council import european_council as ec_v2  # noqa: E402
from api.v2.eurogroup import eurogroup as eg_v2  # noqa: E402
from scripts import sync_council_meeting_feeds as job  # noqa: E402

BASE = "https://www.consilium.europa.eu/en/meetings"


def _item(guid, segment, path, title, desc="", stamp=None):
    stamp = stamp or path.split("-")[0].replace("/", "-")
    return (f"<item><guid isPermaLink=\"false\">{guid}</guid><link>{BASE}/{segment}/{path}/</link>"
            f"<title>{title}</title><description>{desc}</description>"
            f"<a10:updated>{stamp}T12:00:00+01:00</a10:updated></item>")


def _feed(*items) -> bytes:
    return ("<?xml version=\"1.0\" encoding=\"utf-8\"?><rss xmlns:a10=\"http://www.w3.org/2005/Atom\" version=\"2.0\">"
            "<channel><title>Meetings</title>" + "".join(items) + "</channel></rss>").encode()


# ------------------------------------------------------------------ the job: reading a feed

def test_a_feed_item_becomes_a_row_with_its_days_from_the_address():
    rows = job.parse_feed(_feed(
        _item(147844, "european-council", "2026/12/16", "European Council", "Leaders discuss  Ukraine."),
        _item(147825, "european-council", "2026/11/26-27", "Special European Council"),
    ), "european_council")
    assert [(r["guid"], r["start_date"], r["end_date"]) for r in rows] == [
        (147844, date(2026, 12, 16), None), (147825, date(2026, 11, 26), date(2026, 11, 27))]
    assert rows[0]["summary"] == "Leaders discuss Ukraine."
    assert rows[1]["summary"] is None
    assert rows[0]["public_url"] == f"{BASE}/european-council/2026/12/16/"
    assert rows[0]["feed_url"].endswith("meetings.ashx?cat=euco")


@pytest.mark.parametrize("year, month, day, last, end", [
    (2026, 9, 30, "01", date(2026, 10, 1)),    # runs into the next month
    (2026, 12, 31, "01", date(2027, 1, 1)),    # and into the next year
    (2026, 10, 15, "16", date(2026, 10, 16)),
    (2026, 10, 15, "15", None),                # the same day twice is one day
    (2026, 10, 15, None, None),
])
def test_a_span_that_crosses_a_month_ends_in_the_next_month(year, month, day, last, end):
    assert job.span(year, month, day, last) == (date(year, month, day), end)


@pytest.mark.parametrize("feed_bytes, why", [
    (_feed(_item(1, "eurogroup", "2026/12/10", "Eurogroup")), "another body's meeting"),
    (_feed(_item(1, "european-council", "2026/12/10", "A"), _item(1, "european-council", "2026/12/11", "B")),
     "the same guid twice"),
    (_feed(_item("x1", "european-council", "2026/12/10", "A")), "a guid that is not a number"),
    (_feed(_item(1, "european-council", "2026/12/10", "")), "no title"),
    (b"<html><body>Please wait</body></html>", "a browser check instead of the feed"),
])
def test_anything_the_job_cannot_read_stops_it(feed_bytes, why):
    with pytest.raises(ValueError):
        job.parse_feed(feed_bytes, "european_council")


def test_a_feed_whose_own_date_disagrees_keeps_the_address_date(capsys):
    rows = job.parse_feed(_feed(_item(5, "eurogroup", "2026/12/10", "Eurogroup", stamp="2026-12-11")), "eurogroup")
    assert rows[0]["start_date"] == date(2026, 12, 10)
    assert "the address kept" in capsys.readouterr().out


# ------------------------------------------------------------------ the job: what to write

def _row(guid, start, body="european_council", **kw):
    r = {"body": body, "guid": guid, "title": kw.get("title", "European Council"), "summary": kw.get("summary"),
         "start_date": start, "end_date": kw.get("end_date"), "public_url": kw.get("public_url", f"{BASE}/x/{guid}/"),
         "feed_url": "https://www.consilium.europa.eu/en/rss/meetings.ashx?cat=euco"}
    return r


def _held(*rows, removed=()):
    out = {}
    for r in rows:
        h = dict(r, id=f"id-{r['guid']}", removed_at=datetime(2026, 12, 1, tzinfo=timezone.utc) if r["guid"] in removed else None)
        out.setdefault(r["body"], {})[r["guid"]] = h
    return out


def test_a_meeting_moved_to_another_day_is_updated_not_added():
    stored = _row(147844, date(2026, 12, 17), end_date=date(2026, 12, 18))
    fresh = {"european_council": [_row(147844, date(2026, 12, 16)), _row(147825, date(2026, 11, 26))]}
    plan = job.plan_changes(fresh, _held(stored, _row(147825, date(2026, 11, 26))))
    assert plan["inserts"] == []
    assert plan["updates"] == [("id-147844", {"start_date": date(2026, 12, 16), "end_date": None})]
    assert plan["unchanged"] == 1 and plan["removed"] == []


def test_a_meeting_no_longer_listed_inside_the_feeds_span_is_removed_but_an_older_one_only_fell_off():
    fresh = {"european_council": [_row(3, date(2026, 6, 1)), _row(4, date(2026, 12, 1))]}
    held = _held(_row(1, date(2025, 1, 1)), _row(2, date(2026, 9, 1)), _row(3, date(2026, 6, 1)), _row(4, date(2026, 12, 1)))
    plan = job.plan_changes(fresh, held)
    assert plan["removed"] == ["id-2"]
    assert plan["fell_off"] == 1


def test_a_removed_meeting_listed_again_is_restored():
    r = _row(7, date(2026, 12, 1))
    plan = job.plan_changes({"european_council": [r]}, _held(r, removed={7}))
    assert plan["updates"] == [("id-7", {"removed_at": None})] and plan["restored"] == 1


def test_a_body_not_read_this_run_is_left_alone():
    plan = job.plan_changes({"eurogroup": [_row(9, date(2026, 12, 10), body="eurogroup")]},
                            _held(_row(1, date(2026, 12, 1)), _row(9, date(2026, 12, 10), body="eurogroup")))
    assert plan["removed"] == [] and plan["unchanged"] == 1


def test_old_rows_find_their_meeting_by_address_then_within_three_days():
    meetings = [{"id": "m16", "body": "european_council", "start_date": date(2026, 12, 16), "public_url": f"{BASE}/european-council/2026/12/16/"},
                {"id": "m13", "body": "european_council", "start_date": date(2026, 11, 13), "public_url": f"{BASE}/european-council/2026/11/13/"},
                {"id": "m10", "body": "eurogroup", "start_date": date(2026, 12, 10), "public_url": f"{BASE}/eurogroup/2026/12/10/"},
                {"id": "m15", "body": "european_council", "start_date": date(2026, 10, 15), "public_url": f"{BASE}/european-council/2026/10/15-16/"},
                {"id": "m14", "body": "european_council", "start_date": date(2026, 10, 14), "public_url": f"{BASE}/european-council/2026/10/14/"},
                {"id": "a", "body": "eurogroup", "start_date": date(2026, 6, 1), "public_url": "a"},
                {"id": "b", "body": "eurogroup", "start_date": date(2026, 6, 3), "public_url": "b"}]
    old = [{"id": "o1", "body": "european_council", "document_date": date(2026, 12, 17), "public_url": f"{BASE}/european-council/2026/12/17/"},
           {"id": "o2", "body": "european_council", "document_date": date(2026, 11, 13), "public_url": f"{BASE}/european-council/2026/11/13/"},
           {"id": "o3", "body": "european_council", "document_date": date(2026, 12, 10), "public_url": "elsewhere"},
           {"id": "o4", "body": "eurogroup", "document_date": date(2026, 6, 2), "public_url": "c"},
           {"id": "o5", "body": "european_council", "document_date": date(2026, 9, 1), "public_url": "none"},
           # Stored at /2026/10/15/, now /2026/10/15-16/; the Tripartite Social Summit of the 14th is a day further.
           {"id": "o6", "body": "european_council", "document_date": date(2026, 10, 15), "public_url": f"{BASE}/european-council/2026/10/15/"}]
    assert job.match_old_rows(old, meetings) == {"o1": "m16", "o2": "m13", "o6": "m15"}


class _FakeCursor:
    def __init__(self, conn):
        self.conn, self.description = conn, None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.conn.sql.append(sql)
        if sql.startswith("SELECT id::text, body, guid, removed_at"):
            cols = ["id", "body", "guid", "removed_at", *job.FIELDS]
            self.description = [(c,) for c in cols]
            self._rows = [tuple(r[c] for c in cols) for body in self.conn.held.values() for r in body.values()]

    def fetchall(self):
        return self._rows


class _FakeConn:
    def __init__(self, held):
        self.held, self.sql, self.autocommit = held, [], True

    def cursor(self):
        return _FakeCursor(self)

    def commit(self):
        raise AssertionError("a dry run or a refused run must not commit")

    def rollback(self):
        pass

    def close(self):
        pass


def _write_feeds(tmp_path, euco_items):
    (tmp_path / "euco.xml").write_bytes(_feed(*euco_items))
    (tmp_path / "euros.xml").write_bytes(_feed(*(_item(100 + i, "euro-summit", f"2025/0{1 + i % 9}/1{i % 9}", "Euro Summit") for i in range(12))))
    (tmp_path / "eurog.xml").write_bytes(_feed(*(_item(200 + i, "eurogroup", f"2026/0{1 + i % 9}/1{i % 9}", "Eurogroup") for i in range(12))))


def test_a_feed_cut_short_stops_the_job_before_the_database(tmp_path, monkeypatch, capsys):
    _write_feeds(tmp_path, [_item(1, "european-council", "2026/12/16", "European Council")])
    monkeypatch.setattr(job, "get_env", lambda name: pytest.fail("the database must not be opened"))
    assert job.main(["--files", str(tmp_path), "--apply"]) == 1
    assert "a feed cut short" in capsys.readouterr().out


def test_meetings_before_the_retention_floor_are_not_kept(tmp_path, monkeypatch, capsys):
    import psycopg2
    listed = [_item(10 + i, "european-council", f"2026/0{1 + i % 9}/2{i % 9}", "European Council") for i in range(11)]
    listed.append(_item(9, "european-council", "2015/06/25-26", "European Council"))
    _write_feeds(tmp_path, listed)
    conn = _FakeConn({})
    monkeypatch.setattr(job, "get_env", lambda name: "postgresql://fake")
    monkeypatch.setattr(psycopg2, "connect", lambda *a, **k: conn)
    assert job.main(["--files", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "euco: 12 meetings, 2015-06-25 to 2026-09-28; 1 before 2019-01-01 not kept" in out
    assert "plan: insert 35," in out     # 11 + 12 + 12: the 2015 summit is not among them


def test_more_removals_than_the_limit_stop_the_job_without_writing(tmp_path, monkeypatch, capsys):
    import psycopg2
    listed = [_item(10 + i, "european-council", f"2026/0{1 + i % 9}/2{i % 9}", "European Council") for i in range(12)]
    _write_feeds(tmp_path, listed)
    gone = [_row(900 + i, date(2026, 11, 1 + i)) for i in range(6)]   # six meetings inside the span, unlisted
    conn = _FakeConn(_held(*gone))
    monkeypatch.setattr(job, "get_env", lambda name: "postgresql://fake")
    monkeypatch.setattr(psycopg2, "connect", lambda *a, **k: conn)
    assert job.main(["--files", str(tmp_path), "--apply"]) == 1
    assert "6 meetings would be marked removed (limit 5)" in capsys.readouterr().out
    assert not any(s.lstrip().startswith(("INSERT", "UPDATE")) for s in conn.sql)


# ------------------------------------------------------------------ the routes

def _ts(day: str) -> datetime:
    return datetime.fromisoformat(day).replace(tzinfo=timezone.utc)


def _meeting(id_, body, title, start, end=None, summary=None, removed=None, old_ids=(), changed="2026-12-16"):
    return {"id": id_, "body": body, "title": title, "summary": summary, "start_date": start, "end_date": end,
            "public_url": f"{BASE}/{body}/{start:%Y/%m/%d}/",
            "feed_url": "https://www.consilium.europa.eu/en/rss/meetings.ashx?cat=x",
            "removed_at": _ts(removed) if removed else None, "old_ids": [uuid.UUID(o) for o in old_ids],
            "first_seen": _ts("2026-12-16"), "last_updated": _ts(changed), "guid": abs(hash(id_)) % 10**6}


OLD_ID = "8121bb0f-8a37-4f62-b9cd-c3f2e3991971"
MEETINGS = [
    _meeting("11111111-0000-0000-0000-000000000001", "european_council", "European Council", date(2026, 12, 16),
             summary="EU leaders review progress on the single market and discuss support for Ukraine.", old_ids=[OLD_ID]),
    _meeting("11111111-0000-0000-0000-000000000002", "european_council", "Special European Council", date(2026, 11, 26),
             end=date(2026, 11, 27), summary="Leaders discussed the EU's 2028-2034 budget."),
    _meeting("11111111-0000-0000-0000-000000000003", "european_council", "European Council", date(2026, 10, 15),
             end=date(2026, 10, 16), changed="2026-12-01"),
    _meeting("11111111-0000-0000-0000-000000000004", "european_council", "Tripartite Social Summit", date(2026, 10, 14)),
    _meeting("11111111-0000-0000-0000-000000000005", "european_council", "Informal meeting of heads of state or government",
             date(2026, 11, 13), removed="2026-12-16"),
    _meeting("22222222-0000-0000-0000-000000000001", "eurogroup", "Eurogroup", date(2026, 12, 10),
             summary="The Eurogroup discusses the draft budgetary plans."),
    _meeting("22222222-0000-0000-0000-000000000002", "eurogroup", "Eurogroup", date(2026, 11, 9)),
]


def _paper(ref, title, day, text=""):
    return {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, ref)), "external_id": ref, "title": title,
            "url": f"https://data.consilium.europa.eu/doc/document/{ref}/en/pdf", "published_date": _ts(day),
            "created_at": _ts(day), "updated_at": _ts(day), "updated_date": None, "html_content": text, "summary": None}


PAPERS = [
    _paper("ST-11447-2026-INIT", "European Council meeting (15 and 16 October 2026) – Annotated draft agenda In accordance with "
           "Article 3(1) of the Rules of Procedure", "2026-09-14", "ANNOTATED DRAFT AGENDA\n\nI. Competitiveness\nII. Ukraine"),
    _paper("ST-15692-2026-INIT", "Special meeting of the European Council (26 and 27 November 2026) – Draft conclusions", "2026-11-21"),
    _paper("ST-16196-2026-INIT", "Special meeting of the European Council (26 and 27 November 2026) - Summary table", "2026-11-21"),
    # Headed for the days first planned: the Council moved the meeting to the 16th.
    _paper("ST-15900-2026-INIT", "European Council meeting (17 and 18 December 2026) – Annotated draft agenda", "2026-11-17",
           "ANNOTATED DRAFT AGENDA for December"),
    # Not a paper of a meeting.
    _paper("ST-12632-2026-INIT", "Draft estimates of expenditure and revenue for the financial year 2027 (Section II - "
           "European Council and Council)", "2026-09-02"),
]


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class FakeSession:
    def __init__(self, meetings=MEETINGS, papers=PAPERS):
        self.meetings, self.papers, self.statements = meetings, papers, []

    def execute(self, stmt, params=None):
        sql, params = str(stmt), params or {}
        self.statements.append(sql)
        if "FROM council_feed_meetings WHERE body = :b" in sql:
            rows = [m for m in self.meetings if m["body"] == params["b"]]
            return _Result(sorted(rows, key=lambda m: (m["start_date"], m["guid"]), reverse=True))
        if "FROM institutional_publications WHERE source_slug = :s AND category = 'document' AND title ~ :rx" in " ".join(sql.split()):
            assert params["s"] == "consilium_register"
            rx = re.compile(params["rx"])
            return _Result([{k: p[k] for k in ("id", "external_id", "title", "url", "published_date", "created_at",
                                                "updated_at", "updated_date")} for p in self.papers if rx.search(p["title"])])
        if sql.startswith("SELECT id, html_content, summary"):
            return _Result([{"id": p["id"], "html_content": p["html_content"], "summary": p["summary"]}
                            for p in self.papers if p["id"] in params["ids"]])
        raise AssertionError(f"unexpected statement: {sql[:90]}")


def _request(path):
    return Request({"type": "http", "method": "GET", "path": path, "query_string": b"", "headers": [],
                    "server": ("test", 443), "scheme": "https"})


def _params(**kw):
    p = dict(q=None, published_from=None, published_to=None, updated_from=None, updated_to=None,
             include_removed=False, limit=25, page=1)
    p.update(kw)
    return p


def _euco(db=None, module=ec_v1, **kw):
    r = module.list_euco_meetings(request=_request("/api/v1/euco-meetings"), params=_params(**kw), user=None,
                                  db=db or FakeSession())
    return r.model_dump()


def test_the_sql_paper_pattern_reads_both_headings_and_nothing_else():
    assert "''" not in feed._SQL_PAPER
    assert re.search(feed._SQL_PAPER, PAPERS[0]["title"]) and re.search(feed._SQL_PAPER, PAPERS[1]["title"])
    assert not re.search(feed._SQL_PAPER, PAPERS[4]["title"])


@pytest.mark.parametrize("when, day", [
    ("15 and 16 October 2026", date(2026, 10, 15)),
    ("23 October 2025", date(2025, 10, 23)),
    ("30 June and 1 July 2022", date(2022, 6, 30)),
    ("sometime in 2026", None),
])
def test_a_papers_heading_gives_its_first_day(when, day):
    assert feed.first_day(when) == day


def test_the_list_serves_the_councils_meetings_newest_first_without_the_removed_one():
    out = _euco()
    assert out["total"] == 4
    assert [d["title"] for d in out["data"]] == [
        "European Council, 16 December 2026", "Special European Council, 26 and 27 November 2026",
        "European Council, 15 and 16 October 2026", "Tripartite Social Summit, 14 October 2026"]
    first = out["data"][0]
    assert first["content_type"] == "euco_meeting" and first["council_configuration"] is None
    assert first["meeting_date"] == date(2026, 12, 16) and first["meeting_end_date"] is None
    assert first["document_date"] == date(2026, 12, 16)
    assert first["public_url"] == f"{BASE}/european_council/2026/12/16/"
    assert "support for Ukraine" in first["body_txt"] and "support for Ukraine" in first["body_html"]
    assert out["data"][1]["meeting_end_date"] == date(2026, 11, 27)


def test_each_summit_carries_its_register_papers_and_the_text_of_its_agenda():
    by_day = {d["meeting_date"]: d for d in _euco()["data"]}
    october = by_day[date(2026, 10, 15)]
    assert october["document_ref"] == "ST 11447 2026 INIT"
    assert october["pdf_url"].endswith("ST-11447-2026-INIT/en/pdf")
    assert "II. Ukraine" in october["body_txt"] and "Annotated draft agenda, ST 11447 2026 INIT" in october["body_txt"]
    assert [p["kind"] for p in by_day[date(2026, 11, 26)]["documents"]] == ["Draft conclusions", "Summary table"]
    # The December summit moved from the 17th to the 16th and keeps the agenda headed 17 and 18 December.
    assert by_day[date(2026, 12, 16)]["document_ref"] == "ST 15900 2026 INIT"
    # The Tripartite Social Summit has no papers, and the budget paper joins nothing.
    assert by_day[date(2026, 10, 14)]["documents"] == []
    assert "ST 12632" not in str(_euco())


def test_a_paper_updates_its_meetings_change_date():
    october = {d["meeting_date"]: d for d in _euco()["data"]}[date(2026, 10, 15)]
    assert october["updated_date"] == _ts("2026-12-01")      # the row; its agenda is older
    late = [dict(PAPERS[0], updated_at=_ts("2026-12-15"))] + PAPERS[1:]
    october = {d["meeting_date"]: d for d in _euco(FakeSession(papers=late))["data"]}[date(2026, 10, 15)]
    assert october["updated_date"] == _ts("2026-12-15")


def test_filters_by_day_words_and_paper_reference():
    assert [d["meeting_date"] for d in _euco(published_from=date(2026, 11, 1))["data"]] == [date(2026, 12, 16), date(2026, 11, 26)]
    assert [d["meeting_date"] for d in _euco(published_to=date(2026, 10, 14))["data"]] == [date(2026, 10, 14)]
    assert [d["meeting_date"] for d in _euco(q="budget")["data"]] == [date(2026, 11, 26)]
    assert [d["meeting_date"] for d in _euco(q="ST 11447")["data"]] == [date(2026, 10, 15)]
    out = _euco(limit=2, page=2)
    assert out["total"] == 4 and [d["meeting_date"] for d in out["data"]] == [date(2026, 10, 15), date(2026, 10, 14)]


def test_a_removed_meeting_shows_when_asked_for_or_in_an_updated_window():
    assert _euco(include_removed=True)["total"] == 5
    windowed = _euco(updated_from=_ts("2026-12-10"))
    removed = [d for d in windowed["data"] if d["removed_date"] is not None]
    assert [d["meeting_date"] for d in removed] == [date(2026, 11, 13)]
    assert "no longer listed by the Council since 2026-12-16" in removed[0]["body_txt"]
    assert date(2026, 10, 15) not in [d["meeting_date"] for d in windowed["data"]]   # changed 1 Dec


def test_the_item_route_opens_a_meeting_by_its_id_and_by_its_old_id():
    db = FakeSession()
    new_id = MEETINGS[0]["id"]
    assert ec_v1.get_euco_meeting(item_id=new_id, user=None, db=db).id == new_id
    assert ec_v1.get_euco_meeting(item_id=OLD_ID.upper(), user=None, db=db).id == new_id
    removed = ec_v1.get_euco_meeting(item_id=MEETINGS[4]["id"], user=None, db=db)
    assert removed.removed_date == _ts("2026-12-16")
    with pytest.raises(HTTPException) as e:
        ec_v1.get_euco_meeting(item_id="not-a-meeting", user=None, db=db)
    assert e.value.status_code == 404 and e.value.detail["reason_code"] == "not_found"
    with pytest.raises(HTTPException):   # a Eurogroup id is not a European Council meeting
        ec_v1.get_euco_meeting(item_id=MEETINGS[5]["id"], user=None, db=db)


def test_the_eurogroup_route_serves_its_own_meetings_without_papers():
    out = eg_v1.list_eurogroup_meetings(request=_request("/api/v1/eurogroup-meetings"), params=_params(),
                                        user=None, db=FakeSession()).model_dump()
    assert out["total"] == 2
    first = out["data"][0]
    assert first["title"] == "Eurogroup, 10 December 2026" and first["council_configuration"] == "EUROGROUP"
    assert first["documents"] is None and first["document_ref"] is None
    assert "draft budgetary plans" in first["body_txt"]
    db = FakeSession()
    eg_v1.list_eurogroup_meetings(request=_request("/x"), params=_params(), user=None, db=db)
    assert not any("institutional_publications" in s and "title ~" in s for s in db.statements)


def test_the_v2_routes_delegate_to_the_same_handlers():
    v1, v2 = _euco(module=ec_v1), _euco(module=ec_v2)
    assert (v2["total"], v2["data"]) == (v1["total"], v1["data"])   # the envelope's own timestamp differs
    one = eg_v2.get_eurogroup_meeting(item_id=MEETINGS[5]["id"], user=None, db=FakeSession())
    assert one.title == "Eurogroup, 10 December 2026"


@pytest.mark.parametrize("module, path", [(ec_v1, "/euco-meetings"), (eg_v1, "/eurogroup-meetings"),
                                          (ec_v2, "/euco-meetings"), (eg_v2, "/eurogroup-meetings")])
def test_the_documented_route_takes_include_removed_and_the_other_routes_do_not(module, path):
    app = FastAPI()
    app.include_router(module.meetings_router)
    spec = app.openapi()
    params = {p["name"] for p in spec["paths"][path]["get"]["parameters"]}
    assert {"q", "published_from", "published_to", "updated_from", "updated_to", "include_removed", "limit", "page"} <= params
    desc = spec["paths"][path]["get"]["description"]
    for section in ("**What it does**", "**When to use it**", "**Input**", "**Try it**", "**You get back**"):
        assert section in desc
    assert "/api/v2/" in desc if module in (ec_v2, eg_v2) else "/api/v1/" in desc
    other = FastAPI()
    other.include_router(module.about_router)
    about = other.openapi()["paths"]
    assert not any("include_removed" in {p["name"] for p in v["get"].get("parameters", [])} for v in about.values())


def test_the_handlers_run_in_the_thread_pool():
    import inspect
    for fn in (ec_v1.list_euco_meetings, ec_v1.get_euco_meeting, eg_v1.list_eurogroup_meetings,
               eg_v1.get_eurogroup_meeting, ec_v2.list_euco_meetings, eg_v2.get_eurogroup_meeting):
        assert not inspect.iscoroutinefunction(fn), fn.__name__
