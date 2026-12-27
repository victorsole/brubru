"""Every v1 and v2 item route, against ids that cannot be its key (O314 / B090).

The routes are read from the running app, so a new route is covered the day it is added.
The database is replaced by a session that raises what PostgreSQL raises (a DataError for a
non-UUID bound to a uuid column, or an integer outside 64 bits) and otherwise holds
nothing. No answer may be anything but a JSON 404 `not_found` or 422 `invalid_query`, and
no id may cause an outbound request.
"""
import os
import uuid
from urllib.parse import unquote

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import types as sqltypes
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine.result import IteratorResult, SimpleResultMetaData
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

import main
from api.auth_api_key import get_api_user
from api.v1._deps import api_user_with_rate_limit
from core.database import get_db
from models.user import User

FORMS = {
    "short_hex": "c534b4a5",
    "text": "not-an-id",
    "uuid_absent": "00000000-0000-4000-8000-000000000000",
    "int_absent": "999999999",
    "int_overflow": "99999999999999999999",
    "long_300": "a" * 300,
    "punct_enc": "a%20b%27%3B--",
}
# Routes answered by another institution's service, with what a well-formed id looks like.
# Only such an id may be sent out (and, the service being unreachable here, answer
# `upstream_error`); any other must be refused with no outbound request. Written here and
# not imported, so that dropping a route's own check fails this test.
PROXIES = {
    "/meps/{mep_id}": r"[0-9]{1,9}",
    "/competition-cases/{case_number}": r"[A-Za-z]{1,4}\.[0-9]{1,7}",
    "/eurostat-series/{dataset_code}": r"[A-Za-z][A-Za-z0-9_$]{1,59}",
    "/discover/cellar/celex/{celex}": r"[0-9CEce][0-9]{4}[A-Za-z]{1,2}[A-Za-z0-9()_/-]{0,40}",
}
# A verifier answers 200 with status "unknown" for a reference it cannot resolve: its job.
ANSWERS_UNKNOWN = ("/verify-citation/",)
INT64 = 2**63 - 1


def _is_item(route):
    return route.path.endswith("}")


def _routes():
    return sorted(
        (r for r in main.app.routes
         if isinstance(r, APIRoute) and "GET" in r.methods
         and r.path.startswith(("/api/v1/", "/api/v2/")) and "{" in r.path),
        key=lambda r: r.path)


ROUTES = _routes()


def _refuse(column_type, value):
    if value is None:
        return
    values = value if isinstance(value, (list, tuple)) else [value]
    for v in values:
        bad = False
        if isinstance(column_type, sqltypes.Uuid) or column_type.__class__.__name__ == "UUID":
            try:
                uuid.UUID(str(v))
            except ValueError:
                bad = True
        elif isinstance(column_type, sqltypes.Integer) or isinstance(v, int):
            bad = isinstance(v, int) and not -INT64 - 1 <= v <= INT64
        if bad:
            raise DataError("SELECT", {}, Exception(f"invalid input for {column_type}: {v!r}"))


class EmptyDatabase(Session):
    def _execute_internal(self, statement, params=None, *args, **kwargs):
        compiled = statement.compile(dialect=postgresql.dialect())
        for name, bind in getattr(compiled, "binds", {}).items():
            _refuse(bind.type, (params or {}).get(name, bind.effective_value)
                    if isinstance(params, dict) or params is None else bind.effective_value)
        sql = str(compiled).lstrip().lower()
        rows = [(0,)] if sql.startswith("select count(") else []
        result = IteratorResult(SimpleResultMetaData(["n"]), iter(rows))
        if kwargs.get("_scalar_result"):
            return result.scalar()
        return result


@pytest.fixture(scope="module")
def outbound():
    return []


