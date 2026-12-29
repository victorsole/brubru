"""B210: "new" is the file's own start date, never the day Brubru made the row."""
import inspect
import re

import pytest
from datetime import date
from types import SimpleNamespace

from api import dashboard
from services.alerts import saved_search_runner
from services.proactive import trigger_engine
from services.tracking.file_dates import active_on_sql, procedure_sql, started_on_sql


class _Db:
    """Records each query and compiles it, so a broken placeholder fails here."""

    def __init__(self):
        self.seen = []

    def execute(self, statement, params=None):
        statement.compile()
        self.seen.append((str(statement), params or {}))
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: [], first=lambda: None),
                               first=lambda: None, fetchall=lambda: [], scalar=lambda: 0)

    def rollback(self):
        pass


USER = SimpleNamespace(id="u", policy_interests_list=["Environment"], policy_interests=["Environment"])


def _window_queries(db):
    return [(q, p) for q, p in db.seen if "legislative_carriages" in q and ("cutoff" in p or "since" in p)]


def test_overview_card_filters_on_the_start_date():
    db = _Db()
    assert trigger_engine._briefing_new_file_match(db, USER) is None
    (query, params), = _window_queries(db)
    assert started_on_sql() + " >= :cutoff" in query
    assert "first_seen >=" not in query
    assert params["cutoff"].__class__.__name__ == "date"


def test_tile_and_its_fallbacks_use_the_start_date():
    db = _Db()
    dashboard._tile_new_this_week(db, USER)
    assert len(db.seen) == 3
    assert started_on_sql() + " >= :cutoff" in db.seen[0][0]
    assert all("oeil_key_events" in q and "ORDER BY started DESC" in q for q, _ in db.seen)


def test_saved_search_needs_a_new_file_or_a_change_to_a_held_row():
    sql = saved_search_runner._legislative_carriages_query().sql
    assert "first_seen > %(since)s AND COALESCE(" in sql
    assert "first_seen <= %(since)s AND GREATEST(" in sql and "last_updated > %(since)s" not in sql
    assert "%" not in started_on_sql()  # psycopg2 reads % as a placeholder


def test_no_reader_still_means_new_by_row_creation():
    for module in (trigger_engine, dashboard):
        assert "first_seen >= :cutoff" not in inspect.getsource(module)
        assert "first_seen > :since\n                      AND EXISTS" not in inspect.getsource(module)


def test_hot_this_week_ranks_by_the_files_own_activity():
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.orm import Session

    from api import legislative_train

    class Recording(Session):
        sql = []

        def query(self, *entities):
            query = super().query(*entities)

            def run(q):
                Recording.sql.append(str(q.statement.compile(dialect=postgresql.dialect())))
                row = SimpleNamespace(
                    id="1", file_id="f", title="A file with a long enough real title here",
                    current_status=None, oeil_procedure_ref="2023/2028(INI)", celex_numbers=[],
                    lead_committee="LIBE", committees=[], days_in_current_status=None,
                    is_recently_updated=True)
                return [(row, date(2026, 12, 20))]

            type(query).all = run
            return query

    original = __import__("sqlalchemy.orm", fromlist=["Query"]).Query.all
    try:
        out = legislative_train.get_hot_this_week_carriages(db=Recording(), limit=10)
    finally:
        __import__("sqlalchemy.orm", fromlist=["Query"]).Query.all = original
    sql = Recording.sql[0]
    assert "oeil_key_events" in sql and "ep_roll_call_votes" in sql
    where = sql.split("WHERE", 1)[1]
    assert "legislative_carriages.last_updated" not in where and "first_seen" not in where
    assert "legislative_carriages.is_recently_updated IS" not in where
    assert out["items"][0]["last_updated"] == out["items"][0]["last_activity"] == "2026-12-20"


def test_activity_never_reads_our_own_row_timestamps():
    sql = active_on_sql()
    for column in ("last_updated", "first_seen", "scraped_at", "updated_at"):
        assert column not in sql
    assert "active_on_sql" in inspect.getsource(saved_search_runner._legislative_carriages_query)


def test_new_legislative_files_are_procedures_only():
    for call in (lambda db: trigger_engine._briefing_new_file_match(db, USER),
                 lambda db: dashboard._tile_new_this_week(db, USER)):
        db = _Db()
        call(db)
        assert all(procedure_sql() in q for q, _ in db.seen)


def test_the_tile_says_so_when_it_shows_older_files():
    row = {"carriage_id": "1", "title": "An older file", "procedure_ref": "2024/0001(COD)",
           "current_status": "TABLED", "policy_areas": ["Environment"], "started": None}

    class Db(_Db):
        def execute(self, statement, params=None):
            super().execute(statement, params)
            rows = [] if "cutoff" in (params or {}) else [row]
            return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: rows))

    tile = dashboard._tile_new_this_week(Db(), USER)
    assert tile.is_fallback is True
    assert "last week" not in tile.chat_handoff_prompt


def test_a_scheduled_event_is_not_activity():
    """The bound is in the SQL itself: drop it and a plenary next month makes a file active."""
    events = active_on_sql().split("FROM ep_roll_call_votes")[0]
    assert "CAST(left(ev ->> 'date', 10) AS date) <= CURRENT_DATE" in events
    assert "vote_date <= CURRENT_DATE" in active_on_sql()


@pytest.mark.parametrize("ref,counts", [
    ("2026/0138(COD)", True), ("2023/0322(CNS)", True), ("2023/0264(BUD)", True),
    ("2025/0594(NLE)", True), ("2026/2087(DEC)", False), ("2026/2188(INI)", False), ("2026/2798(RSP)", False),
    ("2026/0001(IMM)", False), ("SWD(2026)0381", False), ("2026/0138", False)])
def test_only_law_making_procedures_are_new_legislative_files(ref, counts):
    pattern = procedure_sql().split("~ '", 1)[1].rstrip("'")
    assert bool(re.search(pattern, ref)) is counts
