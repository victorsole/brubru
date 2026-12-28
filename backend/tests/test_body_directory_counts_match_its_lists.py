"""A body's directory counted removed and replaced rows the lists hide: /eige said 183 news and
the list served 173 (28 Dec 2026). The real route, over the real SQL."""
import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.v1._deps import api_user_with_rate_limit
from api.v2 import _removed_column
from core.database import get_db


@pytest.mark.parametrize("body", ["acer", "esm", "interoperable"])
def test_directory_leaves_out_removed_and_replaced_rows(body):
    router = importlib.import_module(f"api.v2.{body}").router
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with engine.begin() as c:
        c.execute(text("CREATE TABLE economy_bodies (code TEXT, acronym TEXT, name TEXT, mandate TEXT, website TEXT, folder TEXT)"))
        c.execute(text("CREATE TABLE economy_items (body_code TEXT, item_type TEXT, removed_at TEXT, superseded_by INT)"))
        c.execute(text(f"INSERT INTO economy_bodies VALUES ('{body}', 'A', 'Agency', NULL, 'https://x', '{body}')"))
        c.execute(text("INSERT INTO economy_items VALUES (:b,'news',NULL,NULL), (:b,'news','2026-12-01',NULL),"
                       " (:b,'news',NULL,7), (:b,'topic',NULL,NULL)"), {"b": body})
    session = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(router, prefix="/api/v2")
    app.dependency_overrides[get_db] = lambda: session()
    app.dependency_overrides[api_user_with_rate_limit] = lambda: None
    _removed_column.reset(True)
    _removed_column.reset_superseded(True)
    try:
        out = TestClient(app).get(f"/api/v2/{body}").json()
    finally:
        _removed_column.reset()
        _removed_column.reset_superseded()
    out = out[0] if isinstance(out, list) else out
    assert out["item_counts"] == {"news": 1, "topic": 1}


def test_the_interoperable_list_reads_live_rows_only():
    from api.v2 import interoperable
    seen = []

    class Db:
        def execute(self, stmt, params=None):
            seen.append(str(stmt))
            return type("R", (), {"scalar": lambda s: 0, "fetchall": lambda s: []})()

    _removed_column.reset(True)
    _removed_column.reset_superseded(True)
    try:
        interoperable._list(Db(), "news", q=None, since=None, until=None, order=next(iter(interoperable._ORDER_SQL)),
                            collection=None, page=1, limit=5)
    finally:
        _removed_column.reset()
        _removed_column.reset_superseded()
    assert len(seen) == 2 and all("removed_at IS NULL" in q and "superseded_by IS NULL" in q for q in seen)
