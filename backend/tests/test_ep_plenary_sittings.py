"""Plenary days come from the Parliament's own list of sittings (16 Dec 2026, B029 / O274).

The hand-made calendar files put 32 of 2025's plenary days a week early (13-16 January
instead of 20-23 January, and so on for eight sessions) and missed 33 sittings; 21 rows of
2026 sat a week early under an older id form. The Parliament's open data lists every sitting
(data.europarl.europa.eu /meetings, PLENARY_SITTING, with its place): up to the last sitting
it lists, those decide which days are plenary days.
"""
from datetime import date

import pytest

import services.scrapers.ep_calendar_loader as loader
from services.scrapers.ep_calendar_loader import (
    fetch_ep_sittings, load_ep_calendar, parse_ep_sittings, sitting_events,
)
from services.scrapers.eu_calendar_sync_service import EUCalendarSyncService, ep_calendar_years

SXB = "http://publications.europa.eu/resource/authority/place/FRA_SXB"
BRU = "http://publications.europa.eu/resource/authority/place/BEL_BRU"


def _item(day, place=SXB, kind="def/ep-activities/PLENARY_SITTING"):
    return {"activity_date": day, "had_activity_type": kind, "hasLocality": place,
            "activity_id": f"MTG-PL-{day}"}


# The real 2025 sittings, as the Parliament listed them on 16 December 2026.
SITTINGS_2025 = [
    "2025-01-20", "2025-01-21", "2025-01-22", "2025-01-23", ("2025-01-29", BRU),
    "2025-02-10", "2025-02-11", "2025-02-12", "2025-02-13",
    "2025-03-10", "2025-03-11", "2025-03-12", "2025-03-13",
    "2025-03-31", "2025-04-01", "2025-04-02", "2025-04-03",
    "2025-05-05", "2025-05-06", "2025-05-07", "2025-05-08", ("2025-05-21", BRU), ("2025-05-22", BRU),
    "2025-06-16", "2025-06-17", "2025-06-18", "2025-06-19",
    "2025-07-07", "2025-07-08", "2025-07-09", "2025-07-10",
    "2025-09-08", "2025-09-09", "2025-09-10", "2025-09-11",
    "2025-10-06", "2025-10-07", "2025-10-08", "2025-10-09",
    "2025-10-20", "2025-10-21", "2025-10-22", "2025-10-23",
    ("2025-11-12", BRU), ("2025-11-13", BRU),
    "2025-11-24", "2025-11-25", "2025-11-26", "2025-11-27",
    "2025-12-15", "2025-12-16", "2025-12-17", "2025-12-18",
]


def _items_2025():
    return [_item(*s) if isinstance(s, tuple) else _item(s) for s in SITTINGS_2025]


def _plenary_days(events):
    return sorted(e["start_date"] for e in events if e["event_type"] == "plenary_session")


# --- reading the Parliament's list ---------------------------------------------------------

def test_parse_keeps_only_this_years_plenary_sittings_with_their_place():
    items = [_item("2025-01-20"), _item("2025-01-29", BRU),
             _item("2025-01-21", kind="def/ep-activities/COMMITTEE_MEETING"),
             _item("2024-12-19")]
    assert parse_ep_sittings(items, 2025) == [
        {"date": date(2025, 1, 20), "place": "Strasbourg"},
        {"date": date(2025, 1, 29), "place": "Brussels"},
    ]


def test_parse_refuses_an_unreadable_date():
    assert parse_ep_sittings([_item("2025-01-20"), _item("20 January")], 2025) is None


def test_parse_of_the_real_2025_list_has_53_sittings_5_in_brussels():
    s = parse_ep_sittings(_items_2025(), 2025)
    assert len(s) == 53
    assert sum(1 for x in s if x["place"] == "Brussels") == 5


class _Resp:
    def __init__(self, status, body=None, bad_json=False):
        self.status_code, self._body, self._bad = status, body, bad_json

    def json(self):
        if self._bad:
            raise ValueError("not json")
        return self._body


