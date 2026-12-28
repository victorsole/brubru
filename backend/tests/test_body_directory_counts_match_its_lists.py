"""A body's directory counted removed and replaced rows the lists hide: /eige said 183 news and
the list served 173 (28 Dec 2026). The real route, over the real SQL."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.v1._deps import api_user_with_rate_limit
from api.v2 import _removed_column
from api.v2.acer import router
from core.database import get_db


def test_directory_leaves_out_removed_and_replaced_rows():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with engine.begin() as c:
        c.execute(text("CREATE TABLE economy_bodies (code TEXT, acronym TEXT, name TEXT, mandate TEXT, website TEXT)"))
        c.execute(text("CREATE TABLE economy_items (body_code TEXT, item_type TEXT, removed_at TEXT, superseded_by INT)"))
        c.execute(text("INSERT INTO economy_bodies VALUES ('acer', 'ACER', 'Agency', NULL, NULL)"))
        c.execute(text("INSERT INTO economy_items VALUES ('acer','news',NULL,NULL), ('acer','news','2026-12-01',NULL),"
                       " ('acer','news',NULL,7), ('acer','topic',NULL,NULL)"))
    session = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(router, prefix="/api/v2")
    app.dependency_overrides[get_db] = lambda: session()
    app.dependency_overrides[api_user_with_rate_limit] = lambda: None
    _removed_column.reset(True)
    _removed_column.reset_superseded(True)
    try:
        (body,) = TestClient(app).get("/api/v2/acer").json()
    finally:
        _removed_column.reset()
        _removed_column.reset_superseded()
    assert body["item_counts"] == {"news": 1, "topic": 1}
