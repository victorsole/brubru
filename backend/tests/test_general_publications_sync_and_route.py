"""/general-publications: the Cellar writer and the route, run against a real (SQLite) table."""
from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from api.v1 import general_publications as v1
from api.v2.general_publications import general_publications as v2
from models.general_publication import EuGeneralPublication
from scripts import sync_general_publications as sync
from services.sync import cellar_union as cu


@compiles(PG_UUID, "sqlite")
def _uuid_on_sqlite(element, compiler, **kw):
    return "CHAR(32)"


T0 = datetime(2026, 6, 5, 10, 0, tzinfo=timezone.utc)


@pytest.fixture
def factory():
    engine = create_engine("sqlite://")
    EuGeneralPublication.__table__.create(engine)
    with engine.begin() as c:          # migration 350
        c.execute(text("ALTER TABLE eu_general_publications ADD COLUMN last_updated TIMESTAMP"))
        c.execute(text("ALTER TABLE eu_general_publications ADD COLUMN scraped_at TIMESTAMP"))
    return sessionmaker(bind=engine)


def _held(factory, pid, title="Old title", day=date(2026, 11, 2), body="PDF text " * 100, changed=T0):
    with factory() as s:
        row = EuGeneralPublication(id=uuid.uuid4(), publication_id=pid, title=title, publication_date=day,
                                   body_txt=body, cellar_uri=f"http://publications.europa.eu/resource/cellar/{pid}",
                                   first_seen=T0, fetched_at=T0)
        s.add(row)
        s.flush()
        if "last_updated" in {c["name"] for c in inspect(s.connection()).get_columns("eu_general_publications")}:
            s.execute(text("UPDATE eu_general_publications SET last_updated = :c WHERE publication_id = :p"),
                      {"c": changed.strftime("%Y-%m-%d %H:%M:%S.000000"), "p": pid})
        s.commit()
        return str(row.id)


def _cellar(*works):
    """A fake Cellar: each call returns the next answer, cycling, to imitate replicas. It answers the
    date read (?d) and the title read (?t) with their own columns."""
    def binding(pid, value, var):
        return {"w": f"http://publications.europa.eu/resource/cellar/{pid}", var: value}
    calls = {"n": 0}

    def ask(query):
        var = "t" if "LANG(?t)" in query else "d"
        full = [binding(pid, title if var == "t" else day, var) for pid, title, day in works]
        calls["n"] += 1
        return full[:-1] if calls["n"] % 3 == 1 else full
    return ask


def _run(factory, ask, apply):
    return sync.run(factory, start=date(2026, 11, 1), end=date(2026, 11, 30), modified_since=None,
                    apply=apply, ask=ask)


