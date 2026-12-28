"""The bad-id contract of routes keyed on an act, a concept, a committee or a procedure (27 Dec 2026)."""
import pytest
from fastapi.testclient import TestClient

from api.v1._deps import api_user_with_rate_limit
from core.database import get_db
from main import app
from models.committee_work import CommitteeWorkItem
from services.api_clients.cellar_sparql_client import CellarSPARQLClient

L = "/api/v2/legislative/eur-lex/laws"


class _Query:
    def __init__(self, row):
        self.row = row

    def filter(self, *a):
        return self

    def outerjoin(self, *a):
        return self

    def order_by(self, *a):
        return self

    def first(self):
        return self.row

    def count(self):
        return 0

    def offset(self, *a):
        return self

    def limit(self, *a):
        return self

    def all(self):
        return []

    @property
    def column_descriptions(self):
        return [{"entity": CommitteeWorkItem}]


class _Db:
    """A database that holds nothing."""
    def query(self, *a):
        return _Query(None)

    def execute(self, *a, **k):
        class _R:
            def first(self):
                return None

            def mappings(self):
                return self

            def all(self):
                return []
        return _R()

    def rollback(self):
        pass


@pytest.fixture
def client(monkeypatch):
    asked = []

    async def select(self, query, cache_ttl=None):
        asked.append(query)
        if client.down:
            raise RuntimeError("Cellar is down")
        return []

    monkeypatch.setattr(CellarSPARQLClient, "_cached_select", select)
    app.dependency_overrides[api_user_with_rate_limit] = lambda: type("U", (), {"id": 1, "is_admin": False})()
    app.dependency_overrides[get_db] = lambda: _Db()
    client = TestClient(app, raise_server_exceptions=False)
    client.down, client.asked = False, asked
    yield client
    app.dependency_overrides.pop(api_user_with_rate_limit, None)
    app.dependency_overrides.pop(get_db, None)


ACT_ROUTES = [f"{L}/{{}}/{s}" for s in ("lifecycle", "views", "consolidated", "relationships", "languages",
                                          "cellar", "xref")]


@pytest.mark.parametrize("path", ACT_ROUTES + ["/api/v2/legislative/eurovoc/catalan/law/{}/concepts"])
def test_a_malformed_celex_is_422_before_any_upstream_call(client, path):
    r = client.get(path.format("NOT-AN-ID"))
    assert r.status_code == 422, r.text
    assert not client.asked


@pytest.mark.parametrize("path", ACT_ROUTES + ["/api/v2/legislative/eurovoc/catalan/law/{}/concepts"])
def test_an_unknown_celex_is_404(client, path):
    r = client.get(path.format("32099R9999"))
    assert r.status_code == 404, r.text


@pytest.mark.parametrize("path", ACT_ROUTES)
def test_cellar_being_down_is_503_never_an_answer(client, path):
    client.down = True
    r = client.get(path.format("32099R9999"))
    assert r.status_code == 503, r.text


@pytest.mark.parametrize("concept,status", [("abc", 422), ("3030> <x", 422), ("99999999", 404)])
def test_eurovoc_concept_ids(client, concept, status):
    r = client.get(f"/api/v2/legislative/eurovoc/concepts/{concept}/acts")
    assert r.status_code == status, r.text


def test_eurovoc_acts_when_cellar_is_down(client):
    client.down = True
    assert client.get("/api/v2/legislative/eurovoc/concepts/3030/acts").status_code == 503


@pytest.mark.parametrize("path,status", [
    ("/api/v2/parliament/committees/NOT-A-CODE/work-items", 422),
    ("/api/v2/parliament/committees/ZZZZ/work-items", 404),
    ("/api/v2/parliament/committees/LIBE/work-items", 200),
    ("/api/v2/parliament/webstreams/by-procedure/nonsense/transcript", 422),
    ("/api/v2/parliament/webstreams/by-procedure/2099/9999(COD)/transcript", 404),
])
def test_committees_and_procedures(client, path, status):
    r = client.get(path)
    assert r.status_code == status, r.text


def test_feedback_for_an_initiative_nobody_knows_is_404(client, monkeypatch):
    from services.api_clients import have_your_say_feedback_client as hys

    class _Hys:
        async def fetch_feedback(self, *a, **k):
            return []

        async def get_summary_counts(self, *a):
            return {"total": 0}

    monkeypatch.setattr(hys, "get_have_your_say_feedback_client", lambda: _Hys())
    r = client.get("/api/v2/commission/consultations/by-initiative/999999999/feedback")
    assert r.status_code == 404, r.text


def test_a_known_act_is_answered_without_an_in_force_claim_when_cellar_is_down(client, monkeypatch):
    from datetime import date, datetime
    from types import SimpleNamespace
    row = SimpleNamespace(celex="32016R0679", date=date(2016, 4, 27), created_at=datetime(2026, 1, 1),
                          updated_at=datetime(2026, 1, 1))
    app.dependency_overrides[get_db] = lambda: type("D", (_Db,), {"query": lambda self, *a: _Query(row)})()
    client.down = True
    r = client.get(f"{L}/32016r0679/lifecycle")
    assert r.status_code == 200, r.text
    assert r.json()["in_force"] is None and r.json()["celex"] == "32016R0679"
    assert client.get(f"{L}/32016R0679/consolidated").status_code == 503


def test_an_act_brubru_holds_and_cellar_does_not_yet_is_an_empty_list_with_a_note(client):
    from types import SimpleNamespace
    app.dependency_overrides[get_db] = lambda: type(
        "D", (_Db,), {"query": lambda self, *a: _Query(SimpleNamespace(celex="32026D2847R(01)"))})()
    r = client.get(f"{L}/32026D2847R(01)/relationships")
    assert r.status_code == 200, r.text
    assert r.json()["data"] == [] and r.json()["coverage_complete"] is False
    assert "no record" in r.json()["coverage_note"]


def test_a_no_from_cellar_is_asked_twice(client, monkeypatch):
    answers = [[], [{"work": "w"}]]

    async def select(self, query):
        return answers.pop(0)

    monkeypatch.undo()
    monkeypatch.setattr(CellarSPARQLClient, "select", select)
    import asyncio

    async def ask():
        async with CellarSPARQLClient(enable_cache=False) as c:
            return await c.celex_exists("32099R9999")

    assert asyncio.run(ask()) is True and not answers
