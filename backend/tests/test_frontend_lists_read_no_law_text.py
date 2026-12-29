"""The routes the pages call name laws without reading their text, and the paged lists answer (B209)."""
from __future__ import annotations

import pathlib
import ast
import types
import uuid

import fastapi.dependencies.utils as fu
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

fu.ensure_multipart_is_installed = lambda: None

from api import chat, eu_law_comply, user_documents  # noqa: E402
from models.chat import Chat, Message  # noqa: E402
from models.compliance import ComplianceAnalysis, GapFinding  # noqa: E402
from models.eu_law import ClusterLaw, EULaw, LawCluster, LawRequirement  # noqa: E402
from models.user_document import UserDocument  # noqa: E402
from services.eu_law_search import EULawSearchService  # noqa: E402

_USER = types.SimpleNamespace(id=uuid.uuid4(), subscription_tier="blue", email="x")
_HEAVY = ("eu_laws.body_html", "eu_laws.body_txt")


def _db(*models):
    engine = create_engine("sqlite://")
    event.listen(engine, "connect", lambda c, _r: c.create_function(
        "regexp_count", 2, lambda s, p: None if s is None else len(s.split())))
    db = Session(engine)
    for model in models:
        name = model.__table__.name
        db.connection().exec_driver_sql(f"CREATE TABLE {name} ({', '.join(c.name for c in model.__table__.columns)})")
    db.sent = []
    event.listen(engine, "before_cursor_execute", lambda *a: db.sent.append(a[2]))
    return db


def _put(db, model, **values):
    db.connection().exec_driver_sql(
        f"INSERT INTO {model.__table__.name} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()))


def _text_read(sent):
    return [s for s in sent if not s.lower().startswith("select count(") and any(c in s for c in _HEAVY)]


@pytest.fixture()
def comply():
    db = _db(EULaw, LawCluster, ClusterLaw, LawRequirement, ComplianceAnalysis, GapFinding)
    _put(db, EULaw, id=1, celex="32016R0679", title="GDPR", doc_type="Regulation", date="2016-04-27",
         body_html="<p>all of it</p>", body_txt="all of it")
    _put(db, LawCluster, id=5, name="Data", priority_level=1)
    _put(db, ClusterLaw, cluster_id=5, law_id=1, relationship_type="primary")
    _put(db, LawRequirement, id=7, cluster_id=5, law_id=1, requirement_text="Keep records", criticality="critical")
    for i in (1, 2, 3):
        _put(db, ComplianceAnalysis, id=i, user_id=_USER.id.hex, cluster_id=5, status="completed",
             analysis_name=f"run {i}", created_at=f"2026-12-0{i} 00:00:00.000000")
    db.sent.clear()
    return db


def test_a_cluster_and_its_requirements_name_their_laws_without_the_text(comply):
    got = eu_law_comply.get_cluster_details(cluster_id=5, db=comply, current_user=_USER)
    assert got["laws"] == [{"id": 1, "celex": "32016R0679", "title": "GDPR", "date": "2016-04-27",
                            "relationship_type": "primary", "doc_type": "Regulation"}]
    rows = eu_law_comply.get_cluster_requirements(cluster_id=5, criticality=None, db=comply, current_user=_USER)
    assert [(r["law_title"], r["law_celex"]) for r in rows] == [("GDPR", "32016R0679")]
    assert not _text_read(comply.sent) and sum("eu_laws" in s for s in comply.sent) == 2


def test_the_analysis_history_answers_and_pages(comply):
    got = eu_law_comply.get_user_analysis_history(limit=2, offset=0, db=comply, current_user=_USER)
    assert (got["total_count"], [a["id"] for a in got["analyses"]]) == (3, [3, 2])
    got = eu_law_comply.get_user_analysis_history(limit=2, offset=2, db=comply, current_user=_USER)
    assert [a["id"] for a in got["analyses"]] == [1]


def test_a_law_search_reads_no_text(comply):
    service = EULawSearchService(comply)
    got = service.search(query="32016R0679", limit=20)
    assert [r.title for r in got.results] == ["GDPR"] and service.get_by_celex("32016R0679").date.year == 2016
    assert service.get_related_laws("32016R0679") == []
    assert not _text_read(comply.sent)


def test_the_citations_read_no_message_text(monkeypatch):
    db = _db(Chat, Message)
    chat_id = uuid.uuid4()
    _put(db, Chat, id=chat_id.hex)
    _put(db, Message, id=uuid.uuid4().hex, chat_id=chat_id.hex, role="assistant", content="long answer",
         citations='[{"celex": "32016R0679"}]')
    monkeypatch.setattr(chat, "SessionLocal", lambda: db)
    db.sent.clear()
    assert chat._get_chat_citations(str(chat_id)) == [{"celex": "32016R0679"}]
    assert not [s for s in db.sent if "chat_messages.content" in s]


def test_the_document_words_are_counted_without_reading_the_documents():
    db = _db(UserDocument)
    db.sent.clear()
    counted = db.query(user_documents.func.coalesce(user_documents.func.sum(
        user_documents.func.regexp_count(UserDocument.content, r"\S+")), 0)).scalar()
    assert counted == 0
    source = pathlib.Path(user_documents.__file__).read_text()
    stats = source[source.index("def get_document_stats"):source.index("# Export (DOCX / PDF)")]
    assert "sum(doc.word_count for doc in documents)" not in stats and "regexp_count" in stats


def test_no_list_is_put_in_order_after_it_is_cut():
    """stable() adds an ORDER BY, which SQLAlchemy refuses after LIMIT: every call answered 500."""
    api = pathlib.Path(__file__).resolve().parents[1] / "api"
    for path in api.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "stable" and node.args:
                cut = {c.func.attr for c in ast.walk(node.args[0])
                       if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)} & {"limit", "offset"}
                assert not cut, f"{path.name}:{node.lineno}"
