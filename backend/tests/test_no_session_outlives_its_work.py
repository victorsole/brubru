"""No database session stays open after the work that needed it (B221).

Production sessions sat idle in transaction for up to 26 minutes, each holding one of the
pooler's 15 clients. One test per way it happened: a process-wide object that kept its
session, a background task given the request's session, a session closed only on success,
and a transaction left open over minutes of model or transcription work.
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import inspect
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]


class _Session:
    """Counts what matters: was it closed."""

    made: list = []

    def __init__(self):
        self.closed = False
        _Session.made.append(self)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __getattr__(self, name):  # any query fails, as on a dead connection
        raise RuntimeError("database gone")


@pytest.fixture(autouse=True)
def _fresh():
    _Session.made = []


GETTERS = [("services.predictions." + m, "get_" + g) for m, g in (
    ("group_vote_predictor", "group_vote_predictor"), ("cohesion_analyzer", "cohesion_analyzer"),
    ("council_position_inferrer", "council_position_inferrer"),
    ("ml_timeline_predictor", "ml_timeline_predictor"), ("timeline_predictor", "timeline_predictor"),
    ("committee_predictor", "committee_predictor"), ("delegation_predictor", "delegation_predictor"),
    ("feature_extractor", "feature_extractor"), ("outcome_predictor", "outcome_predictor"))
] + [("services.matching.resolution_legislation_matcher", "get_resolution_matcher"),
     ("services.positions.position_aggregator", "get_position_aggregator")]


@pytest.mark.parametrize("module_name,getter", GETTERS)
def test_no_process_wide_object_keeps_a_session(monkeypatch, module_name, getter):
    module = importlib.import_module(module_name)
    monkeypatch.setattr(module, "SessionLocal", _Session)
    first, second = getattr(module, getter)(), getattr(module, getter)()
    assert first is not second
    first.db  # opens its own
    first.close()
    assert _Session.made[0].closed


@pytest.mark.parametrize("path", ["api/predictions.py", "api/v1/predictions.py"])
def test_every_route_closes_the_predictor_it_asks_for(path):
    tree = ast.parse((BACKEND / path).read_text())
    closed = {id(n.args[0]) for n in ast.walk(tree)
              if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "closing"}
    asked = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "id", "").startswith("get_")
             and getattr(n.func, "id", "").endswith(("_predictor", "_analyzer", "_inferrer"))]
    assert all(id(n) in closed for n in asked)
    # v1 now forecasts on the request's own session and asks for no predictor at all.
    assert bool(asked) == (path == "api/predictions.py")


def test_the_shared_tender_provider_closes_its_session_even_when_the_query_fails(monkeypatch):
    from services.ai import tender_context_provider as module

    monkeypatch.setattr(module, "SessionLocal", _Session)
    provider = module.TenderContextProvider()
    intent = provider.detect_tender_intent("help me with tenders")
    for _ in range(2):
        try:
            asyncio.run(provider.fetch_tender_context(intent))
        except RuntimeError:
            pass
    assert len(_Session.made) == 2 and all(s.closed for s in _Session.made)


def test_no_background_task_is_handed_the_request_session():
    offenders = []
    for path in (BACKEND / "api").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("add_task", "create_task"):
                given = [a for a in node.args[1:] if isinstance(a, ast.Name) and a.id == "db"]
                if given:
                    offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == []


def test_the_bulk_sync_task_opens_and_closes_its_own(monkeypatch):
    from api import mep_amendments as module

    from services.scrapers import bulk_amendment_sync_service

    class _Failing:  # no network: the sync fails at once
        def __init__(self, db):
            self.db = db

        async def sync_all(self, **kwargs):
            raise RuntimeError("source down")

    monkeypatch.setattr(bulk_amendment_sync_service, "BulkAmendmentSyncService", _Failing)
    monkeypatch.setattr(module, "SessionLocal", _Session)
    assert "db" not in inspect.signature(module._run_bulk_sync).parameters
    asyncio.run(module._run_bulk_sync(module.BulkSyncRequest()))
    assert len(_Session.made) == 1 and _Session.made[0].closed


def test_the_notification_task_has_its_own_session(monkeypatch):
    from services.rss import rss_processor as module

    seen = []

    class _Service:
        def __init__(self, db):
            seen.append(db)

        async def generate_rss_entry_notifications(self, entry_id):
            raise RuntimeError("boom")

    monkeypatch.setattr(module, "SessionLocal", _Session)
    monkeypatch.setattr(module, "NotificationService", _Service)
    with pytest.raises(RuntimeError):
        asyncio.run(module._notify_in_own_session("e1"))
    assert seen == _Session.made and seen[0].closed


def _unclosed_sessions() -> list:
    """`x = SessionLocal()` with no `x.close()` in a finally of the same function."""
    found = []
    files = [BACKEND / "main.py"] + [p for d in ("api", "services", "core") for p in (BACKEND / d).rglob("*.py")]
    for path in files:
        for fn in ast.walk(ast.parse(path.read_text())):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            own, todo = [], list(fn.body)
            while todo:
                node = todo.pop()
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    own.append(node)
                    todo += list(ast.iter_child_nodes(node))
            closed = {ast.unparse(stmt) for n in own if isinstance(n, ast.Try) for stmt in n.finalbody
                      for stmt in ast.walk(stmt) if isinstance(stmt, ast.Call)}
            for node in own:
                if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
                    made = ast.unparse(node.value)
                    name = ast.unparse(node.targets[0] if isinstance(node, ast.Assign) else node.target)
                    if ("SessionLocal()" in made or "next(get_db" in made) and not name.startswith("self."):
                        if f"{name}.close()" not in closed or "next(get_db" in made:
                            found.append(f"{path.relative_to(BACKEND)}:{node.lineno} {name}")
    return found


def test_every_session_opened_by_hand_is_closed_in_a_finally():
    assert _unclosed_sessions() == []


@pytest.mark.parametrize("module_name,function,before", [
    ("services.compliance.gap_analyzer", "GapAnalyzer.analyze_compliance", "process_document"),
    ("api.transcripts", "_run_transcription", "transcribe_meeting"),
])
def test_the_transaction_ends_before_the_long_work(module_name, function, before):
    target = importlib.import_module(module_name)
    for part in function.split("."):
        target = getattr(target, part)
    source = inspect.getsource(target)
    assert source.index("db.commit()") < source.index(before + "(")
