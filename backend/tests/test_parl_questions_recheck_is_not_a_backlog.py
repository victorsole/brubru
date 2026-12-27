"""The answer re-check is rolling work: it neither makes a run "degraded" nor starves the
newest unanswered questions.

18 Oct 2026: every warm run of parl_questions said "degraded: 385-473 question(s) left for
the next run", which read as a stalled ingestion. It was not: EP Open Data listed 3,904
questions for 2026 and every one was held ("new 0"). The count was the re-check of ~730
unanswered questions, which ran OLDEST first and stopped after ~400 per run, so the newest
~300 were never re-checked for an answer, run after run.

main() runs here against fakes for the database, the EP listing and the clock.
"""
import importlib
import pathlib
import sys
import types

import pytest

BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
mod = importlib.import_module("scripts.ingest_parl_questions")


_SAVED = []


def _ident(n):            # E-10-2026-00NNNN  ->  reference E-00NNNN/2026
    return f"E-10-2026-{n:06d}"


class _Cur:
    def __init__(self, held, stale):
        self.held, self.stale, self._last = held, stale, None
    def execute(self, sql, params=None):
        self._last = sql
    def fetchone(self):
        return None
    def fetchall(self):
        if "FROM parliamentary_questions" in self._last and "answered_date IS NULL" in self._last:
            return [(r, 10) for r in self.stale]
        if "FROM parliamentary_questions" in self._last:
            return [(r,) for r in self.held]
        return []


class _Conn:
    def __init__(self, held, stale): self.c = _Cur(held, stale)
    def cursor(self): return self.c
    def close(self): pass


class _Client:
    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False


def _run_with(monkeypatch, capsys, fetch, **kw):
    return _run(monkeypatch, capsys, fetch=fetch, **kw)


def _run(monkeypatch, capsys, *, listed, held, stale, fetch_budget, fetch=None):
    fetched = []
    clock = {"t": 0.0}

    def monotonic():
        return clock["t"]

    def fetch_item(client, identifier):
        fetched.append(identifier)
        clock["t"] += 1.0
        return None                      # "missing upstream": nothing to write

    monkeypatch.setattr(mod, "list_ids", lambda client, year, deadline: list(listed))
    monkeypatch.setattr(mod, "fetch_item", fetch or fetch_item)
    monkeypatch.setattr(mod, "_flush", lambda url, rows: None)
    monkeypatch.setattr(mod.psycopg2, "connect", lambda url: _Conn(held, stale))
    monkeypatch.setattr(mod.httpx, "Client", _Client)
    monkeypatch.setattr(mod.time, "monotonic", monotonic)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    db_url = importlib.import_module("scripts._db_url")
    monkeypatch.setattr(db_url, "get_database_url", lambda: "postgresql://fake")
    monkeypatch.setattr(sys, "argv", ["ingest_parl_questions.py", "--year", "2026",
                                      "--max-seconds", str(fetch_budget), "--apply"])
    monkeypatch.setattr(mod, "_save_cursor", lambda url, ref: _SAVED.append(ref))
    rc = mod.main()
    return rc, capsys.readouterr().out, fetched


def test_nothing_new_and_a_recheck_backlog_is_a_clean_run(monkeypatch, capsys):
    ids = [_ident(n) for n in range(1, 21)]
    held = [mod.reference(i) for i in ids]
    rc, out, fetched = _run(monkeypatch, capsys, listed=ids, held=held, stale=held[:12], fetch_budget=4)
    assert rc == 0
    assert "[SYNC_STATUS] degraded" not in out, out
    assert "rechecks_left=" in out


def test_unread_new_questions_still_degrade_the_run(monkeypatch, capsys):
    ids = [_ident(n) for n in range(1, 21)]
    held = [mod.reference(i) for i in ids[:10]]           # ten new, budget for four
    rc, out, fetched = _run(monkeypatch, capsys, listed=ids, held=held, stale=[], fetch_budget=4)
    assert rc == 0
    assert "degraded:" in out and "new question(s) left" in out, out


def test_the_recheck_goes_on_from_the_last_run_and_saves_where_it_stopped(monkeypatch, capsys):
    """No age limit and no random order: every unanswered question is reached in turn."""
    ids = [_ident(n) for n in range(1, 21)]
    held = [mod.reference(i) for i in ids]
    _SAVED.clear()
    rc, out, fetched = _run(monkeypatch, capsys, listed=ids, held=held, stale=held[:12], fetch_budget=3)
    assert fetched == ids[:len(fetched)] and _SAVED == [held[len(fetched) - 1]]
    assert mod.rotate(held[:12], held[3])[0] == held[4] and mod.rotate(held[:12], held[11]) == held[:12]


def test_an_unanswered_question_of_another_year_is_reread_by_its_own_identifier():
    assert mod.identifier_of("E-001357/2024", 9) == "E-9-2024-001357"
    assert mod.identifier_of("P-005043/2025", 10) == "P-10-2025-005043"


def test_new_and_recheck_work_are_taken_in_turn():
    q = mod.in_turn(["n1", "n2", "n3"], [("r1", "R1")])
    assert [x[0] for x in q] == ["n1", "r1", "n2", "n3"]


def test_the_cursor_stops_before_the_first_question_that_could_not_be_read(monkeypatch, capsys):
    ids = [_ident(n) for n in range(1, 6)]
    held = [mod.reference(i) for i in ids]
    _SAVED.clear()

    def flaky(client, identifier):
        if identifier == ids[2]:
            raise RuntimeError("500")
        return None

    _run_with(monkeypatch, capsys, flaky, listed=ids, held=held, stale=held, fetch_budget=1000)
    assert _SAVED == [held[1]]


def test_requests_are_at_least_a_pace_apart(monkeypatch):
    now, waits = {"t": 100.0}, []
    monkeypatch.setattr(mod.time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(mod.time, "sleep", waits.append)
    hook = mod._pacer(1.05)
    hook(None)
    now["t"] += 0.25
    hook(None)
    assert [round(w, 2) for w in waits] == [0.8]
