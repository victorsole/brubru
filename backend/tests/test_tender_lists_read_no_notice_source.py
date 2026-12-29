"""A list of notices never reads their eForms XML or parsed JSON, and loads them in one query (B209)."""
from __future__ import annotations

import asyncio
import types
import uuid
from datetime import datetime, timedelta

import fastapi.dependencies.utils as fu
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

fu.ensure_multipart_is_installed = lambda: None

from api import tenderator  # noqa: E402
from models.funding_tenders import FtCallForProposals, FtCallForTenders  # noqa: E402
from models.tender import Tender, TenderMatch, TenderProfile  # noqa: E402
from schemas.tender_schemas import TenderSummary  # noqa: E402
from services.tenders.matcher import TenderMatcher  # noqa: E402
from services.tenders.tender_service import TenderService  # noqa: E402

_USER = types.SimpleNamespace(id=uuid.uuid4(), subscription_tier="blue")


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    session = Session(engine)
    for model in (Tender, TenderMatch, TenderProfile, FtCallForProposals, FtCallForTenders):
        name = model.__table__.name
        session.connection().exec_driver_sql(f"CREATE TABLE {name} ({', '.join(c.name for c in model.__table__.columns)})")
    soon = (datetime.utcnow() + timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S.000000")
    for i in (1, 2, 3):
        session.connection().exec_driver_sql(
            "INSERT INTO tenders (id, publication_number, title, description, status, form_type, submission_deadline, "
            "publication_date, buyer_country, estimated_value_currency, xml_content, raw_json) "
            "VALUES (?, ?, 'Cloud services', 'd', 'open', 'competition', ?, '2026-12-01', 'BE', 'EUR', '<x/>', '{}')",
            (i, f"{i}-2026", soon))
    session.sent = []
    event.listen(engine, "before_cursor_execute", lambda *a: session.sent.append(a[2]))
    return session


def _done(result):
    """The tenderator routes are sync since 6310f9009; the matcher still returns coroutines."""
    return asyncio.run(result) if asyncio.iscoroutine(result) else result


def _source_read(sent):
    """Statements that send a notice's source back. A count sends no column, whatever its subquery names."""
    return [s for s in sent if not s.startswith("SELECT count(*)") and ("tenders.xml_content" in s or "tenders.raw_json" in s)]


def test_the_search_shows_its_cards_from_one_query(db):
    found = TenderService(db).search_tenders(status="open", limit=10)
    assert [TenderSummary.model_validate(t).title for t in found] == ["Cloud services"] * 3
    assert len(db.sent) == 1 and not _source_read(db.sent)


def test_several_cards_are_read_together(db):
    service = TenderService(db)
    assert service.get_tender_cards([]) == {} and not db.sent
    cards = service.get_tender_cards([1, 3])
    assert sorted(cards) == [1, 3] and cards[1].description == "d" and cards[3].buyer_country == "BE"
    assert len(db.sent) == 1 and not _source_read(db.sent)


def test_the_calendar_reads_the_dates_and_nothing_of_the_source(db, monkeypatch):
    monkeypatch.setattr(tenderator, "_TED_OPPORTUNITY", Tender.id > 0)
    got = tenderator.get_calendar_deadlines(months_ahead=6, only_open=True, current_user=_USER, db=db)
    got = asyncio.run(got) if asyncio.iscoroutine(got) else got
    items = got["items"] if isinstance(got, dict) else got.items
    assert len([i for i in items if i]) == 3
    notices = [s for s in db.sent if "FROM tenders" in s]
    assert len(notices) == 1 and not _source_read(db.sent) and "tenders.description" not in notices[0]


def test_matching_one_profile_reads_no_source(db, monkeypatch):
    db.connection().exec_driver_sql("INSERT INTO tender_profiles (id, user_id, is_active) VALUES (1, ?, 1)", (_USER.id.hex,))
    matcher = TenderMatcher(db)
    seen = []
    monkeypatch.setattr(matcher, "_calculate_match",
                        lambda t, p: (seen.append(t.title), types.SimpleNamespace(total_score=-1))[1])
    db.sent.clear()
    assert asyncio.run(matcher.match_single_profile(1)) == [] and len(seen) == 3
    assert any("FROM tenders" in s for s in db.sent) and not _source_read(db.sent)


def test_scoring_for_small_firms_reads_no_source(db, monkeypatch):
    service = TenderService(db)
    monkeypatch.setattr(service.sme_scorer, "get_sme_analysis", lambda data: {"sme_suitability_score": 50.0})
    monkeypatch.setattr(db, "commit", db.flush)
    db.sent.clear()
    assert service.batch_score_sme_suitability() == 3
    assert any("FROM tenders" in s for s in db.sent) and not _source_read(db.sent)


def test_my_matches_and_the_dashboard_read_their_cards_together(db, monkeypatch):
    # The service takes the user's id as text, which only PostgreSQL turns back into a UUID.
    monkeypatch.setattr(TenderService, "get_user_matches", lambda self, **kw: self.db.query(TenderMatch).all())
    for i in (1, 2, 3):
        db.connection().exec_driver_sql(
            "INSERT INTO tender_matches (id, user_id, tender_id, match_score, is_saved, is_dismissed, is_applied, "
            "is_viewed, created_at) VALUES (?, ?, ?, 80, 0, 0, 0, 0, '2026-12-01 00:00:00.000000')",
            (i, _USER.id.hex, i))
    db.sent.clear()
    got = _done(tenderator.get_my_matches(
        include_dismissed=False, saved_only=False, min_score=None, page=1, page_size=20, current_user=_USER,
        service=TenderService(db), db=db))
    assert len(got.matches) == 3 and not _source_read(db.sent)
    assert sum("FROM tenders" in s for s in db.sent) == 1
    db.sent.clear()
    _done(tenderator.get_dashboard_stats(current_user=_USER, db=db))
    assert any("JOIN tenders" in s for s in db.sent) and not _source_read(db.sent)


def test_the_chat_reads_its_matches_together(db, monkeypatch):
    from services.ai import tender_context_provider as provider

    monkeypatch.setattr(TenderService, "get_user_matches",
                        lambda self, **kw: [types.SimpleNamespace(tender_id=i, match_score=80, match_details={}, match_reasons=[],
                                                                  is_saved=False) for i in (1, 2, 3)])
    db.sent.clear()
    instance = provider.TenderContextProvider(db=db)
    for name in ("_fetch_funding_calls", "_fetch_agency_opportunities"):
        monkeypatch.setattr(instance, name, lambda *a, **k: [])
    intent = provider.TenderIntent(is_tender_query=True, intent_type="match", confidence=1.0)
    got = asyncio.run(instance.fetch_tender_context(intent, user_id=_USER.id.hex, limit=10))
    assert len(got.user_matches) == 3
    assert sum("FROM tenders" in s for s in db.sent) == 1 and not _source_read(db.sent)


def test_the_card_loads_every_column_a_list_answers_with(db):
    """A field of TenderSummary left out of tender_card() would be read one query a notice."""
    card = TenderService(db).get_tender_cards([1])[1]
    db.expunge(card)                      # a column left out can no longer be fetched
    for name in TenderSummary.model_fields:
        getattr(card, name)


@pytest.mark.parametrize("state", ["open", "closed", "awarded", "cancelled", "forthcoming", "unknown"])
def test_a_match_with_any_stored_status_is_answered(state):
    """On 29 Dec 2026 45,482 notices were forthcoming or unknown, and a list holding one answered 500."""
    assert TenderSummary(id=1, publication_number="1-2026", title="t", status=state).status.value == state
