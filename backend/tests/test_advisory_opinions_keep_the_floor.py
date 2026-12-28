"""/advisory-opinions lists only what the retention rule keeps (28 Dec 2026): until the purge ran it
served opinions from 1996, and three CoR rows carry the placeholder date 1003-03-03."""
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from api.v1 import advisory_opinions as ao
from api.v1._deps import api_user_with_rate_limit
from core.database import get_db
from models.opinion import EuCorOpinion, EuEescOpinion
from services.retention import FLOOR

for _type in (ARRAY, JSONB, TSVECTOR, UUID):
    compiles(_type, "sqlite")(lambda element, compiler, **kw: "TEXT")

DAYS = {1: "2026-05-01", 2: "2019-01-01", 3: "2018-12-31", 4: "1003-03-03"}


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    db = Session(engine)
    for model, code in ((EuEescOpinion, "eesc"), (EuCorOpinion, "cor")):
        cols = ", ".join("id INTEGER PRIMARY KEY" if c.name == "id" else f'"{c.name}"' for c in model.__table__.columns)
        db.connection().exec_driver_sql(f"CREATE TABLE {model.__tablename__} ({cols})")
        for n, day in DAYS.items():
            db.connection().exec_driver_sql(
                f"INSERT INTO {model.__tablename__} (id, celex, title, document_date) VALUES (?, ?, 'Opinion', ?)",
                (n, f"52000{code}{n}", day))
    db.commit()
    app = FastAPI()
    app.include_router(ao.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[api_user_with_rate_limit] = lambda: None
    return TestClient(app)


@pytest.mark.parametrize("code", ["eesc", "cor"])
def test_a_committees_list_starts_at_the_floor_and_an_id_still_opens(client, code):
    out = client.get(f"/advisory-opinions/{code}").json()
    assert out["total"] == 2 and [i["id"] for i in out["data"]] == [1, 2]
    assert client.get(f"/advisory-opinions/{code}?from=1900-01-01").json()["total"] == 2
    assert client.get(f"/advisory-opinions/{code}/4").status_code == 200


def test_the_joint_list_starts_at_the_floor(client):
    out = client.get("/advisory-opinions/all?include_body=true&from=1900-01-01").json()
    assert out["total"] == 4 and sorted(i["id"] for i in out["data"]) == [1, 1, 2, 2]


def test_the_texts_say_the_floors_year_and_that_corrigenda_are_listed():
    lists = [r for r in ao.router.routes if not r.path.endswith("{item_id}")]
    for route in lists:
        words = " ".join(route.description.split())
        assert f"since {FLOOR[:4]}" in words and "Corrigenda are listed here" in words, route.path
    for route in ao.router.routes:
        if route.path.endswith("{item_id}"):
            assert "\n\n404 with" in route.description


def test_the_year_in_the_texts_and_the_cut_are_the_retention_rules_own(monkeypatch):
    import importlib.util
    from services import retention
    monkeypatch.setattr(retention, "FLOOR", "2020-01-01")
    spec = importlib.util.spec_from_file_location("api.v1.floor_moved", ao.__file__)
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, mod)
    spec.loader.exec_module(mod)
    assert mod.SINCE.isoformat() == "2020-01-01"
    for route in mod.router.routes:
        if not route.path.endswith("{item_id}"):
            words = " ".join(route.description.split())
            assert "since 2020" in words and "2019" not in words.split("**Try it**")[0], route.path
