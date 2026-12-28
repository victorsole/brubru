"""B120: an error answer never carries an exception's text or SQL. The handler is the one main.py
registers (register_v1_error_handlers), driven through real routes, both under /api/v2 and outside it."""
import re
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from api.v1._errors import register_v1_error_handlers

SECRET = "relation users_private does not exist near token 9f3c"


def _boom():
    raise ValueError(SECRET)


@pytest.fixture(scope="module")
def client():
    app = FastAPI()
    register_v1_error_handlers(app)

    def route(path, status, detail):
        @app.get(path)
        def handler():
            try:
                _boom()
            except ValueError as e:
                raise HTTPException(status, detail(e))

    route("/plain", 500, lambda e: f"Export failed: {e}")
    route("/api/v2/plain", 500, lambda e: f"Export failed: {e}")
    route("/cut", 500, lambda e: f"Export failed: {str(e)[:40]}")
    route("/dict", 502, lambda e: {"reason_code": "upstream_error", "error": f"did not answer: {e}"})
    route("/fixed", 503, lambda e: "Stripe is not configured")
    route("/client", 400, lambda e: str(e))

    @app.get("/sql")
    def sql():
        try:
            with create_engine("sqlite://").connect() as c:
                c.execute(text("select secret_column from nowhere"))
        except Exception as e:
            raise HTTPException(400, f"bad query: {e}")

    return TestClient(app)


@pytest.mark.parametrize("path,status", [("/plain", 500), ("/cut", 500)])
def test_the_text_is_cut_and_the_handlers_words_stay(client, path, status):
    r = client.get(path)
    assert r.status_code == status and r.json() == {"detail": "Export failed (ValueError)"}


def test_a_structured_detail_keeps_its_keys(client):
    r = client.get("/dict")
    assert r.status_code == 502
    assert r.json()["detail"] == {"reason_code": "upstream_error", "error": "did not answer (ValueError)"}


def test_sql_is_never_sent_whatever_the_status(client):
    r = client.get("/sql")
    assert r.status_code == 400 and "secret_column" not in r.text and "nowhere" not in r.text


def test_a_fixed_message_and_a_client_error_are_untouched(client):
    assert client.get("/fixed").json() == {"detail": "Stripe is not configured"}
    assert client.get("/client").json() == {"detail": SECRET}


def test_the_application_registers_it_and_nothing_later_replaces_it():
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text()
    assert re.search(r"^register_v1_error_handlers\(app\)", src, re.M)
    assert "exception_handler(" not in src


def test_under_the_paid_surface_the_envelope_is_redacted_too(client):
    r = client.get("/api/v2/plain")
    assert r.status_code == 500 and "users_private" not in r.text and "Export failed (ValueError)" in r.text


def test_no_route_returns_a_traceback_or_exception_text_in_a_200():
    api = Path(__file__).resolve().parents[1] / "api"
    for name in ("chat.py", "sync_status.py", "my_eu_bubble.py", "admin_eu_comply.py"):
        src = (api / name).read_text()
        assert "traceback.format_exc()," not in src, name
        assert not re.search(r"""['"]error['"]\]?\s*[:=]\s*(str\((e|exc)\)|f"\{type\(exc\)\.__name__\}: )""", src), name


def _raised_in_our_code(kind, message):
    """Raise as a module under services/ would: the frame's file is what says whose message it is."""
    where = str(Path(__file__).resolve().parents[1] / "services" / "_probe.py")
    exec(compile("raise kind(message)", where, "exec"), {"kind": kind, "message": message})


def _answer(raiser):
    app = FastAPI()
    register_v1_error_handlers(app)

    @app.get("/x")
    def handler():
        try:
            raiser()
        except Exception as e:
            raise HTTPException(500, detail=str(e))

    return TestClient(app).get("/x").json()["detail"]


def test_our_own_value_error_keeps_its_wording():
    said = "The period must start before it ends."
    assert _answer(lambda: _raised_in_our_code(ValueError, said)) == said


def test_our_own_exception_class_keeps_its_wording():
    from services.scrapers.economy_common import NothingRead

    def raiser():
        raise NothingRead("no page was read")

    assert _answer(raiser) == "no page was read"


@pytest.mark.parametrize("message", ["failed [SQL: select secret from t]",
                                     'Traceback (most recent call last): File "x.py"'])
def test_our_own_error_carrying_sql_or_a_traceback_is_still_cut(message):
    assert "secret" not in _answer(lambda: _raised_in_our_code(ValueError, message))
    assert "Traceback" not in _answer(lambda: _raised_in_our_code(ValueError, message))


def test_our_own_error_quoting_a_library_error_is_cut():
    def raiser():
        try:
            int("not-a-number-9f3c")
        except ValueError as e:
            _raised_in_our_code(RuntimeError, f"read failed: {e}")

    assert "9f3c" not in _answer(raiser)


def test_a_library_value_error_is_still_cut():
    import json

    assert "Expecting" not in _answer(lambda: json.loads("{9f3c"))