@pytest.mark.parametrize("resp, expected", [
    (_Resp(204), []),                                   # no sitting listed for the year yet
    (_Resp(500), None),
    (_Resp(429), None),
    (_Resp(200, bad_json=True), None),
    (_Resp(200, {"unexpected": 1}), None),
])
def test_fetch_tells_an_empty_year_from_an_unreadable_list(monkeypatch, resp, expected):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: resp)
    assert fetch_ep_sittings(2027) == expected


def test_fetch_network_error_is_none(monkeypatch):
    import requests

    def boom(*a, **k):
        raise requests.ConnectionError("down")
    monkeypatch.setattr(requests, "get", boom)
    assert fetch_ep_sittings(2026) is None


# --- one row per sitting -------------------------------------------------------------------

def test_sitting_rows_are_numbered_per_week_and_carry_their_place():
    ev = sitting_events(parse_ep_sittings(_items_2025()[:5], 2025))
    assert [(e["start_date"].day, e["title"], e["venue"]) for e in ev] == [
        (20, "EP Plenary Session (Day 1)", "Strasbourg"),
        (21, "EP Plenary Session (Day 2)", "Strasbourg"),
        (22, "EP Plenary Session (Day 3)", "Strasbourg"),
        (23, "EP Plenary Session (Day 4)", "Strasbourg"),
        (29, "EP Plenary Session (Day 1)", "Brussels"),
    ]
    assert ev[0]["external_id"] == "ep_2025_plenary_2025-01-20"   # the id the file path uses
    assert "Strasbourg" in ev[0]["description"] and "Brussels" in ev[4]["description"]
    assert {e["source"] for e in ev} == {"ep_calendar_json"}


# --- the loader: sittings decide, the file speaks after them --------------------------------

def test_2025_plenary_days_are_the_sittings_not_the_file():
    ev = load_ep_calendar(2025, parse_ep_sittings(_items_2025(), 2025))
    days = _plenary_days(ev)
    assert days == [date.fromisoformat(s if isinstance(s, str) else s[0]) for s in SITTINGS_2025]
    assert date(2025, 1, 13) not in days          # the file's week-early session
    assert date(2025, 1, 20) in days


def test_the_file_alone_is_what_went_wrong():
    """Guard on the instrument: without the sittings the 2025 file still says 13 January."""
    assert date(2025, 1, 13) in _plenary_days(load_ep_calendar(2025))


def test_other_activities_are_unchanged_by_the_sittings():
    def rest(events):
        return sorted((e["external_id"], e["event_type"]) for e in events if e["event_type"] != "plenary_session")
    assert rest(load_ep_calendar(2025, parse_ep_sittings(_items_2025(), 2025))) == rest(load_ep_calendar(2025))


def test_the_file_still_speaks_after_the_last_listed_sitting():
    """A list that stops in March (the year's later agendas not out) leaves the file's later plenary days."""
    sittings = [{"date": date(2026, 1, 19), "place": "Strasbourg"}, {"date": date(2026, 3, 12), "place": "Strasbourg"}]
    days = _plenary_days(load_ep_calendar(2026, sittings))
    file_days = _plenary_days(load_ep_calendar(2026))
    assert [d for d in days if d <= date(2026, 3, 12)] == [date(2026, 1, 19), date(2026, 3, 12)]
    assert [d for d in days if d > date(2026, 3, 12)] == [d for d in file_days if d > date(2026, 3, 12)]


def test_no_file_for_the_year_still_gives_the_sittings():
    sittings = [{"date": date(2027, 1, 18), "place": "Strasbourg"}]
    ev = load_ep_calendar(2027, sittings)
    assert _plenary_days(ev) == [date(2027, 1, 18)]


def test_no_external_id_twice():
    ev = load_ep_calendar(2025, parse_ep_sittings(_items_2025(), 2025))
    ids = [e["external_id"] for e in ev]
    assert len(ids) == len(set(ids))


# --- the sync -------------------------------------------------------------------------------

def test_years_are_last_this_and_next():
    assert ep_calendar_years(date(2026, 12, 16)) == [2025, 2026, 2027]


