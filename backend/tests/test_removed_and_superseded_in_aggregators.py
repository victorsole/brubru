"""The four cross-body lists hide a row its source dropped (removed_at, migration 360) and a row another
replaces (superseded_by, 390), and list both, marked, with include_removed=true (28 Dec 2026).

The real routes over a throwaway local PostgreSQL: their SQL uses ANY(), casts and SQL functions no
stand-in runs. Skipped only where no PostgreSQL binaries exist."""
from __future__ import annotations

import glob
import os
import re
import shutil
import socket
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Column, MetaData, Table, create_engine, text
from sqlalchemy.orm import Session

from api.v2 import _removed_column

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def _bin(name: str):
    found = shutil.which(name)
    if found:
        return found
    hits = sorted(glob.glob(f"/usr/lib/postgresql/*/bin/{name}"))
    return hits[-1] if hits else None


def _function(migration: str, name: str) -> str:
    sql = (MIGRATIONS / migration).read_text()
    m = re.search(rf"CREATE OR REPLACE FUNCTION (?:public\.)?{name}\(.*?(\$\w*\$).*?\1[^;]*;", sql, re.S)
    assert m, name
    return m.group(0)


SCHEMA = """
CREATE TABLE economy_items (
    id bigint PRIMARY KEY, body_code text, item_type text, title text, summary text, public_url text,
    body_txt text, body_html text, document_date timestamptz, creation_date timestamptz, source_kind text,
    guid text, fetched_at timestamptz, detected_lang text, search_vector tsvector, news_kind text,
    tender_reference text, status text, deadline timestamptz, updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE economy_bodies (code text, name text);
CREATE TABLE brubru_change_log (table_name text, row_id text, changed_cols text[], touched_at timestamptz DEFAULT now());
CREATE TABLE ecb_reference_rates (currency text, rate numeric, rate_date date);
CREATE TABLE economy_feed_reads (body_code text, item_type text, scraped_at timestamptz);
CREATE TABLE news_id_alias (alias_id text, canonical_id text);
CREATE TABLE eu_news_items (
    id uuid PRIMARY KEY, institution text, item_type text, news_kind text, title text, summary text,
    source_url text, news_date date, created_at timestamptz, fetched_at timestamptz, updated_at timestamptz,
    body_txt text, body_html text);
CREATE TABLE public_consultations (
    id uuid, title text, short_title text, description text, consultation_type text, status text,
    dg_responsible text, policy_areas text[], start_date date, published_date date, end_date date,
    feedback_start_date date, feedback_end_date date, first_seen timestamp, last_updated timestamp,
    portal_url text, feedback_url text, feedback_count int, source_body text, objectives text,
    outcome_summary text, initiative_id text);
CREATE TABLE eu_calendar_events (
    id uuid, institution text, title text, description text, source_url text, agenda_url text,
    start_date date, start_time time, first_seen timestamp, last_updated timestamp, event_type text,
    venue text, status text);
"""

