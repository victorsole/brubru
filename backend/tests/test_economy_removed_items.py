"""Items the source no longer serves (economy_items.removed_at, migration 360, 27 Dec 2026).

The factory behind several hundred routes hides marked rows from lists, shows them with
include_removed=true and still resolves them by id. With nothing marked, a route answers
exactly what it answered before the change: the golden file was written by this test from the
factory as it stood before (REGEN_GOLDEN=1), over five folders that mark nothing.
"""
import json
import os
import pathlib
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from api.v1._deps import api_user_with_rate_limit  # noqa: E402
from core.database import get_db  # noqa: E402
from api.v2 import _removed_column  # noqa: E402

GOLDEN = pathlib.Path(__file__).parent / "fixtures" / "economy_factory_answers.json"
T = datetime(2026, 10, 22, 9, 30, tzinfo=timezone.utc)
GONE = datetime(2026, 12, 27, 6, 0, tzinfo=timezone.utc)


class _Row(dict):
    def __getattr__(self, name):            # as a database row: a missing column is an AttributeError
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


class _Result:
    def __init__(self, rows): self.rows = rows
    def scalar(self): return len(self.rows)
    def fetchall(self): return self.rows
    def fetchone(self): return self.rows[0] if self.rows else None


class _Db:
    def __init__(self, **extra):
        self.sql = []
        self.row = _Row(id=11, body_code="esm", item_type="news", title="An item", summary="A summary",
                        public_url="https://example.europa.eu/x", document_date=T, creation_date=T,
                        source_kind="html", updated_at=T, body_txt="Body.", body_html="<p>Body.</p>",
                        tender_reference="X/1", status="open", deadline=None, **extra)

    def execute(self, stmt, params=None):
        self.sql.append(str(stmt))
        return _Result([self.row])


def _routers():
    """(mount prefix, router, list path) for one news, one tenders, CJEU case law, MEP
    declarations and one agency route."""
    from api.v2.esm import router as esm
    from api.v2.funding import agency_procurement
    from api.v2.cjeu import router as cjeu
    from api.v2.parliament import mep_declarations
    from api.v2.fra import router as fra
    return [("/api/v2/esm", esm, "/api/v2/esm/news"),
            ("/api/v2/funding", agency_procurement.router, "/api/v2/funding/ecdc-tenders"),
            ("/api/v2", cjeu, "/api/v2/cjeu/case-law"),
            ("/api/v2/parliament", mep_declarations.router, "/api/v2/parliament/mep-declarations"),
            ("/api/v2", fra, "/api/v2/fra/case-law")]


def _get(prefix, router, path, params=None, **extra):
    db = _Db(**extra)
    app = FastAPI()
    outer = APIRouter()
    if prefix == "/api/v2/esm":             # the ESM folder carries its own /esm prefix
        prefix = "/api/v2"
    outer.include_router(router)
    app.include_router(outer, prefix=prefix)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[api_user_with_rate_limit] = lambda: SimpleNamespace(id=1, role="admin")
    r = TestClient(app).get(path, params=params or {})
    assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:300]}"
    return r.json(), db


def _steady(node, envelope=True):
    """Without the two stamps the envelope takes from the clock."""
    if isinstance(node, dict):
        return {k: _steady(v, envelope=False) for k, v in node.items()
                if not (k == "dct:date" or (envelope and k == "creation_date" and "data" in node))}
    return [_steady(v, envelope=False) for v in node] if isinstance(node, list) else node


def _answers():
    out = {}
    for prefix, router, path in _routers():
        for suffix, params in (("", {}), ("", {"include_body": "true"}), ("/11", {})):
            body, _ = _get(prefix, router, path + suffix, params)
            out[f"{path}{suffix}?{params}"] = _steady(body)
    return out


def test_with_nothing_marked_the_answers_are_what_they_were():
    if os.environ.get("REGEN_GOLDEN"):
        GOLDEN.write_text(json.dumps(_answers(), indent=1, sort_keys=True))
        pytest.skip("golden written")
    assert _answers() == json.loads(GOLDEN.read_text())


@pytest.fixture(autouse=True)
def _column_present():
    """The migration applied, unless a test says otherwise."""
    _removed_column.reset(present=True)
    yield
    _removed_column.reset()


class _NoColumn(_Db):
    """A database without migration 360: the check finds no column, and naming it is an error."""

    def execute(self, stmt, params=None):
        sql = str(stmt)
        if "information_schema" in sql:
            self.sql.append(sql)
            return _Result([])
        assert "removed_at IS NULL" not in sql and ", removed_at" not in sql, sql
        return super().execute(stmt, params)


def test_without_the_column_every_route_answers_as_before(monkeypatch):
    _removed_column.reset()
    monkeypatch.setattr(sys.modules[__name__], "_Db", _NoColumn)
    assert _answers() == json.loads(GOLDEN.read_text())
    _removed_column.reset()
    for prefix, router, path in _routers():
        _get(prefix, router, path, {"include_removed": "true"})


def test_the_column_is_asked_once_and_again_only_after_a_no(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(_removed_column.time, "monotonic", lambda: now[0])
    _removed_column.reset()
    db = _NoColumn()
    assert [_removed_column.has_removed_at(db) for _ in range(3)] == [False] * 3 and len(db.sql) == 1
    now[0] += _removed_column.RECHECK_SECONDS
    there = _Db()
    assert _removed_column.has_removed_at(there) and _removed_column.has_removed_at(there) and len(there.sql) == 1


def test_lists_hide_removed_items_unless_asked():
    for prefix, router, path in _routers():
        _, db = _get(prefix, router, path)
        assert all("removed_at IS NULL" in s for s in db.sql if "FROM economy_items" in s), path
        _, db = _get(prefix, router, path, {"include_removed": "true"})
        assert not any("removed_at IS NULL" in s for s in db.sql), path


def test_a_removed_item_still_resolves_and_says_when():
    for prefix, router, path in _routers():
        one, db = _get(prefix, router, path + "/11", removed_at=GONE)
        assert one["removed_date"].startswith("2026-12-27T06:00"), path
        assert not any("removed_at IS NULL" in s for s in db.sql), path
        page, _ = _get(prefix, router, path, {"include_removed": "true"}, removed_at=GONE)
        assert page["data"][0]["removed_date"].startswith("2026-12-27T06:00"), path