def test_union_of_short_and_full_answers(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    ask = _cellar(("a", "A", "2026-11-01"), ("b", "B", "2026-11-02"))
    assert {r["publication_id"] for r in sync.gp.fetch_window(date(2026, 11, 1), date(2026, 11, 30), ask=ask)} == {"a", "b"}


def test_dry_run_writes_nothing(factory, monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    assert _run(factory, _cellar(("new", "New one", "2026-11-03"), ("x", "X", "2026-11-04")), apply=False) == 0
    with factory() as s:
        assert s.query(EuGeneralPublication).count() == 0


def test_apply_adds_corrects_and_keeps_the_body(factory, monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    _held(factory, "old")
    _held(factory, "gone", title="Not returned by Cellar")
    ask = _cellar(("old", "Corrected title", "2026-11-02"), ("new", "New one", "2026-11-03"))
    assert _run(factory, ask, apply=True) == 0
    with factory() as s:
        rows = {r.publication_id: r for r in s.query(EuGeneralPublication).all()}
    assert set(rows) == {"old", "gone", "new"}                 # nothing removed
    assert rows["old"].title == "Corrected title"
    assert rows["old"].body_txt.startswith("PDF text")          # body untouched
    assert rows["new"].publication_date == date(2026, 11, 3)    # the calendar day Cellar gave
    assert rows["new"].public_url.endswith("/new")


def test_empty_source_fails(factory, monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    assert _run(factory, lambda q: [], apply=True) == 1


def _request(path="/api/v2/general-publications", query=b""):
    return Request({"type": "http", "method": "GET", "path": path, "query_string": query,
                    "headers": [], "scheme": "http", "server": ("testserver", 80)})


def _list(db, **kw):
    args = dict(request=_request(), q=None, published_from=None, published_to=None, created_from=None,
                created_to=None, updated_from=None, updated_to=None, order=None, limit=25, page=1,
                user=None, db=db)
    args.update(kw)
    return asyncio.run(v2.list_general_publications(**args))


def test_list_window_order_and_updated_date(factory):
    _held(factory, "older", changed=T0)
    _held(factory, "newer", changed=T0 + timedelta(days=100), day=date(2026, 10, 1))
    with factory() as db:
        default = _list(db)
        assert [i.publication_id for i in default.data] == ["older", "newer"]   # publication date, newest first
        assert all(i.updated_date for i in default.data)
        asc = _list(db, order="updated_asc")
        assert [i.publication_id for i in asc.data] == ["older", "newer"]
        desc = _list(db, order="updated_desc")
        assert [i.publication_id for i in desc.data] == ["newer", "older"]
        window = _list(db, updated_from=T0 + timedelta(days=1))
        assert [i.publication_id for i in window.data] == ["newer"] and window.total == 1


def test_item_by_id_by_publication_id_and_missing(factory):
    pid = str(uuid.uuid4())
    row_id = _held(factory, pid)
    with factory() as db:
        for key in (row_id, pid):
            got = asyncio.run(v1.get_general_publication(item_id=key, user=None, db=db))
            assert got.id == row_id
        with pytest.raises(HTTPException) as err:
            asyncio.run(v1.get_general_publication(item_id="not-a-uuid", user=None, db=db))
        assert err.value.status_code == 404


def test_routes_and_writer_work_before_migration_350(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    engine = create_engine("sqlite://")
    EuGeneralPublication.__table__.create(engine)     # no last_updated, no scraped_at
    factory = sessionmaker(bind=engine)
    row_id = _held(factory, "old")
    assert _run(factory, _cellar(("old", "Corrected", "2026-11-02"), ("new", "N", "2026-11-03")), apply=True) == 0
    with factory() as db:
        out = _list(db, order="updated_asc")
        assert out.total == 2 and all(i.updated_date is None for i in out.data)
        assert _list(db, updated_from=T0 - timedelta(days=1), updated_to=T0 + timedelta(hours=1)).total == 1
        assert asyncio.run(v1.get_general_publication(item_id=row_id, user=None, db=db)).title == "Corrected"


def test_the_date_is_the_smallest_read_ungrouped_and_the_english_title_wins():
    asked = []
    w = "http://publications.europa.eu/resource/cellar/x1"

    def ask(query):
        asked.append(query)
        if "LANG(?t)" in query:
            return [{"w": w, "t": "A titre", "l": "bg"}, {"w": w, "t": "C title", "l": "en"},
                    {"w": w, "t": "B title", "l": "en"}]
        return [{"w": w, "d": "2026-10-20"}, {"w": w, "d": "1996-03-01"},
                {"w": "http://publications.europa.eu/resource/cellar/untitled", "d": "2026-10-01"}]

    [row] = sync.gp.fetch_window(date(2026, 10, 1), date(2026, 10, 31), ask=ask)
    assert row["publication_date"] == date(1996, 3, 1) and row["title"] == "B title"
    assert all("GROUP BY" not in q for q in asked)


def test_a_work_missing_from_the_date_read_is_not_written_dateless():
    def ask(query):
        if "LANG(?t)" in query:
            return [{"w": "http://publications.europa.eu/resource/cellar/x2", "t": "Title"}]
        return []

    assert sync.gp.fetch_window(date(2026, 10, 1), date(2026, 10, 31), ask=ask) == []


def test_a_work_whose_english_title_is_tagged_otherwise_is_still_read():
    assert sync.gp._best_title([("fr", "Study : executive summary")]) == "Study : executive summary"
    assert sync.gp._best_title([("fr", "A"), ("mul", "B")]) == "B"
