"""Delegated acts: the Cellar check and parent fill, and the list route's sync window."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import JSON, create_engine
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from api.v1 import w4_endpoints as v1
from models.w4_entities import SecondaryAct
from scripts import sync_secondary_acts_cellar as sync
from services.sync import cellar_union as cu


@compiles(PG_UUID, "sqlite")
def _uuid_on_sqlite(element, compiler, **kw):
    return "CHAR(32)"


@compiles(JSONB, "sqlite")
def _jsonb_on_sqlite(element, compiler, **kw):
    return "JSON"


T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


@pytest.fixture
def factory(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    # SQLite has no arrays: store the one array column as JSON for the life of the test.
    monkeypatch.setattr(SecondaryAct.__table__.c.policy_areas, "type", JSON())
    engine = create_engine("sqlite://")
    SecondaryAct.__table__.create(engine)
    return sessionmaker(bind=engine)


def _act(factory, celex, act_type="delegated", parent=None, changed=T0, published=date(2026, 11, 5)):
    with factory() as s:
        s.add(SecondaryAct(id=uuid.uuid4(), act_type=act_type, reference=f"C(2026){celex[-4:]}", title=celex,
                           celex=celex, parent_celex=parent, publication_date=published,
                           status="published", first_seen=T0, last_updated=changed, source_url=f"https://webgate.ec.europa.eu/regdel/{celex}"))
        s.commit()


def _parents(factory):
    with factory() as s:
        return dict(s.query(SecondaryAct.celex, SecondaryAct.parent_celex).all())


def _cellar(query: str) -> list[dict]:
    res = "http://publications.europa.eu/resource/celex/"
    if "official-journal-act_date_publication" in query:
        return [{"celex": "32026R0001", "ref": "C(2026)1"}, {"celex": "32026R0002", "ref": "C(2026)2"},
                {"celex": "32026R0003", "ref": "C(2026)3"}, {"celex": "32026D0009", "ref": "ST 1/26"},
                {"celex": "32014R0044R(03)", "ref": ""}]
    if "based_on_resource_legal" in query:
        return [{"s": res + "32026R0001", "base": "32018R0858"},
                {"s": res + "32026R0002", "base": "32018R0001"}, {"s": res + "32026R0002", "base": "32019R0002"},
                {"s": res + "32026R0003", "base": "32099R9999"}]
    return [{"s": res + "32018R0858"}]        # the only basic act that resolves by its own address


def _run(factory, apply):
    return sync.run(factory, types=["delegated"], start=date(2026, 11, 1), end=date(2026, 11, 30),
                    all_parents=False, apply=apply, ask=_cellar)


def test_dry_run_writes_nothing(factory):
    for c in ("32026R0001", "32026R0002", "32026R0003"):
        _act(factory, c)
    assert _run(factory, apply=False) == 0
    assert set(_parents(factory).values()) == {None}


def test_fills_only_one_resolvable_parent_and_never_overwrites(factory, caplog):
    _act(factory, "32026R0001")
    _act(factory, "32026R0002")                          # two basic acts: left alone
    _act(factory, "32026R0003")                          # basic act that does not resolve: left alone
    _act(factory, "32026R0004", parent="32010R0001")     # already filled
    with caplog.at_level("INFO"):
        assert _run(factory, apply=True) == 0
    assert _parents(factory) == {"32026R0001": "32018R0858", "32026R0002": None, "32026R0003": None,
                                 "32026R0004": "32010R0001"}
    assert "missing 32026D0009 Council" in caplog.text    # reported, not inserted
    assert "corrigenda 1" in caplog.text


def test_no_published_act_is_a_failure(factory):
    assert sync.run(factory, types=["delegated"], start=date(2026, 11, 1), end=date(2026, 11, 2),
                    all_parents=False, apply=False, ask=lambda q: []) == 1


def test_list_window_and_order(factory):
    _act(factory, "32026R0001", changed=T0, published=date(2026, 11, 20))
    _act(factory, "32026R0002", changed=T0 + timedelta(days=60), published=date(2026, 11, 1))
    with factory() as db:
        def go(**kw):
            args = dict(parent_celex=None, proposing_dg=None, status=None, q=None, celex=None,
                        published_from=None, published_to=None, updated_from=None, limit=50, page=1)
            args.update(kw)
            return v1._list_secondary_acts(db, "delegated", **args)
        assert [i.celex for i in go().data] == ["32026R0001", "32026R0002"]
        assert [i.celex for i in go(order="updated_desc").data] == ["32026R0002", "32026R0001"]
        assert [i.celex for i in go(updated_from=T0 + timedelta(days=1)).data] == ["32026R0002"]
        assert go(created_to=T0 - timedelta(days=1)).total == 0
        assert all(i.updated_date for i in go().data)


def test_implementing_route_takes_the_same_window(factory):
    import asyncio

    from api.v2.legislative import secondary_acts as v2

    _act(factory, "32026R0005", act_type="implementing", changed=T0 + timedelta(days=60))
    _act(factory, "32026R0006", act_type="implementing")
    with factory() as db:
        out = asyncio.run(v2.list_implementing_acts(
            request=None, parent_celex=None, celex=None, proposing_dg=None, status=None, q=None,
            published_from=None, published_to=None, updated_from=T0 + timedelta(days=1), updated_to=None,
            created_from=None, created_to=None, order="updated_asc", limit=50, page=1,
            body_threshold=200, include_body=True, user=None, db=db))
    assert [i.celex for i in out.data] == ["32026R0005"]
    assert "Not here: implementing acts of the Council" in v2.implementing_router.routes[0].description


def _decisions(query: str) -> list[dict]:
    if "?published WHERE" in query:
        return [{"celex": "32026D2001", "title": "Commission Implementing Decision (EU) 2026/2001",
                 "adopted": "2026-11-02", "published": "2026-11-05"}]
    if "SAMPLE(?ms)" in query:
        if '"2026-11-01"' not in query:
            return []
        return [{"celex": "32026D2001", "ref": "C(2026)07001 final"},   # new Commission decision
                {"celex": "32026D2002", "ref": "C(2026)7002"},          # held under its number, no CELEX yet
                {"celex": "32026D2003", "ref": "ST 1234 2026"},         # Council: never inserted
                {"celex": "32026R2004", "ref": "C(2026)7004"}]          # a regulation: not this gap
    return []


def test_only_new_commission_implementing_decisions_are_inserted(factory, caplog):
    with factory() as s:
        s.add(SecondaryAct(act_type="implementing", reference="C(2026)7002", title="t", status="adopted",
                           source_url="https://example.invalid", id=uuid.uuid4()))
        s.commit()

    def run(apply):
        return sync.run(factory, types=["implementing"], start=date(2026, 11, 1), end=date(2026, 11, 30),
                        all_parents=False, apply=apply, ask=_decisions)

    with caplog.at_level("INFO"):
        assert run(False) == 0
    assert "insert=1," in caplog.text and "{'2026-11': 1}" in caplog.text
    with factory() as s:
        assert s.query(SecondaryAct).count() == 1
    run(True)
    run(True)
    with factory() as s:
        row = s.query(SecondaryAct).filter(SecondaryAct.celex == "32026D2001").one()
        assert row.reference == "C(2026)7001" and row.adoption_date == date(2026, 11, 2)
        assert s.query(SecondaryAct).count() == 2


def test_a_council_implementing_act_is_never_inserted(factory):
    missing = [{"celex": "32026D3001", "ref": "ST(2026)5810"},      # Council document number
               {"celex": "32026D3002", "ref": "ST 5810 2026 INIT"},
               {"celex": "32026D3003", "ref": ""},                  # no number at all
               {"celex": "32026D3004", "ref": "5810/26"},
               {"celex": "32026D3005", "ref": "C(2026)3005"}]
    assert [r["celex"] for r in sync.commission_decisions(missing, set())] == ["32026D3005"]

    def cellar(query: str) -> list[dict]:
        if "?published WHERE" in query:
            return [{"celex": m["celex"], "title": "Implementing Decision", "adopted": "2026-11-02",
                     "published": "2026-11-05"} for m in missing]
        if "SAMPLE(?ms)" in query and '"2026-11-01"' in query:
            return missing
        return []

    sync.run(factory, types=["implementing"], start=date(2026, 11, 1), end=date(2026, 11, 30),
             all_parents=False, apply=True, ask=cellar)
    with factory() as s:
        assert [r.celex for r in s.query(SecondaryAct).all()] == ["32026D3005"]