def test_an_unreadable_list_writes_nothing(monkeypatch):
    """Never fall back on the file that put a year's plenary days on the wrong weeks."""
    import services.scrapers.eu_calendar_sync_service as sync
    monkeypatch.setattr(sync, "fetch_ep_sittings", lambda year: None)
    svc = EUCalendarSyncService.__new__(EUCalendarSyncService)
    svc._get_db = lambda: pytest.fail("the database was opened")
    r = svc.sync_ep_calendar(2025)
    assert r["errors"] == 1 and r["added"] == r["updated"] == r["removed"] == 0


class _Rec:
    """Records each statement; answers 0 to counts and [] to DELETE ... RETURNING."""

    def __init__(self):
        self.sql = []

    def execute(self, stmt, params=None):
        self.sql.append((str(stmt), params))
        sql = str(stmt)
        return _Res(0 if sql.startswith("SELECT count") else [])


class _Res:
    def __init__(self, v): self.v = v
    def scalar(self): return self.v
    def fetchall(self): return self.v


def test_a_list_cut_short_removes_nothing():
    svc = EUCalendarSyncService.__new__(EUCalendarSyncService)
    db, result = _Rec(), {"errors": 0, "removed": 0}
    two = [{"date": date(2025, 1, 20), "place": "Strasbourg"}, {"date": date(2025, 12, 18), "place": "Strasbourg"}]
    svc._prune_ep_plenary(db, 2025, two, load_ep_calendar(2025, two), result)
    assert db.sql == [] and result["errors"] == 1


def test_prune_is_bounded_to_this_source_year_and_span_and_spares_referenced_rows():
    svc = EUCalendarSyncService.__new__(EUCalendarSyncService)
    db, result = _Rec(), {"errors": 0, "removed": 0}
    s = parse_ep_sittings(_items_2025(), 2025)
    ev = load_ep_calendar(2025, s)
    svc._prune_ep_plenary(db, 2025, s, ev, result)
    delete = next((sql, p) for sql, p in db.sql if sql.startswith("DELETE"))
    sql, p = delete
    for must in ("e.source = 'ep_calendar_json'", "e.institution = 'EP'", "e.event_type = 'plenary_session'",
                 "e.start_date >= :y0", "e.start_date <= :until", "NOT (e.external_id = ANY(:keep))",
                 "AND NOT (EXISTS (SELECT 1 FROM user_calendar_subscriptions",
                 "user_calendar_event_archives"):
        assert must in sql, must
    assert p["y0"] == date(2025, 1, 1) and p["until"] == date(2025, 12, 18)
    assert set(p["keep"]) == {e["external_id"] for e in ev if e["event_type"] == "plenary_session"}
    assert len(p["keep"]) == 53


def test_prune_sql_compiles_for_postgres():
    from sqlalchemy import text
    from sqlalchemy.dialects import postgresql
    svc = EUCalendarSyncService.__new__(EUCalendarSyncService)
    db = _Rec()
    s = parse_ep_sittings(_items_2025(), 2025)
    svc._prune_ep_plenary(db, 2025, s, load_ep_calendar(2025, s), {"errors": 0, "removed": 0})
    for sql, p in db.sql:
        compiled = str(text(sql).bindparams(**p).compile(dialect=postgresql.dialect()))
        assert ":keep" not in compiled and "%(keep)s" in compiled


def test_college_query_leaves_out_brussels_sittings(monkeypatch):
    """A Tuesday Brussels sitting (27 Jan, 24 Feb 2026) does not move the College to Tuesday."""
    import services.scrapers.eu_calendar_sync_service as sync
    seen = {}

    class _DB:
        def execute(self, stmt, params=None):
            seen["sql"] = str(stmt)
            raise RuntimeError("stop here")

        def close(self):
            pass

    svc = EUCalendarSyncService.__new__(EUCalendarSyncService)
    svc._get_db = lambda: _DB()
    svc._should_close_db = lambda: False
    svc.sync_ec_college(months_ahead=1)
    assert "plenary_session" in seen["sql"] and "coalesce(venue, '') <> 'Brussels'" in seen["sql"]