@pytest.fixture(scope="module")
def client(outbound):
    import httpx
    import requests
    import urllib.error
    import urllib.request

    patch = pytest.MonkeyPatch()
    real_send, real_async = httpx.Client.send, httpx.AsyncClient.send

    def refuse(host, error=None):
        outbound.append(host)
        raise (error or httpx.ConnectError)(f"outbound request to {host} in a test")

    def send(self, request, *a, **k):
        if request.url.host != "testserver":
            refuse(request.url.host)
        return real_send(self, request, *a, **k)

    async def send_async(self, request, *a, **k):
        if request.url.host != "testserver":
            refuse(request.url.host)
        return await real_async(self, request, *a, **k)

    # Upstream clients back off and retry; in a test there is nothing to wait for.
    import asyncio
    import time

    async def no_wait(*a, **k):
        return None

    patch.setattr(time, "sleep", lambda *_: None)
    patch.setattr(asyncio, "sleep", no_wait)
    patch.setattr(httpx.Client, "send", send)
    patch.setattr(httpx.AsyncClient, "send", send_async)
    patch.setattr(requests.Session, "send", lambda self, request, *a, **k: refuse(request.url, requests.ConnectionError))
    patch.setattr(urllib.request.OpenerDirector, "open",
                  lambda self, url, *a, **k: refuse(getattr(url, "full_url", url), urllib.error.URLError))
    stub = User(id=uuid.UUID("00000000-0000-4000-8000-0000000000ad"), email="test@invalid",
                role="admin", subscription_tier="blue")

    async def user():
        return stub

    def database():
        yield EmptyDatabase()

    # Routes that ask whether a migration's columns exist read the catalogue through a bound engine;
    # the empty database here has none, so they are answered as after the migration (A2's 350/351).
    import sys
    from api.v1 import _column_probe
    real = _column_probe.has_columns
    for module in list(sys.modules.values()):
        if getattr(module, "has_columns", None) is real:
            patch.setattr(module, "has_columns", lambda *a, **k: True)

    saved = dict(main.app.dependency_overrides)
    main.app.dependency_overrides.update(
        {api_user_with_rate_limit: user, get_api_user: user, get_db: database})
    yield TestClient(main.app, raise_server_exceptions=os.environ.get("RAISE") == "1")
    main.app.dependency_overrides.clear()
    main.app.dependency_overrides.update(saved)
    patch.undo()


def _wrong(client, path_template, value, may_be_upstream=False):
    import re

    url = re.sub(r"\{[^}]+\}", value, path_template)
    response = client.get(url, headers={"X-Brubru-Probe": "test"})
    if response.status_code == 200 and any(x in path_template for x in ANSWERS_UNKNOWN):
        return None
    try:
        body = response.json()
    except ValueError:
        return f"{response.status_code} not JSON: {response.text[:60]!r}"
    reason = str(body.get("reason_code"))
    status = response.status_code
    if status in (502, 504) and reason == "upstream_error" and may_be_upstream:
        return None
    fine = (status == 404 and reason == "not_found") or (status == 422 and reason.startswith("invalid"))
    if status not in (404, 422):
        return f"{status} {str(body)[:120]}"
    if not fine or "request_id" not in body:
        return f"{response.status_code} envelope {str(body)[:120]}"
    return None


@pytest.mark.parametrize("path", [r.path for r in ROUTES if _is_item(r)])
def test_an_id_that_names_nothing_is_a_json_404_or_422(client, outbound, path):
    import re
    from urllib.parse import unquote

    pattern = next((p for suffix, p in PROXIES.items() if path.endswith(suffix)), None)
    wrong = {}
    for name, value in FORMS.items():
        outbound.clear()
        well_formed = bool(pattern and re.fullmatch(pattern, unquote(value)))
        problem = _wrong(client, path, value, may_be_upstream=well_formed)
        if not problem and outbound and not well_formed:
            problem = f"outbound request: {outbound[:2]}"
        if problem:
            wrong[name] = problem
    assert not wrong, wrong


@pytest.mark.parametrize("path", [r.path for r in ROUTES if not _is_item(r)])
def test_a_sub_route_never_fails_on_a_bad_id(client, path):
    """Sub-collections (records, decisions, documents...): no 500 and no plain-text body."""
    import re

    failures = {}
    for name, value in FORMS.items():
        response = client.get(re.sub(r"\{[^}]+\}", value, path))
        if response.status_code == 500 or "json" not in response.headers.get("content-type", ""):
            failures[name] = f"{response.status_code} {response.text[:60]!r}"
    assert not failures, failures


def test_every_integer_item_parameter_is_bounded_to_64_bits():
    unbounded = []
    for route in ROUTES:
        for field in route.dependant.path_params:
            if field.field_info.annotation is int:
                limits = [getattr(m, "le", None) for m in field.field_info.metadata]
                if not any(x is not None and x <= INT64 for x in limits):
                    unbounded.append(f"{route.path} {field.name}")
    assert not unbounded, f"{len(unbounded)} unbounded: {unbounded[:10]}"


@pytest.mark.parametrize("prefix", ["/api/v1/specialised", "/api/v2/commission"])
def test_a_case_number_the_search_would_fuzzy_match_is_refused(client, outbound, prefix):
    """DG COMP's search ignores punctuation: "a b';--" answered 200 with another case."""
    outbound.clear()
    response = client.get(f"{prefix}/competition-cases/a%20b%27%3B--")
    assert response.status_code == 422 and not outbound
