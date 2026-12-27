"""The RSB completeness check against a real (SQLite) table."""
from __future__ import annotations

import asyncio
import uuid
from datetime import date

import pytest
from sqlalchemy import JSON, create_engine
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from models.w4_entities import RSBOpinion
from scripts import check_rsb_opinions_cellar as check
from services.sync import cellar_union as cu


@compiles(PG_UUID, "sqlite")
def _uuid_on_sqlite(element, compiler, **kw):
    return "CHAR(32)"


@pytest.fixture
def factory(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    monkeypatch.setattr(RSBOpinion.__table__.c.policy_areas, "type", JSON())
    engine = create_engine("sqlite://")
    RSBOpinion.__table__.create(engine)
    with sessionmaker(bind=engine)() as s:
        s.add(RSBOpinion(id=uuid.uuid4(), opinion_reference="SEC(2026)309", title="t",
                         opinion_date=date(2022, 12, 1), source_url="https://example.invalid/309"))
        s.commit()
    return sessionmaker(bind=engine)


def _cellar(query: str) -> list[dict]:
    if '"2026-01-01"' not in query:
        return []
    return [{"w": "u1", "d": "2026-12-01", "ids": "celex:x|immc:SEC(2026)0309"},
            {"w": "u2", "d": "2026-06-24", "ids": "immc:SEC(2026)570"}]


def test_leading_zero_is_the_same_opinion_and_the_missing_one_is_named(factory, caplog):
    with caplog.at_level("INFO"):
        assert check.run(factory, years=[2026], ask=_cellar) == 0
    assert "held=1 missing=1" in caplog.text
    assert "missing SEC(2026)570" in caplog.text


def test_empty_source_fails_and_nothing_is_written(factory):
    assert check.run(factory, years=[2019], ask=_cellar) == 1
    with factory() as s:
        assert s.query(RSBOpinion).count() == 1


def test_route_takes_the_created_window_and_order(factory):
    from datetime import datetime
    from api.v1 import w4_endpoints as w4
    with factory() as s:
        s.add(RSBOpinion(id=uuid.uuid4(), opinion_reference="SEC(2026)780", title="u", opinion_date=date(2026, 3, 1),
                         source_url="https://example.invalid/780", first_seen=datetime(2026, 12, 20),
                         last_updated=datetime(2026, 12, 20)))
        s.query(RSBOpinion).filter(RSBOpinion.opinion_reference == "SEC(2026)309").update(
            {"first_seen": datetime(2026, 1, 1), "last_updated": datetime(2026, 1, 1)})
        s.commit()
        args = dict(request=None, target_dg=None, procedure_ref=None, verdict=None, opinion_type=None, q=None,
                    published_from=None, published_to=None, updated_from=None, updated_to=None,
                    limit=10, page=1, user=None, db=s)
        out = asyncio.run(w4.list_rsb_opinions(created_from=datetime(2026, 12, 1), created_to=None, order=None, **args))
        assert [o.opinion_reference for o in out.data] == ["SEC(2026)780"]
        out = asyncio.run(w4.list_rsb_opinions(created_from=None, created_to=None, order="updated_asc", **args))
        assert [o.opinion_reference for o in out.data] == ["SEC(2026)309", "SEC(2026)780"]
