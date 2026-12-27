"""Legislative procedures held in oeil_procedures are served: route and job, on SQLite."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import JSON, create_engine, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from api.v1 import procedures as v1
from models.legislative_train import (
    CarriageSourceEnum as Source, CarriageStatusEnum, LegislativeCarriage, TextTypeEnum,
)
from scripts import sync_oeil_carriages_from_procedures as job

PAGE = "Procedure file page " * 20


@compiles(PG_UUID, "sqlite")
def _uuid_on_sqlite(element, compiler, **kw):
    return "CHAR(32)"


@compiles(JSONB, "sqlite")
def _jsonb_on_sqlite(element, compiler, **kw):
    return "JSON"


def _carriage(ref, source, file_id):
    now = datetime.now(timezone.utc)
    return LegislativeCarriage(
        id=uuid.uuid4(), file_id=file_id, title=file_id, oeil_procedure_ref=ref, source=source,
        current_status=CarriageStatusEnum.TABLED, text_type=TextTypeEnum.LEGISLATIVE,
        oeil_text_body=PAGE, first_seen=now, last_updated=now)


@pytest.fixture
def factory(monkeypatch):
    for col in LegislativeCarriage.__table__.columns:
        if col.type.__class__.__name__ == "ARRAY":
            monkeypatch.setattr(col, "type", JSON())
    engine = create_engine("sqlite://")
    LegislativeCarriage.__table__.create(engine)
    with engine.begin() as c:
        c.execute(text("CREATE TABLE oeil_procedures (procedure_ref TEXT, procedure_year INT, "
                       "procedure_type TEXT, title TEXT, oeil_status TEXT, key_events JSON, public_url TEXT, "
                       "served BOOLEAN, body_txt TEXT, body_html TEXT)"))
        for ref, served in (("2026/0001(COD)", 1), ("2026/0002(COD)", 1), ("2026/0003(COD)", 1),
                            ("2026/0005(CNS)", 0)):
            c.execute(text("INSERT INTO oeil_procedures VALUES (:r, 2026, :t, 'Title', 'Awaiting committee "
                           "decision', :k, 'https://example.invalid', :s, :b, '<p/>')"),
                      {"r": ref, "t": ref[-4:-1], "s": served, "b": PAGE,
                       "k": '[{"date": "2026-01-05", "event": "Legislative proposal published", '
                            '"reference": "COM(2026)0001"}]'})
    factory = sessionmaker(bind=engine)
    with factory() as s:
        s.add_all([_carriage("2026/0001(COD)", Source.OEIL_DIRECT, "direct"),
                   _carriage("2026/0001(COD)", Source.EURLEX, "eurlex-twin"),
                   _carriage("2026/0002(COD)", Source.LEGISLATIVE_TRAIN, "train-only"),
                   _carriage("2026/0099(COD)", Source.EURLEX, "not-in-oeil-procedures")])
        s.commit()
    return factory


def _served(factory, other=False):
    with factory() as s:
        out = asyncio.run(v1.list_procedures(
            request=None, q=None, reference=None, committee=None, rapporteur_mep_id=None, status=None,
            updated_from=None, updated_to=None, updated_end=None, include_other_sources=other,
            limit=50, page=1, user=None, db=s))
        return sorted(p.file_id for p in out.data)


def test_a_train_only_file_is_served_and_a_twin_is_not(factory):
    assert _served(factory) == ["direct", "train-only"]
    assert _served(factory, other=True) == ["direct", "eurlex-twin", "not-in-oeil-procedures", "train-only"]


def test_job_creates_only_the_missing_row_and_only_with_apply(factory, caplog):
    epod = lambda year: ({"2026/0001(COD)", "2026/0042(COD)", "2026/0043(RSP)", "2026/0001R(COD)"}, 4)
    with caplog.at_level("INFO"):
        assert job.run(factory, ep_years=(2026,), epod=epod) == 0
    assert "carriages to create=1 " in caplog.text and "1 labels held nowhere" in caplog.text
    assert _served(factory) == ["direct", "train-only"]
    job.run(factory, apply=True)
    assert _served(factory) == ["2026-0003-cod", "direct", "train-only"]
    caplog.clear()
    with caplog.at_level("INFO"):
        job.run(factory, apply=True)
    assert "carriages to create=0 " in caplog.text


def test_empty_ep_list_is_an_error(factory):
    with pytest.raises(RuntimeError):
        job.run(factory, ep_years=(2026,), epod=lambda year: (set(), None))


def _add(factory, ref, source, file_id, title=None, celex=None):
    with factory() as s:
        row = _carriage(ref, source, file_id)
        row.title, row.celex_numbers = title or file_id, celex
        s.add(row)
        s.commit()


def test_one_stand_in_per_procedure_the_train_row_and_never_a_corrigendum(factory):
    _add(factory, "2026/0003(COD)", Source.EURLEX, "eurlex-3")
    _add(factory, "2026/0003(COD)", Source.LEGISLATIVE_TRAIN, "train-3")
    _add(factory, "2026/0003(COD)", Source.EURLEX, "eurlex-3b")
    assert _served(factory) == ["direct", "train-3", "train-only"]


def test_a_corrigendum_never_stands_in(factory):
    _add(factory, "2026/0003(COD)", Source.EURLEX, "by-title", title="Corrigendum to the Regulation")
    _add(factory, "2026/0003(COD)", Source.EURLEX, "by-celex", celex=["32026R0001R(01)"])
    assert _served(factory) == ["direct", "train-only"]


def test_a_non_legislative_eurlex_act_is_never_served_by_default(factory):
    _add(factory, None, Source.EURLEX, "act-without-procedure", celex=["32026D0001"])
    _add(factory, "2026/0003(RSP)", Source.EURLEX, "resolution-act")
    assert _served(factory) == ["direct", "train-only"]
    assert {"act-without-procedure", "resolution-act"} <= set(_served(factory, other=True))
