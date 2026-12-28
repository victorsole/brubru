"""The F&T portal news and events job: a failed page is said, and pre-2019 items stay deleted."""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

import ingest_ft_news_events as job  # noqa: E402


class _Conn:
    def __init__(self, held=()):
        self.held, self.written = list(held), []

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        if isinstance(params, dict):
            self.written.append(params["public_url"])

    def fetchall(self):
        return [(u,) for u in self.held]

    def commit(self):
        pass

    def rollback(self):
        pass


def _record(url, day):
    return {"metadata": {"title": [url], "url": [f"https://x/{url}"], "publicationDate": [day]}}


def _main(monkeypatch, conn, page):
    monkeypatch.setattr(job, "fetch_page", page)
    monkeypatch.setattr(job.psycopg2, "connect", lambda *a: conn)
    monkeypatch.setattr(job, "get_env", lambda k: "postgresql://x")
    monkeypatch.setattr(sys, "argv", ["x", "--kind", "news", "--apply"])
    job.main()


def test_a_page_that_fails_makes_the_run_fail_and_say_so(monkeypatch, capsys):
    with pytest.raises(SystemExit) as stop:
        _main(monkeypatch, _Conn(), lambda key, page, size=100: {})
    assert stop.value.code == 1
    assert "[SYNC_STATUS] degraded: not read in full (news: page 1" in capsys.readouterr().out


def test_what_retention_deleted_is_not_written_again(monkeypatch, capsys):
    conn = _Conn(held=["https://x/held"])
    results = [_record("old", "2016-03-01T00:00:00.000+0100"), _record("held", "2016-03-01T00:00:00.000+0100"),
               _record("new", "2026-03-01T00:00:00.000+0100")]
    _main(monkeypatch, conn, lambda key, page, size=100: {"results": results, "totalResults": 3})
    assert sorted(conn.written) == ["https://x/held", "https://x/new"]
    assert "[SYNC_STATUS]" not in capsys.readouterr().out
