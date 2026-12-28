"""B110 (28 Dec 2026): the search's `status` query parameter hid FastAPI's `status` module, so any
failure raised AttributeError in the error handler instead of answering with the error."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import tenderator
from core.database import get_db


class Refusing:
    def query(self, *a, **k):
        raise RuntimeError("database refused")


def test_a_failed_search_answers_with_its_own_error():
    app = FastAPI()
    app.include_router(tenderator.router)
    app.dependency_overrides[get_db] = lambda: Refusing()
    path = next(r.path for r in app.routes if getattr(r, "endpoint", None) is tenderator.search_tenders)
    got = TestClient(app, raise_server_exceptions=False).get(path, params={"status": "closed"})
    assert got.status_code == 500
    assert got.json() == {"detail": "Search failed: database refused"}
