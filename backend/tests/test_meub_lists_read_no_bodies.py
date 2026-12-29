"""The My EU Bubble lists must not read document bodies from the database (B199: egress).

Each test runs the real route on sqlite and reads the SQL it sent: a body column selected by the list, or
fetched afterwards row by row, fails it."""
from __future__ import annotations

import asyncio
import re
import types

import fastapi.dependencies.utils as fu
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

fu.ensure_multipart_is_installed = lambda: None

from api import commission_documents, council_watch, eu_news, mep_amendments, mep_watch, texts_adopted  # noqa: E402
from models.commission_document import CommissionDocument  # noqa: E402
from models.eu_news_item import EuNewsItem  # noqa: E402
from models.mep_amendment import AmendmentDocument  # noqa: E402
from models.text_adopted import TextAdopted  # noqa: E402

_USER = types.SimpleNamespace(id="u", subscription_tier="blue")


def _db():
    engine = create_engine("sqlite://")
    sent: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *a: sent.append(a[2]))
    return engine, Session(engine), sent


def _table(db, model):
    name = model.__table__.name
    db.connection().exec_driver_sql(f"CREATE TABLE {name} ({', '.join(c.name for c in model.__table__.columns)})")


def _bodies_read(sent, table, columns):
    """The statements that read a body column, counts aside (a count sends no row's text)."""
    return [s for s in sent if not s.lstrip().upper().startswith(("SELECT COUNT", "CREATE", "INSERT"))
            and any(re.search(rf"{table}\.{c}\b", s) for c in columns)]


def _commission(monkeypatch, db, lens):
    _table(db, CommissionDocument)
    monkeypatch.setattr(commission_documents, "commission_doc_enrichment", lambda _db: {})
    monkeypatch.setattr(commission_documents, "_interest_list", lambda _u: ["x"])
    monkeypatch.setattr(commission_documents, "committees_for_interests", lambda _i: {"ENVI"})
    monkeypatch.setattr(commission_documents, "tracked_anchors", lambda _db, _u: {})
    return commission_documents.get_items(
        doc_type=None, dg=None, search=None, date_from=None, date_to=None, sort_by="publication_date",
        sort_desc=True, limit=500, offset=0, my_interests=lens, my_files=False, current_user=_USER, db=db)


@pytest.mark.parametrize("lens", [False, True])
def test_the_commission_documents_list_reads_no_body(monkeypatch, lens):
    _, db, sent = _db()
    _commission(monkeypatch, db, lens)
    listed = [s for s in sent if "FROM commission_documents" in s and not s.startswith("SELECT count")]
    assert listed
    assert not _bodies_read(sent, "commission_documents", ["text_body", "body_html"])


def test_the_adopted_texts_list_reads_no_full_text(monkeypatch):
    _, db, sent = _db()
    _table(db, TextAdopted)
    texts_adopted.get_items(text_type=None, parliamentary_term=None, procedure_ref=None, search=None,
                            date_from=None, date_to=None, sort_by="adoption_date", sort_desc=True, limit=500,
                            offset=0, db=db)
    assert any("FROM texts_adopted" in s for s in sent)
    assert not _bodies_read(sent, "texts_adopted", ["full_text"])


def test_the_amendment_documents_list_reads_no_body(monkeypatch):
    _, db, sent = _db()
    _table(db, AmendmentDocument)
    asyncio.run(mep_amendments.list_documents(procedure_ref="2026/0001(COD)", current_user=_USER, db=db))
    assert any("FROM amendment_documents" in s for s in sent)
    assert not _bodies_read(sent, "amendment_documents", ["text_body", "body_html"])


def test_the_news_feed_and_the_council_outcomes_read_no_body(monkeypatch):
    _, db, sent = _db()
    _table(db, EuNewsItem)
    council_watch._outcome_items(db, _USER, False, None)
    eu_news.list_news(my_interests=False, my_files=False, institution=None, commission_dg=None, item_type=None,
                      search=None, limit=60, offset=0, current_user=None, db=db)
    assert sum("FROM eu_news_items" in s for s in sent) >= 2
    assert not _bodies_read(sent, "eu_news_items", ["body_txt", "body_html"])


def test_the_mep_ranking_reads_no_question_text(monkeypatch):
    _, db, sent = _db()
    _table(db, mep_watch.ParliamentaryQuestion)
    monkeypatch.setattr(mep_watch, "_require_yellow", lambda _u: None)
    mep_watch.list_meps(my_interests=False, search=None, limit=40, db=db, user=_USER)
    assert any("FROM parliamentary_questions" in s for s in sent)
    assert not _bodies_read(sent, "parliamentary_questions", ["text_question", "text_answer"])


@pytest.mark.parametrize("lens", [False, True])
def test_the_council_register_reads_text_only_under_the_interest_filter_and_only_what_it_reads(monkeypatch, lens):
    sent = []

    class _Rows:
        def mappings(self):
            return self

        def all(self):
            return []

    class _Capture:
        def execute(self, sql, params=None):
            sent.append(str(sql))
            return _Rows()

    monkeypatch.setattr(council_watch, "_pi", lambda _u: ({"TTE"}, {"digital"}))
    council_watch._register_items(_Capture(), _USER, lens, None)
    selected = sent[0].split("FROM")[0]
    if not lens:
        assert "html_content" not in selected
    else:
        assert council_watch._LENS_TEXT in selected
        assert "CASE WHEN length(html_content) < 15000 THEN html_content ELSE left(html_content, 3000) END" in selected


def test_a_long_document_cut_to_its_head_does_not_pass_the_short_document_rule(monkeypatch):
    head = "digital cyber energy"
    rows = [{"external_id": i, "title": "Agenda", "url": "u", "published_date": None, "meeting_date": None,
             "summary": "", "html_content": head, "short": short} for i, short in (("long", False), ("short", True))]

    class _Rows:
        def mappings(self):
            return self

        def all(self):
            return rows

    monkeypatch.setattr(council_watch, "_pi", lambda _u: (set(), {"digital", "cyber", "energy"}))
    got = council_watch._register_items(types.SimpleNamespace(execute=lambda *a, **k: _Rows()), _USER, True, None)
    assert [g["reference"] for g in got] == ["short"]
