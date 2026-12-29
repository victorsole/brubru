"""B202: the session fixture that tidies mcp_requests writes only to a database on this machine."""
from __future__ import annotations

import pytest

from tests.db_guard import OPT_IN, may_purge, purge_orphan_mcp_requests

REMOTE = [
    "postgresql://u:p@db.abcdef.supabase.co:5432/postgres",
    "postgresql+psycopg2://u:p@aws-0-eu-west-1.pooler.supabase.com:6543/postgres",
    "postgresql://u:p@10.0.0.5/postgres",
    "postgresql://u:p@localhost.example.com/postgres",
    "postgresql://u:p@localhost/postgres?host=db.abcdef.supabase.co",
    "postgresql://u:p@/postgres?service=prod",
]


@pytest.mark.parametrize("url", REMOTE)
def test_a_remote_database_is_never_touched(url):
    def session():
        raise AssertionError("opened a session on a remote database")

    assert purge_orphan_mcp_requests(session, url, environ={}) is False


@pytest.mark.parametrize("url", ["postgresql://x:x@localhost:1/x",
                                 "postgresql+psycopg2://ci:ci@127.0.0.1:1/ci"])
def test_a_database_on_this_machine_is_tidied(url):
    assert may_purge(url, environ={})


def test_the_opt_in_is_explicit():
    assert may_purge(REMOTE[0], environ={OPT_IN: "1"})
    assert not may_purge(REMOTE[0], environ={OPT_IN: "0"})


def test_the_session_fixture_goes_through_the_guard():
    """The DELETE lives in one place, behind the check."""
    from pathlib import Path

    conftest = (Path(__file__).parent / "conftest.py").read_text()
    assert "purge_orphan_mcp_requests(SessionLocal, engine.url)" in conftest
    assert "DELETE FROM" not in conftest
