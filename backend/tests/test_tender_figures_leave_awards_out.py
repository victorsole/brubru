"""28 Dec 2026: with every TED notice held, the Tenderator statistics, the chat's tender figures and
the lists counted awards as tenders ("New this week" from about 6,000 to 21,000). Each surface is
run here on a table holding one open call and one notice of each kind nobody can answer."""
import asyncio
import inspect
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from models.tender import Tender, TenderFetchJob, TenderMatch, TenderProfile
from services.tenders.status import NOT_OPPORTUNITIES


def _value(column, i, form):
    given = {"id": i, "form_type": form, "status": "open", "buyer_country": "BE", "cpv_main": "72000000",
             "procedure_type": "open", "estimated_value": 100.0 if form == "competition" else 900.0,
             "publication_number": f"{i}-2026", "estimated_value_currency": "EUR", "title": f"Notice {i}", "has_lots": 0,
             "publication_date": (datetime.utcnow() - timedelta(days=1)).isoformat(sep=" "),
             "created_at": (datetime.utcnow() - timedelta(days=1)).isoformat(sep=" "),
             "submission_deadline": None}
    return given.get(column)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    columns = [c.name for c in Tender.__table__.columns]

    @event.listens_for(engine, "connect")
    def _postgres_functions(connection, _record):
        connection.create_function("regexp_replace", 3, lambda s, p, r: None if s is None else re.sub(p, r, s))

    with engine.begin() as c:
        # The feed leaves out the Portal's own tenders, which it lists from this table.
        c.execute(text("CREATE TABLE ft_calls_for_tenders (tender_reference, is_test)"))
        c.execute(text(f"CREATE TABLE tenders ({', '.join(columns)})"))
        for i, form in enumerate(("competition", *NOT_OPPORTUNITIES), start=1):
            c.execute(text(f"INSERT INTO tenders VALUES ({', '.join(':' + n for n in columns)})"),
                      {n: _value(n, i, form) for n in columns})
        for model in (TenderProfile, TenderMatch, TenderFetchJob):
            names = ", ".join(c.name for c in model.__table__.columns)
            c.execute(text(f"CREATE TABLE {model.__tablename__} ({names})"))
    with Session(engine) as session:
        yield session


def test_the_public_statistics_count_only_notices_somebody_can_answer(db):
    from api import tenderator
    s = tenderator.get_statistics(db=db)
    assert (s.total_tenders, s.open_tenders, s.tenders_this_week, s.average_value) == (1, 1, 1, 100.0)
    assert s.by_country == {"BE": 1} and s.by_cpv_category == {"72": 1} and s.by_procedure_type == {"open": 1}


def test_the_chats_figures_count_only_notices_somebody_can_answer(db):
    from services.ai.tender_context_provider import TenderContextProvider
    got = asyncio.run(TenderContextProvider(db)._get_statistics(db))
    assert got == {"total_tenders": 1, "open_tenders": 1, "new_this_week": 1, "average_value": 100.0}


def test_the_admin_figures_count_the_same(db):
    from api import admin_tenders
    s = admin_tenders.get_admin_stats(admin=None, db=db)
    assert (s.total_tenders, s.open_tenders, s.tenders_this_week, s.average_value) == (1, 1, 1, 100.0)
    assert s.tenders_by_country == {"BE": 1} and s.tenders_by_sector == {"72": 1}


def test_the_tenderator_search_and_its_total_leave_awards_out(db):
    from services.tenders.tender_service import TenderService
    assert [t.form_type for t in TenderService(db).search_tenders(status=None)] == ["competition"]
    from api import tenderator
    kwargs = {k: getattr(p.default, "default", p.default) for k, p in
              inspect.signature(tenderator.search_tenders).parameters.items()}
    kwargs.update(db=db, status="open", page=1, page_size=20)
    got = asyncio.run(tenderator.search_tenders(**kwargs))
    assert got.total == 1 and len(got.tenders) == 1


def test_the_tenderator_ted_list_leaves_awards_out(db):
    from api import tenderator
    kwargs = {}
    for key, p in inspect.signature(tenderator.get_unified_feed).parameters.items():
        kwargs[key] = getattr(p.default, "default", p.default)
    kwargs.update(source="ted", db=db, personalised=False, client_filter=False, page=1, limit=20, include_totals=True,
                  current_user=SimpleNamespace(id="u", private_guide_slug=None, policy_interests=None, meta_json=None))
    got = tenderator.get_unified_feed(**kwargs)
    got = asyncio.run(got) if inspect.iscoroutine(got) else got
    body = got if isinstance(got, dict) else got.model_dump()
    assert body["totals"]["ted"] == 1 and len(body["items"]) == 1


def test_the_opportunities_union_leaves_awards_out():
    from api.v2.funding import opportunities
    sql = str(opportunities._sources(None, None).original.compile(dialect=postgresql.dialect(),
                                                                  compile_kwargs={"literal_binds": True}))
    ted = next(part for part in sql.split("UNION ALL") if "FROM tenders" in part)
    assert "tenders.form_type IS NULL OR (tenders.form_type NOT IN ('result'" in ted


def test_the_calendar_shows_no_award_as_a_deadline(db):
    from api import tenderator
    past = (datetime.utcnow() - timedelta(days=2)).isoformat(sep=" ")
    db.execute(text("UPDATE tenders SET submission_deadline = :d"), {"d": past})
    kwargs = {k: getattr(p.default, "default", p.default) for k, p in
              inspect.signature(tenderator.get_calendar_deadlines).parameters.items()}
    kwargs.update(db=db, current_user=None, only_open=False, months_ahead=6)
    got = tenderator.get_calendar_deadlines(**kwargs)
    got = asyncio.run(got) if inspect.iscoroutine(got) else got
    items = got["items"] if isinstance(got, dict) else got.items
    assert [i["ref"] for i in items if i["source"] == "ted"] == ["1-2026"]
