"""The MEUB interest lens: one lower() per row, and one read for the lobby tiles (B212)."""
from __future__ import annotations

import types
from datetime import date, timedelta

import fastapi.dependencies.utils as fu
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

fu.ensure_multipart_is_installed = lambda: None

from api import lobby_meetings, mep_watch, parliamentary_questions  # noqa: E402
from models.mep_lobby_meeting import MepLobbyMeeting  # noqa: E402
from models.w4_entities import ParliamentaryQuestion, TransparencyMeeting  # noqa: E402
from services.tracking import pi_filter  # noqa: E402

_USER = types.SimpleNamespace(id="u", subscription_tier="blue")
_KEYWORDS = {"data act", "Cyber", " ai "}


def _sql(clause) -> tuple:
    compiled = clause.compile(dialect=postgresql.dialect())
    return str(compiled), list(compiled.params.values())


class _Caught:
    """Stands in for a query: keeps the filter it was given."""

    def __init__(self):
        self.clauses = []

    def filter(self, clause):
        self.clauses.append(clause)
        return self


def _interests(monkeypatch, module):
    monkeypatch.setattr(module, "_interest_list", lambda _u: ["x"])
    monkeypatch.setattr(module, "keywords_for_interests", lambda _i: _KEYWORDS)


@pytest.mark.parametrize("module, lens, columns", [
    (mep_watch, "_pi_filter", ("subject", "text_question")),
    (parliamentary_questions, "_apply_pi", ("subject", "text_question"))])
def test_the_question_lenses_lower_each_column_once(monkeypatch, module, lens, columns):
    _interests(monkeypatch, module)
    query = _Caught()
    assert getattr(module, lens)(query, _USER)[1] is True
    sql, params = _sql(query.clauses[0])
    for column in columns:
        assert sql.count(f"lower(parliamentary_questions.{column}) LIKE ANY") == 1
    assert "ILIKE" not in sql and ["% ai %", "%cyber%", "%data act%"] in params


@pytest.mark.parametrize("build, column", [
    (lobby_meetings._filtered_query, "lower(transparency_meetings.subject) LIKE ANY"),
    (lobby_meetings._mlm_query, "lower(mep_lobby_meetings.organisation) LIKE ANY")])
def test_the_lobby_lenses_lower_the_column_once(monkeypatch, build, column):
    _interests(monkeypatch, lobby_meetings)
    query = _Caught()
    db = types.SimpleNamespace(query=lambda _model: query)
    args = (db, _USER, True, None, None) + ((None, None) if build is lobby_meetings._filtered_query else ())
    assert build(*args)[1] is True
    sql, params = _sql(query.clauses[0])
    assert sql.count(column) == 1 and "ILIKE" not in sql and ["% ai %", "%cyber%", "%data act%"] in params


def test_the_shared_lens_lowers_each_column_once_too(monkeypatch):
    monkeypatch.setattr(pi_filter, "keywords_for_interests", lambda _i: _KEYWORDS)
    sql, params = pi_filter.build_pi_clause(["x"], pi_filter.AnchorSpec(keyword_cols=["title", "summary"]), pfx="p")
    keys = "ARRAY[:p_kw_0, :p_kw_1, :p_kw_2]"
    assert f"lower(title) LIKE ANY ({keys})" in sql and f"lower(summary) LIKE ANY ({keys})" in sql
    assert sorted(params.values()) == ["% ai %", "%cyber%", "%data act%"]


def _table(model):
    engine = create_engine("sqlite://")
    sent: list = []
    event.listen(engine, "before_cursor_execute", lambda *a: sent.append(a[2]))
    db = Session(engine)
    name = model.__table__.name
    db.connection().exec_driver_sql(f"CREATE TABLE {name} ({', '.join(c.name for c in model.__table__.columns)})")
    return db, sent, name


def test_the_lobby_tiles_come_from_one_read(monkeypatch):
    db, sent, name = _table(TransparencyMeeting)
    today = date.today()
    meetings = [("Zeta", "GROW", today), ("Zeta", "GROW", today - timedelta(days=200)), ("Alpha", "COMP", today),
                ("Alpha", None, today - timedelta(days=400)), ("Beta", "GROW", None), (None, "COMP", today)]
    for i, (org, dg, when) in enumerate(meetings):
        db.connection().exec_driver_sql(
            f"INSERT INTO {name} (id, organisation_met, host_dg, meeting_date) VALUES (?, ?, ?, ?)",
            (str(i), org, dg, when.isoformat() if when else None))
    monkeypatch.setattr(lobby_meetings, "_require_yellow", lambda _u: None)
    sent.clear()
    got = lobby_meetings.stats(my_interests=False, dg=None, search=None, date_from=None, date_to=None, db=db,
                               user=_USER)
    assert len(sent) == 1
    assert (got["total"], got["distinct_organisations"], got["distinct_dgs"], got["recent_90d"]) == (6, 3, 2, 3)
    assert got["top_organisations"][:3] == [{"organisation": "Alpha", "count": 2}, {"organisation": "Zeta", "count": 2},
                                            {"organisation": None, "count": 1}]
    assert [(d["dg"], d["count"]) for d in got["top_dgs"]] == [("GROW", 3), ("COMP", 2)]
    assert sum(m["count"] for m in got["monthly"]) == 5 and got["monthly"] == sorted(got["monthly"],
                                                                                    key=lambda m: m["month"])


def test_the_parliament_side_answers(monkeypatch):
    db, _, _ = _table(MepLobbyMeeting)
    monkeypatch.setattr(lobby_meetings, "_require_yellow", lambda _u: None)
    got = lobby_meetings.list_parliament(my_interests=False, committee=None, search=None, limit=80, offset=0, db=db,
                                         user=_USER)
    assert got["total"] == 0


def test_the_mep_ranking_reads_four_columns_and_settles_the_cut_by_id(monkeypatch):
    db, sent, _ = _table(ParliamentaryQuestion)
    monkeypatch.setattr(mep_watch, "_require_yellow", lambda _u: None)
    sent.clear()
    mep_watch.list_meps(my_interests=False, search=None, limit=40, db=db, user=_USER)
    selected = sent[0].split("FROM")[0]
    assert selected.count("parliamentary_questions.") == 4
    order = sent[0].split("ORDER BY")[1]
    assert "submitted_date DESC" in order and "parliamentary_questions.id" in order
