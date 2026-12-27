"""Communications and staff working documents from Cellar into the register table."""
from __future__ import annotations

import uuid
from datetime import date, datetime

import pytest
from sqlalchemy import JSON, create_engine
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from models.commission_document import CommissionDocument
from scripts import sync_register_documents_cellar as sync
from services.sync import cellar_union as cu


@compiles(PG_UUID, "sqlite")
def _uuid_on_sqlite(element, compiler, **kw):
    return "CHAR(32)"


@pytest.fixture
def factory(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    monkeypatch.setattr(CommissionDocument.__table__.c.languages, "type", JSON())
    engine = create_engine("sqlite://")
    CommissionDocument.__table__.create(engine)
    make = sessionmaker(bind=engine)
    with make() as s:
        now = datetime(2026, 12, 1)
        s.add_all([
            CommissionDocument(id=uuid.uuid4(), reference="x-held", title="t", doc_type="COM",
                               celex="52026DC0001", first_seen=now, last_updated=now),
            CommissionDocument(id=uuid.uuid4(), reference="SWD(2026) 2", title="t", doc_type="SWD",
                               first_seen=now, last_updated=now)])
        s.commit()
    return make


def _cellar(query: str) -> list[dict]:
    if '"2026-11-01"' not in query:
        return []
    day = "2026-11-10"
    return [{"celex": "52026DC0001", "date": day, "title": "held by CELEX"},
            {"celex": "52026SC0002", "date": day, "title": "held by number"},
            {"celex": "52026DC0596", "date": day, "title": "A  Communication"},
            {"celex": "52026SC0003", "date": day},
            {"celex": "52026SC0004(01)", "date": day, "title": "Opinion of the Regulatory Scrutiny Board"},
            {"celex": "52026DC0596R(01)", "date": day, "title": "COMMUNICATION corrigendum"},
            {"celex": "52026SC0005(01)", "date": day, "title": "COMMISSION STAFF WORKING DOCUMENT more"}]


def _run(factory, apply):
    return sync.run(factory, start=date(2026, 11, 1), end=date(2026, 11, 30), apply=apply, ask=_cellar)


def test_dry_run_counts_and_writes_nothing(factory, caplog):
    with caplog.at_level("INFO"):
        assert _run(factory, False) == 0
    assert "insert=2 {'DC': 1, 'SC': 1} held under the number only=1 no English title=1 corrigenda and other suffixed CELEX left out=2" in caplog.text
    assert "2026-11 insert {'DC': 1, 'SC': 1}" in caplog.text
    with factory() as s:
        assert s.query(CommissionDocument).count() == 2


def test_apply_inserts_once_with_the_stated_day(factory):
    _run(factory, True)
    _run(factory, True)
    with factory() as s:
        row = s.query(CommissionDocument).filter(CommissionDocument.celex == "52026DC0596").one()
        assert (row.reference, row.doc_type, row.title) == ("COM(2026) 596", "COM", "A Communication")
        assert row.publication_date == datetime(2026, 11, 10)
        assert s.query(CommissionDocument).count() == 4
        assert s.query(CommissionDocument).filter(CommissionDocument.reference == "SWD(2026) 5(01)").count() == 1


def test_an_empty_source_fails(factory):
    assert sync.run(factory, start=date(2019, 1, 1), end=date(2019, 1, 31), ask=_cellar) == 1


def _proposals(query: str) -> list[dict]:
    if '"2026-11-01"' not in query:
        return []
    day = "2026-11-10"
    return [{"celex": "52026PC0392", "date": day, "title": "Proposal held under its CELEX"},
            {"celex": "52026PC0393", "date": day, "title": "Proposal new"},
            {"celex": "52026PC0393R(01)", "date": day},
            {"celex": "52022PC0712(01)", "date": "2024-06-30", "title": "Proposal before July 2024"},
            {"celex": "52026JC0016", "date": day, "title": "Joint Communication"}]


def _hold_as_the_feed_did(factory, celex):
    with factory() as s:
        now = datetime(2026, 12, 1)
        s.add(CommissionDocument(id=uuid.uuid4(), reference=celex, title="t", doc_type="COM", celex=celex,
                                 first_seen=now, last_updated=now))
        s.commit()


def test_a_proposal_held_under_its_celex_is_never_inserted_twice(factory):
    _hold_as_the_feed_did(factory, "52026PC0392")
    for _ in range(2):
        sync.run(factory, start=date(2026, 11, 1), end=date(2026, 11, 30), apply=True, ask=_proposals)
    with factory() as s:
        rows = {r.celex: r for r in s.query(CommissionDocument).all() if r.celex}
        assert s.query(CommissionDocument).filter(CommissionDocument.celex == "52026PC0392").count() == 1
    assert rows["52026PC0393"].reference == "COM(2026) 393"
    assert rows["52026PC0393R(01)"].reference == "COM(2026) 393R(01)"
    assert rows["52026PC0393R(01)"].title == "CELEX:52026PC0393R(01)"
    assert rows["52026JC0016"].reference == "JOIN(2026) 16"
    assert "52022PC0712(01)" not in rows


def test_converting_the_old_references_then_reading_again_adds_nothing(factory):
    from scripts import convert_proposal_references as convert
    _hold_as_the_feed_did(factory, "52026PC0392")
    convert.run(factory)                                    # dry run
    with factory() as s:
        assert s.query(CommissionDocument).filter(CommissionDocument.reference == "52026PC0392").count() == 1
    convert.run(factory, apply=True)
    sync.run(factory, start=date(2026, 11, 1), end=date(2026, 11, 30), apply=True, ask=_proposals)
    with factory() as s:
        row = s.query(CommissionDocument).filter(CommissionDocument.celex == "52026PC0392").one()
        assert row.reference == "COM(2026) 392"
        from core.identifiers import resolve_row
        for key in ("52026PC0392", "COM(2026) 392", str(row.id)):
            assert resolve_row(s, CommissionDocument, key, natural_keys=("reference", "celex")).id == row.id


def test_the_feed_no_longer_reads_proposals():
    import asyncio
    from services.scrapers.commission_doc_sync_service import CommissionDocSyncService

    asked = []

    class Client:
        async def get_latest_with_fallback(self, doc_type, days):
            asked.append(doc_type.value)
            return []

    service = CommissionDocSyncService(db=object())
    service.client = Client()
    asyncio.run(service.sync_all(days=7))
    assert asked == ["OJ", "SWD"]
