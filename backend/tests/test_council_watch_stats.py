"""The Council Watch tiles are counts, not the lengths of the capped lists (B187, 29 Dec 2026)."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

import api.council_watch as cw
from models.ep_vote import EpVote
from models.eu_calendar import EUCalendarEvent
from models.eu_news_item import EuNewsItem

USER = SimpleNamespace(subscription_tier="blue", role="user", id="u", policy_interests_list=[])


def _insert(db, model, rows):
    """Rows into a table made from the model's column names alone (its types are PostgreSQL's)."""
    columns = [c.name for c in model.__table__.columns]
    db.execute(text(f"CREATE TABLE IF NOT EXISTS {model.__tablename__} ({', '.join(columns)})"))
    for row in rows:
        db.execute(text(f"INSERT INTO {model.__tablename__} ({', '.join(row)}) "
                        f"VALUES ({', '.join(':' + k for k in row)})"), row)


@pytest.fixture
def db():
    session = Session(create_engine("sqlite://"))
    now = datetime.combine(date.today(), datetime.min.time())
    _insert(session, EUCalendarEvent, [
        {"id": str(i), "institution": "COUNCIL", "title": "m", "start_date": str(now + timedelta(days=i - 20)),
         "council_configuration": "ECOFIN" if i else "AGRIFISH"} for i in range(150)])     # 130 from today on
    _insert(session, EuNewsItem, [
        {"id": str(i), "institution": "COUNCIL", "title": "n", "news_date": str(date.today() - timedelta(days=days))}
        for i, days in enumerate([1] * 100 + [90] + [91] * 5)])
    _insert(session, EpVote, [{"id": "1", "level": "council"}, {"id": "2", "level": "plenary"}])
    session.execute(text("CREATE TABLE ep_emeeting_documents (reference, document_key, doc_kind, committee_code, "
                         "title, item_title)"))
    for i in range(190):      # 95 documents, each tabled twice; one of another kind
        session.execute(text("INSERT INTO ep_emeeting_documents VALUES (:r, :k, 'council_document', 'CULT', 't', 't')"),
                        {"r": None if i % 95 == 0 else f"ST {i % 95}", "k": "no-ref" if i % 95 == 0 else str(i)})
    session.execute(text("INSERT INTO ep_emeeting_documents VALUES ('other', 'o', 'report', 'CULT', 't', 't')"))
    session.execute(text("CREATE TABLE institutional_publications (source_slug, category, extra_metadata, title, "
                         "external_id, url, published_date, summary)"))
    session.execute(text(
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 2500) "
        "INSERT INTO institutional_publications (source_slug, category, extra_metadata, title) SELECT 'consilium_register', 'document', "
        "CASE WHEN i <= 7 THEN :ahead WHEN i <= 9 THEN :past END, 't' FROM n"),
        {"ahead": '{"meeting_date": "%s"}' % date.today().isoformat(), "past": '{"meeting_date": "2020-01-01"}'})
    session.execute(text("INSERT INTO institutional_publications (source_slug, category, title) VALUES ('other', 'document', 't'), "
                         "('consilium_register', 'news', 't')"))
    return session


def test_every_tile_counts_past_the_length_of_its_list(db):
    got = cw.stats(my_interests=False, db=db, user=USER)
    assert got["total_meetings"] == 150 and got["upcoming_meetings"] == 130      # the list holds 120
    assert got["recent_outcomes"] == 101                                          # the list holds 80
    assert got["council_documents"] == 95                                         # the list holds 80
    assert got["register_documents"] == 2500 and got["register_upcoming"] == 7    # the list holds 2000
    assert got["council_votes"] == 1
    assert got["your_configurations"] == ["AGRIFISH", "ECOFIN"]                   # AGRIFISH is past the 120


def test_with_the_lens_the_tiles_count_every_match_not_the_rows_listed(monkeypatch):
    def items(db, user, my_interests, search, seen=None):
        seen.update(matched=10376, upcoming=8)
        return [{"meeting_date": None}]

    monkeypatch.setattr(cw, "_register_items", items)
    assert cw._register_figures(None, USER, True, date.today().isoformat()) == (10376, 8)


@pytest.mark.parametrize("kind, total, listed", [("meeting", 150, 1), ("outcome", 106, 1), ("document", 95, 1),
                                                 ("register", 2500, 1), ("all", 2851, 4)])
def test_the_list_total_counts_what_matches_not_what_was_fetched(db, monkeypatch, kind, total, listed):
    for name in ("_meeting_items", "_outcome_items", "_document_items", "_register_items"):
        monkeypatch.setattr(cw, name, lambda *a, **k: [{"date": "2026-01-01"}])
    got = cw.list_activity(my_interests=False, kind=kind, search=None, limit=60, offset=0, db=db, user=USER)
    assert (got["total"], got["listed"]) == (total, listed)


def test_with_the_lens_the_register_total_is_every_match(db, monkeypatch):
    def items(db, user, my_interests, search, seen=None):
        seen.update(matched=10376, upcoming=8)
        return [{"date": None}, {"date": None}]

    monkeypatch.setattr(cw, "_register_items", items)
    got = cw.list_activity(my_interests=True, kind="register", search=None, limit=60, offset=0, db=db, user=USER)
    assert (got["total"], got["listed"]) == (10376, 2)


def test_a_search_narrows_the_register_count_as_it_narrows_the_list():
    class _DB:
        def execute(self, statement, params):
            assert "(title ILIKE :s OR external_id ILIKE :s)" in str(statement) and params["s"] == "%cbam%"
            return SimpleNamespace(fetchone=lambda: (3, 1))

    assert cw._register_count(_DB(), "cbam", "2026-12-29") == (3, 1)
