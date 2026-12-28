"""The integration of A1 and A2 (28 Dec 2026): one run that owes three things says all three.

A1 records a listing not read in full in sync_economy._FAILED (fed by
economy_common.note_partial_read); A2 records a reader that stopped part-way in
economy_common.PARTIAL; both record a site's refusal in _BLOCKED. The merged status line
must name each, or one kind of debt would hide behind another and the run would look cleaner
than it was."""
import importlib
import pathlib
import sys

from services.scrapers import economy_common

BACKEND = pathlib.Path(__file__).resolve().parents[1]


def _run(monkeypatch, capsys, owe):
    sys.path.insert(0, str(BACKEND / "scripts"))
    se = importlib.import_module("sync_economy")
    monkeypatch.setattr(se, "_BLOCKED", [])
    monkeypatch.setattr(se, "_FAILED", [])

    class Db:
        def __init__(self, **kw):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    def run_one(db, body, itype, **kw):
        if itype == "news":
            owe(se)
        return 1

    monkeypatch.setattr(se, "ChunkedDb", Db)
    monkeypatch.setattr(se, "_run_one", run_one)
    monkeypatch.setattr(se.sys, "argv", ["sync_economy.py", "--body", "euda", "--type", "all"])
    try:
        se.main()
    except SystemExit as stop:
        assert not stop.code
    finally:
        economy_common.PARTIAL.clear()
    return [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("[SYNC_STATUS] degraded:")]


def test_failed_blocked_and_partial_are_all_named(monkeypatch, capsys):
    def owe(se):
        se._FAILED.append("euda/tender: listed nothing, 2 item(s) held")
        se._BLOCKED.append("euda/news: HTTP 403")
        economy_common.PARTIAL.append("euda news stopped at page 2")
    lines = _run(monkeypatch, capsys, owe)
    assert len(lines) == 1
    assert "not read in full (euda/tender" in lines[0]
    assert "blocked by the site (euda/news: HTTP 403)" in lines[0]
    assert "read part-way (euda news stopped at page 2)" in lines[0]


def test_partial_alone_still_degrades(monkeypatch, capsys):
    lines = _run(monkeypatch, capsys, lambda se: economy_common.PARTIAL.append("eige page 3"))
    assert lines and "read part-way (eige page 3)" in lines[0] and "not read in full" not in lines[0]


def test_a_clean_run_prints_no_degraded_line(monkeypatch, capsys):
    assert _run(monkeypatch, capsys, lambda se: None) == []
