"""/eesc/opinions and /cor/opinions read the Publications Office register (27 Dec 2026).

The real routes over a SQLite copy of the three tables they read.
"""
import importlib.util
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from api.v1._deps import api_user_with_rate_limit
from api.v2 import _removed_column
from core.database import get_db

OLD_ID = 489016


def _register(db, table, own):
    db.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, celex TEXT, title TEXT, {own} TEXT, "
                    "eurlex_url TEXT, document_date TEXT, created_at TEXT, updated_at TEXT, related_celex TEXT, "
                    "own_initiative BOOLEAN, body_text TEXT, body_html TEXT)"))


def _opinion(db, id_, celex, day, title="Opinion on housing", body=None, updated="2026-09-01 00:00:00"):
    db.execute(text("INSERT INTO eu_eesc_opinions VALUES (:i, :c, :t, NULL, :u, :d, '2026-01-01 00:00:00', :up, "
                    "NULL, 0, :b, NULL)"),
               {"i": id_, "c": celex, "t": title, "u": f"https://eur-lex.europa.eu/{celex}", "d": day,
                "b": body, "up": updated})


@pytest.fixture
def client(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    db = Session(engine)
    _register(db, "eu_eesc_opinions", "eesc_url")
    _register(db, "eu_cor_opinions", "cor_url")
    _opinion(db, 1, "52026AE0001", "2026-09-24", body="The Committee asks for affordable homes.")
    _opinion(db, 2, "52025IE0002", "2025-03-01", title="", updated="2026-12-01 00:00:00")
    _opinion(db, 3, "52018AE0003", "2018-05-01")                     # before 2019
    _opinion(db, 4, "52026AE0004R(01)", "2026-11-20")                # a corrigendum
    db.execute(text("CREATE TABLE economy_items (id INTEGER PRIMARY KEY, body_code TEXT, item_type TEXT, title TEXT, "
                    "summary TEXT, public_url TEXT, body_txt TEXT, body_html TEXT, document_date TEXT, "
                    "creation_date TEXT, source_kind TEXT, updated_at TEXT)"))
    db.execute(text("INSERT INTO economy_items VALUES (:i, 'eesc', 'opinion', 'Quality Jobs Act', NULL, "
                    "'https://www.eesc.europa.eu/x', 'Ongoing', NULL, NULL, '2026-12-21 00:00:00', 'html', NULL)"),
               {"i": OLD_ID})
    db.execute(text("CREATE TABLE economy_bodies (code TEXT, acronym TEXT, name TEXT, mandate TEXT, website TEXT)"))
    db.execute(text("INSERT INTO economy_bodies VALUES ('eesc', 'EESC', 'EESC', NULL, NULL)"))
    db.commit()
    for name in ("has_removed_at", "has_superseded_by"):          # sqlite has no information_schema
        monkeypatch.setattr(_removed_column, name, lambda db: False)
    from api.v2.eesc import router
    app = FastAPI()
    app.include_router(router, prefix="/api/v2")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[api_user_with_rate_limit] = lambda: None
    return TestClient(app)


def _list(client, query=""):
    r = client.get("/api/v2/eesc/opinions" + query)
    assert r.status_code == 200, r.text
    return r.json()


def test_the_list_is_the_register_since_2019_dated_without_corrigenda(client):
    got = _list(client)
    assert got["total"] == 2 and [i["id"] for i in got["data"]] == [1, 2]
    first, second = got["data"]
    assert first["document_date"].startswith("2026-09-24T00:00:00") and first["body_txt"] is None
    assert first["public_url"].endswith("52026AE0001") and first["updated_date"].startswith("2026-09-01")
    assert second["title"] == "CELEX 52025IE0002"
    assert _list(client, "?since=2010-01-01")["total"] == 2          # the floor holds


def test_filters_bodies_and_sync_order(client):
    assert [i["id"] for i in _list(client, "?q=affordable+housing")["data"]] == [1]
    assert _list(client, "?q=affordable+fisheries")["total"] == 0
    assert [i["id"] for i in _list(client, "?until=2025-12-31")["data"]] == [2]
    assert [i["id"] for i in _list(client, "?updated_from=2026-10-01")["data"]] == [2]
    assert [i["id"] for i in _list(client, "?order=updated_desc")["data"]] == [2, 1]
    assert _list(client, "?include_body=true")["data"][0]["body_txt"].startswith("The Committee")
    assert client.get("/api/v2/eesc/opinions?order=nonsense").status_code == 400


def test_an_item_by_register_id_and_by_the_id_given_before(client):
    new = client.get("/api/v2/eesc/opinions/1").json()
    assert new["celex"] == "52026AE0001" and new["body_txt"].startswith("The Committee")
    old = client.get(f"/api/v2/eesc/opinions/{OLD_ID}").json()
    assert old["title"] == "Quality Jobs Act" and old["public_url"] == "https://www.eesc.europa.eu/x"


def test_bad_ids_are_404_or_422_never_500(client):
    r = client.get("/api/v2/eesc/opinions/999")
    assert r.status_code == 404 and r.json()["detail"]["reason_code"] == "not_found"
    for bad in ("abc", "99999999999999999999", "-1"):
        assert client.get(f"/api/v2/eesc/opinions/{bad}").status_code in (404, 422), bad


def test_the_folder_counts_what_the_list_serves(client):
    assert client.get("/api/v2/eesc").json()[0]["item_counts"]["opinion"] == 2


@pytest.mark.parametrize("code, letters", [("eesc", ("AE", "IE")), ("cor", ("AR", "IR"))])
def test_the_backfill_takes_own_initiative_opinions_and_a_dry_run_writes_nothing(monkeypatch, capsys, code, letters):
    path = Path(__file__).resolve().parents[1] / "scripts" / f"backfill_eu_{code}.py"
    spec = importlib.util.spec_from_file_location(f"backfill_{code}", path)
    job = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(job)
    for d in letters:
        assert job.CELEX_PATTERN.match(f"52026{d}0001")
        assert f"({letters[0]}|{letters[1]})" in job.SPARQL_LIST
    assert not job.CELEX_PATTERN.match("52026XR0001")               # a resolution is not an opinion
    ran = []

    class Cursor:
        def execute(self, sql, params=None):
            ran.append(sql)

        def fetchall(self):
            return [("52026XX0001",)]

    class Conn:
        readonly = False

        def cursor(self):
            return Cursor()

        def set_session(self, readonly):
            Conn.readonly = readonly

        def close(self):
            pass

    monkeypatch.setattr(job, "fetch_universe", lambda: [{"celex": f"52026{letters[1]}0001", "title": "T", "date": "2026-02-01"}])
    monkeypatch.setattr(job, "fetch_eurovoc_map", lambda: {})
    monkeypatch.setattr(job, "fetch_langs_map", lambda: {})
    monkeypatch.setattr(job, "_open_db", Conn)
    monkeypatch.setattr(job.sys, "argv", ["x"])
    job.main()
    assert Conn.readonly and len(ran) == 1 and ran[0].startswith("SELECT")
    out = capsys.readouterr().out
    assert "(1 new), held 1; left out 0 dated before 2019-01-01 (0 of them not held)" in out
    monkeypatch.setattr(job, "fetch_universe", lambda: [])
    with pytest.raises(SystemExit):
        job.main()
    assert "IS DISTINCT FROM" in job.UPSERT_SQL


@pytest.mark.parametrize("code", ["eesc", "cor"])
def test_a_universe_cut_at_the_row_cap_is_refused(monkeypatch, code):
    path = Path(__file__).resolve().parents[1] / "scripts" / f"backfill_eu_{code}.py"
    spec = importlib.util.spec_from_file_location(f"cap_{code}", path)
    job = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(job)
    monkeypatch.setattr(job, "_sparql_post", lambda q: {"results": {"bindings": [{}] * 10000}})
    with pytest.raises(RuntimeError):
        job.fetch_universe()


def test_the_folders_floor_and_texts_follow_the_retention_rule(monkeypatch):
    from services import retention
    monkeypatch.setattr(retention, "FLOOR", "2020-01-01")
    path = Path(__file__).resolve().parents[1] / "api" / "v2" / "_committee_opinions.py"
    spec = importlib.util.spec_from_file_location("floor_moved", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.SINCE.isoformat() == "2020-01-01"
    assert "adopted since 2020" in mod._list_doc("EESC", "eesc", "x")


def test_no_opinion_route_text_promises_more_than_the_floor():
    from api.v1.advisory_opinions import router as v1
    from api.v2.eesc import router as v2
    texts = [r.description for r in list(v1.routes) + list(v2.routes) if "opinion" in r.path]
    assert len(texts) == 7          # five of the register, two of the folder
    for words in texts:
        assert "further back" not in words and "before 2019" not in " ".join(words.split())
    for r in v1.routes:
        if not r.path.endswith("{item_id}"):
            assert "since 2019" in " ".join(r.description.split()), r.path
        assert [line for line in r.description.splitlines() if line.startswith("**") and line.endswith("**")] == [
            "**What it does**", "**When to use it**", "**Input**", "**Try it**", "**You get back**"], r.path
