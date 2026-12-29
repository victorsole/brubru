"""May the test session delete rows from this database? (B202, 29 Dec 2026)

conftest purges the rows live MCP tests leave in mcp_requests. It did so on whatever
DATABASE_URL pointed at, so running any test file with the production URL wrote to
production. It now deletes only on a database on this machine (which is also what CI uses), or
when the person running the tests says so.
"""
from __future__ import annotations

import os

from sqlalchemy.engine import make_url

OPT_IN = "BRUBRU_TESTS_MAY_PURGE"
_HERE = {"localhost", "127.0.0.1", "::1"}


def may_purge(url, environ=None) -> bool:
    environ = os.environ if environ is None else environ
    if environ.get(OPT_IN) == "1":
        return True
    parsed = make_url(url)
    # A `host` or `hostaddr` in the query string overrides the one in the address.
    if any(key in parsed.query for key in ("host", "hostaddr", "service")):
        return False
    return parsed.host in _HERE


def purge_orphan_mcp_requests(session_factory, url, environ=None) -> bool:
    """Delete the last day's mcp_requests rows that no user owns. False when refused."""
    if not may_purge(url, environ):
        return False
    from sqlalchemy import text

    db = session_factory()
    try:
        db.execute(text(
            "DELETE FROM mcp_requests r WHERE r.created_at >= now() - interval '1 day' AND "
            "(r.user_id IS NULL OR NOT EXISTS (SELECT 1 FROM users u WHERE u.id = r.user_id))"))
        db.commit()
    finally:
        db.close()
    return True
