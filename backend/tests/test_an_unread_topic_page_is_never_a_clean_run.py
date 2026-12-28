"""A topic page that cannot be fetched is named in the run's degraded line; no page read at all fails the run."""
import sys

import pytest

from scripts import sync_economy as se
from services.scrapers import economy_common as ec


class _Page:
    status_code, headers, content = 200, {}, b""
    text = "<html><body><main><h1>About us</h1><p>" + "research partnership " * 30 + "</p></main></body></html>"


class _Gone:
    status_code, headers, content, text = 404, {}, b"", ""


class _Refused(_Gone):
    def __init__(self, status):
        self.status_code = status


class _Db:
    def __init__(self, **kw): pass
    def rollback(self): pass
    def close(self): pass


def _run(monkeypatch, capsys, dead, status=None):
    ec.reset_refusals(); ec.take_partial_reads(); se._FAILED.clear(); se._NOTHING_READ.clear(); se._BLOCKED.clear()
    monkeypatch.setattr(ec.requests, "get", lambda url, **kw: _Refused(status) if status else
                        _Gone() if any(d in url for d in dead) else _Page())
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)
    monkeypatch.setitem(se.INGESTORS, ("sns", "topic"),
                        lambda **kw: ec.snapshot_topics("sns", "https://x.europa.eu", ["/a", "/b"]))
    monkeypatch.setattr(se, "ChunkedDb", _Db)
    stored = []
    monkeypatch.setattr(se, "_run_one", lambda db, body, itype, **kw: _fake_run_one(body, itype, stored))
    monkeypatch.setattr(sys, "argv", ["sync_economy", "--body", "sns", "--type", "topic"])
    code = 0
    try:
        se.main()
    except SystemExit as e:
        code = e.code
    return code, capsys.readouterr().out, stored


def _fake_run_one(body, itype, stored):
    """_run_one without the database: the ingester and the draining of its partial notes."""
    items = se.INGESTORS[(body, itype)](fetch_bodies=True)
    se._FAILED.extend(f"{body}/{itype}: {n}" for n in ec.take_partial_reads())
    stored.extend(items)
    return len(items)


def test_every_page_read_is_clean(monkeypatch, capsys):
    code, out, stored = _run(monkeypatch, capsys, dead=())
    assert code == 0 and "degraded" not in out and len(stored) == 2


def test_one_page_missing_is_degraded_and_named(monkeypatch, capsys):
    code, out, stored = _run(monkeypatch, capsys, dead=("/b",))
    assert code == 0 and len(stored) == 1
    [line] = [ln for ln in out.splitlines() if ln.startswith("[SYNC_STATUS] degraded:")]
    assert "1 of 2 topic pages not read: https://x.europa.eu/b" in line


def test_no_page_read_fails_the_run(monkeypatch, capsys):
    code, out, stored = _run(monkeypatch, capsys, dead=("/a", "/b"))
    assert code == 1 and not stored
    assert "[SYNC_STATUS] degraded:" in out and "2 of 2 topic pages not read" in out


@pytest.mark.parametrize("status", [401, 403, 429])
def test_a_site_refusing_every_page_is_degraded_not_failed(monkeypatch, capsys, status):
    code, out, stored = _run(monkeypatch, capsys, dead=(), status=status)
    assert code == 0 and not stored and "blocked by the site" in out
