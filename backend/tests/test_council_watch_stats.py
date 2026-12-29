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
    session.execute(text("CREATE TABLE institutional_publications (source_slug, category, extra_metadata, title)"))
    session.execute(text(
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 2500) "
        "INSERT INTO institutional_publications SELECT 'consilium_register', 'document', "
        "CASE WHEN i <= 7 THEN :ahead WHEN i <= 9 THEN :past END, 't' FROM n"),
        {"ahead": '{"meeting_date": "%s"}' % date.today().isoformat(), "past": '{"meeting_date": "2020-01-01"}'})
    session.execute(text("INSERT INTO institutional_publications VALUES ('other', 'document', NULL, 't'), "
                         "('consilium_register', 'news', NULL, 't')"))
    return session


def test_every_tile_counts_past_the_length_of_its_list(db):
    got = cw.stats(my_interests=False, db=db, user=USER)
    assert got["total_meetings"] == 150 and got["upcoming_meetings"] == 130      # the list holds 120
    assert got["recent_outcomes"] == 101                                          # the list holds 80
    assert got["council_documents"] == 95                                         # the list holds 80
    assert got["register_documents"] == 2500 and got["register_upcoming"] == 7    # the list holds 2000
    assert got["register_searched"] is None and got["council_votes"] == 1
    assert got["your_configurations"] == ["AGRIFISH", "ECOFIN"]                   # AGRIFISH is past the 120


def test_with_the_lens_the_register_says_when_only_the_newest_were_searched(monkeypatch):
    def items(db, user, my_interests, search, seen=None):
        seen["capped"] = capped
        return [{"meeting_date": date.today().isoformat()}, {"meeting_date": None}]

    monkeypatch.setattr(cw, "_register_items", items)
    for capped in (True, False):
        assert cw._register_figures(None, USER, True, date.today().isoformat()) == (2, 1, capped)


@pytest.mark.parametrize("found, capped", [(cw._REGISTER_CANDIDATES, True), (cw._REGISTER_CANDIDATES - 1, False)])
def test_the_search_is_capped_only_when_the_candidates_fill_it(monkeypatch, found, capped):
    row = {"external_id": "ST 1", "title": "t", "url": None, "published_date": None, "meeting_date": None,
           "summary": "", "html_content": ""}
    monkeypatch.setattr(cw, "_pi", lambda user: (set(), {"nothing"}))

    class _DB:
        def execute(self, statement, params):
            assert f"LIMIT {cw._REGISTER_CANDIDATES}" in str(statement)
            return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: [row] * found))

    seen = {}
    assert cw._register_items(_DB(), USER, True, None, seen) == [] and seen == {"capped": capped}