OLD = datetime(2026, 1, 10, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def engine():
    initdb, pg_ctl = _bin("initdb"), _bin("pg_ctl")
    if not (initdb and pg_ctl):
        pytest.skip("no PostgreSQL binaries here")
    root = tempfile.mkdtemp(prefix="pg")
    env = {**os.environ, "LC_ALL": "C"}
    data = os.path.join(root, "d")
    subprocess.run([initdb, "-D", data, "-A", "trust", "-U", "t", "--no-locale", "-E", "UTF8"],
                   check=True, capture_output=True, env=env)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    subprocess.run([pg_ctl, "-D", data, "-w", "-l", os.path.join(root, "log"),
                    "-o", f"-p {port} -k {root} -c listen_addresses=''", "start"],
                   check=True, capture_output=True, env=env)
    eng = create_engine(f"postgresql+psycopg2://t@/postgres?host={root}&port={port}")
    try:
        from models.funding_tenders import FtCallForProposals, FtCallForTenders
        from models.tender import Tender
        with eng.begin() as c:
            raw = c.connection.cursor()
            raw.execute(SCHEMA)
            raw.execute(_function("232_news_url_key_dedup_index.sql", "news_url_key"))
            raw.execute(_function("255_news_id_alias.sql", "news_url_key_exact"))
            raw.execute(_function("254_pin_news_kind.sql", "brubru_news_kind_of"))
            raw.execute(_function("303_eu_laws_change_signal_switch_restored.sql", "brubru_touch_if_changed"))
            raw.execute("CREATE TRIGGER t BEFORE UPDATE ON economy_items FOR EACH ROW EXECUTE FUNCTION "
                        "brubru_touch_if_changed('updated_at', 'fetched_at', 'creation_date')")
        bare = MetaData()                  # empty tables, names and types only; the models stay untouched
        for model in (Tender, FtCallForTenders, FtCallForProposals):
            Table(model.__tablename__, bare, *(Column(c.name, c.type) for c in model.__table__.columns))
        bare.create_all(eng)
        with eng.begin() as c:
            c.execute(text("CREATE TABLE ft_cascade_calls (id bigint, title text, description text, published_at "
                           "timestamptz, first_seen timestamptz, last_updated timestamptz, deadline timestamptz, "
                           "status text, indicative_budget numeric, budget_currency text, is_test boolean)"))
        yield eng
    finally:
        eng.dispose()
        subprocess.run([pg_ctl, "-D", data, "-m", "immediate", "stop"], capture_output=True, env=env)
        shutil.rmtree(root, ignore_errors=True)


def _add(db, id, body, item_type, title, *, url=None, removed=None, superseded=None):
    db.execute(text(
        "INSERT INTO economy_items (id, body_code, item_type, title, summary, public_url, body_txt, body_html, "
        "document_date, creation_date, fetched_at, updated_at, news_kind, status) VALUES (:id, :b, :t, :title, "
        "'s', :url, 'text', '<p>text</p>', :d, :d, :d, :d, :k, 'open')"),
        {"id": id, "b": body, "t": item_type, "title": title, "url": url or f"https://x.test/{id}", "d": OLD,
         "k": item_type if item_type == "news" else None})
    if removed:
        db.execute(text("UPDATE economy_items SET removed_at = :r, updated_at = :d WHERE id = :id"),
                   {"r": removed, "d": OLD, "id": id})
    if superseded:
        db.execute(text("UPDATE economy_items SET superseded_by = :s WHERE id = :id"), {"s": superseded, "id": id})


# (path, body, item_type, the public id an economy row carries there)
LISTS = {
    "news": ("/api/v2/news/all", "eea", "news", str),
    "events": ("/api/v2/events/all", "eea", "event", "e{}".format),
    "consultations": ("/api/v2/consultations/all", "eea", "consultation", "e{}".format),
    "opportunities": ("/api/v2/funding/opportunities", "eea", "tender", str),
}


@pytest.fixture()
def db(engine):
    with engine.begin() as c:
        c.execute(text("TRUNCATE economy_items, eu_news_items, ft_calls_for_tenders, ft_calls_for_proposals"))
        c.execute(text("ALTER TABLE economy_items DROP COLUMN IF EXISTS removed_at, DROP COLUMN IF EXISTS superseded_by"))
        cursor = c.connection.cursor()
        for name in ("360_economy_items_removed_at.sql", "390_economy_items_superseded_by.sql"):
            cursor.execute(re.sub(r"^(BEGIN|COMMIT);$", "", (MIGRATIONS / name).read_text(), flags=re.M))
    _removed_column.reset()
    _removed_column.reset_superseded()
    with Session(engine) as session:
        yield session
    _removed_column.reset()
    _removed_column.reset_superseded()


@pytest.fixture()
def client(db):
    from api.v1._deps import api_user_with_rate_limit
    from api.v2.consultations import router as consultations
    from api.v2.events import router as events
    from api.v2.funding import router as funding
    from api.v2.news import router as news
    from core.database import get_db
    app = FastAPI()
    for router in (news, events, consultations, funding):
        app.include_router(router, prefix="/api/v2")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[api_user_with_rate_limit] = lambda: SimpleNamespace(id=1, role="admin")
    return TestClient(app)


def _get(client, path, **params):
    r = client.get(path, params=params)
    assert r.status_code == 200, r.text
    return {str(i["id"]): i for i in r.json()["data"]}


@pytest.mark.parametrize("name", LISTS)
def test_both_marks_are_hidden_by_default_and_listed_and_flagged_on_request(client, db, name):
    path, body, item_type, pid = LISTS[name]
    _add(db, 1, body, item_type, "live")
    _add(db, 2, body, item_type, "gone", removed=datetime(2026, 12, 1, tzinfo=timezone.utc))
    _add(db, 3, body, item_type, "replaced", superseded=1)
    db.commit()
    assert set(_get(client, path, limit=50)) == {pid(1)}
    items = _get(client, path, limit=50, include_removed="true")
    assert set(items) == {pid(1), pid(2), pid(3)}
    assert items[pid(2)]["removed_date"].startswith("2026-12-01") and "superseded_by" not in items[pid(2)]
    assert str(items[pid(3)]["superseded_by"]) == pid(1) and "removed_date" not in items[pid(3)]
    assert "removed_date" not in items[pid(1)] and "superseded_by" not in items[pid(1)]


@pytest.mark.parametrize("name", LISTS)
def test_a_row_superseded_after_a_sync_is_in_the_next_window(client, db, name):
    path, body, item_type, pid = LISTS[name]
    _add(db, 1, body, item_type, "keeps")
    _add(db, 3, body, item_type, "to be replaced")
    db.commit()
    synced = db.execute(text("SELECT now()")).scalar()
    db.commit()
    assert _get(client, path, updated_from=synced.isoformat(), include_removed="true") == {}
    db.execute(text("UPDATE economy_items SET superseded_by = 1 WHERE id = 3"))
    db.commit()
    moved = _get(client, path, updated_from=synced.isoformat(), include_removed="true")
    assert set(moved) == {pid(3)} and str(moved[pid(3)]["superseded_by"]) == pid(1)
    assert _get(client, path, updated_from=synced.isoformat()) == {}
    assert _get(client, path, updated_to="2025-01-01", include_removed="true") == {}


@pytest.mark.parametrize("name", LISTS)
def test_the_lists_still_answer_before_migration_390(client, db, name):
    path, body, item_type, pid = LISTS[name]
    _add(db, 1, body, item_type, "live")
    _add(db, 2, body, item_type, "gone", removed=datetime(2026, 12, 1, tzinfo=timezone.utc))
    db.execute(text("ALTER TABLE economy_items DROP COLUMN superseded_by"))
    db.commit()
    assert set(_get(client, path)) == {pid(1)}
    assert set(_get(client, path, include_removed="true")) == {pid(1), pid(2)}


def test_a_removed_agency_row_does_not_take_its_institutional_twin_out_of_the_news(client, db):
    url = "https://www.eea.europa.eu/en/newsroom/story"
    twin = "11111111-1111-1111-1111-111111111111"
    db.execute(text("INSERT INTO eu_news_items (id, institution, item_type, news_kind, title, source_url, "
                    "news_date, created_at, updated_at, body_txt) VALUES (:id, 'EEA', 'news', 'news', 'twin', "
                    ":url, '2026-01-10', :d, :d, 'text')"), {"id": twin, "url": url, "d": OLD})
    _add(db, 1, "eea", "news", "agency copy", url=url)
    db.commit()
    from api.v2.news import _INSTITUTIONAL_NEWS
    if "EEA" not in _INSTITUTIONAL_NEWS.values():
        inst = next(iter(_INSTITUTIONAL_NEWS.values()))
        db.execute(text("UPDATE eu_news_items SET institution = :i"), {"i": inst})
        db.commit()
    assert set(_get(client, "/api/v2/news/all")) == {"1"}          # held in both: the agency row
    db.execute(text("UPDATE economy_items SET removed_at = now()"))
    db.commit()
    assert set(_get(client, "/api/v2/news/all")) == {twin}         # gone: the twin answers
    assert client.get(f"/api/v2/news/{twin}").status_code == 200
    assert client.get("/api/v2/news/1").json()["removed_date"]     # by id it still answers, marked


def test_a_replaced_event_at_its_replacements_address_hides_neither(client, db):
    _add(db, 1, "eea", "event", "new", url="https://x.test/same")
    _add(db, 3, "eea", "event", "old", url="https://x.test/same", superseded=1)
    db.commit()
    assert set(_get(client, "/api/v2/events/all")) == {"e1"}
    assert set(_get(client, "/api/v2/events/all", include_removed="true")) == {"e1", "e3"}
    assert client.get("/api/v2/events/e3").json()["superseded_by"] == "e1"
    assert client.get("/api/v2/consultations/e3").status_code == 404


def test_the_body_list_says_what_replaced_an_item(client, db):
    from api.v2.economy_endpoints import _list_items
    _add(db, 1, "eea", "news", "new")
    _add(db, 3, "eea", "news", "old", superseded=1)
    db.commit()
    items, total = _list_items(db, "eea", "news", None, None, None, "recent", 1, 20, include_removed=True)[:2]
    assert {i.id: i.superseded_by for i in items} == {1: None, 3: 1} and total == 2


@pytest.mark.parametrize("portal_table,key,value,item_type,page", [
    ("ft_calls_for_tenders", "tender_reference", "EC-X-2026-OP-0001-CN", "tender", "tender-details"),
    ("ft_calls_for_proposals", "topic_id", "HORIZON-X-2026-01", "grant", "topic-details"),
])
def test_same_as_never_points_at_a_removed_or_replaced_agency_copy(client, db, monkeypatch, portal_table, key,
                                                                    value, item_type, page):
    from api.v2.funding import opportunities
    monkeypatch.setattr(opportunities, "_item_routes",
                        lambda app: {("eea", item_type): "/api/v2/eea/list/{item_id}"})
    db.execute(text(f"INSERT INTO {portal_table} (id, {key}, title, description, status, published_at, "
                    "first_seen_at, content_updated_at, is_test, source_url) VALUES ('22222222-2222-2222-2222-222222222222', "
                    ":v, 'portal call', 'text', 'open', :d, :d, :d, false, 'https://x.test/portal')"), {"v": value, "d": OLD})
    url = f"https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/opportunities/{page}/{value}"
    for id_, marks in ((1, {}), (2, {"removed": datetime(2026, 12, 1, tzinfo=timezone.utc)}), (3, {"superseded": 1})):
        _add(db, id_, "eea", item_type, "agency copy", url=url, **marks)
    db.commit()
    for params in ({}, {"include_removed": "true"}):
        portal = [i for i in client.get("/api/v2/funding/opportunities", params=params).json()["data"]
                  if i["body_code"] == "ftportal"]
        assert len(portal) == 1
        assert [u.rsplit("/", 1)[1] for u in portal[0]["same_as"]] == ["1"]          # the live copy only
