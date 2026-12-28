"""Justice and Innovation Fund calls: a failed search page fails the run instead of ending the list."""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

import ingest_ft_programme_calls as job  # noqa: E402


class _Conn:
    def cursor(self):
        return self

    def execute(self, *a):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass


def test_a_failed_page_is_said_and_fails_a_run_that_stored_nothing(monkeypatch, capsys):
    monkeypatch.setattr(job, "fetch_sedia_page", lambda *a, **k: {})
    monkeypatch.setattr(job.psycopg2, "connect", lambda *a: _Conn())
    monkeypatch.setattr(job, "get_env", lambda k: "postgresql://x")
    monkeypatch.setattr(sys, "argv", ["x", "--programme", "justice", "--apply"])
    with pytest.raises(SystemExit) as stop:
        job.main()
    assert stop.value.code == 1
    assert "[SYNC_STATUS] degraded: not read in full (justice: SEDIA page 1" in capsys.readouterr().out
