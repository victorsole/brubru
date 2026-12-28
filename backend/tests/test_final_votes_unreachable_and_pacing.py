"""The final-votes job: a few unanswered texts are asked again, then recorded degraded, not failed.

It failed about one run in three (27 Dec 2026) because one or two of ~100 EP Open Data calls
in the weekly run were refused. These tests drive main() and _get themselves.
"""
import io
import json
import sys
import urllib.error
from types import SimpleNamespace

import pytest

import scripts.backfill_texts_adopted_procedures as procs
import scripts.sync_texts_adopted_final_votes as job


class _Conn:
    def __init__(self, engine):
        self.engine = engine

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, stmt, params=None):
        if stmt is job.PICK:
            return list(self.engine.rows)
        if stmt is job.UNADOPTED:
            return list(self.engine.pending)
        if stmt is job.RCV:
            return SimpleNamespace(fetchall=lambda: [])
        self.engine.writes.append((stmt, params))
        return SimpleNamespace(rowcount=1)


class _Engine:
    def __init__(self, rows, pending=()):
        self.rows, self.pending, self.writes = rows, pending, []

    def connect(self):
        return _Conn(self)

    begin = connect


def _row(n):
    return SimpleNamespace(id=n, ta_reference=f"P10_TA(2026){n:04d}", vote_results=None, adopted=None)


def _answer(path):
    if path.startswith("adopted-texts/"):
        return {"data": [{"adopts": ["doc/x"], "document_date": "2026-01-01"}]}
    if "vote-results" in path:
        return {"data": [{"based_on_a_realization_of": ["doc/x"], "consists_of": ["d1"]}]}
    return {"data": [{"id": "d1", "decision_outcome": "def/ADOPTED", "number_of_votes_favor": 10,
                      "number_of_votes_against": 2, "number_of_votes_abstention": 1,
                      "decision_method": "x/VOTE_ELECTRONIC_ROLLCALL",
                      "referenceText": {"en": "Motion for a resolution (as a whole)"}}]}


def _run(monkeypatch, engine, get, argv=("--apply",)):
    monkeypatch.setattr(job, "create_engine", lambda *a, **k: engine)
    monkeypatch.setattr(job, "_database_url", lambda: "x")
    monkeypatch.setattr(job, "_get", get)
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["x", *argv])
    return job.main()


def _flaky(fails: dict):
    """_get that raises for a text the given number of times."""
    def get(path, attempts=4):
        for ref, left in fails.items():
            if path.startswith(f"adopted-texts/{ref}?") and left:
                fails[ref] = left - 1
                raise RuntimeError("EP API unreachable")
        return _answer(path)
    return get


def test_a_text_refused_once_is_asked_again_and_written(monkeypatch, capsys):
    engine = _Engine([_row(1), _row(2), _row(3)])
    assert _run(monkeypatch, engine, _flaky({"TA-10-2026-0002": 1})) == 0
    out = capsys.readouterr().out
    assert "[SYNC_STATUS] degraded" not in out
    assert sorted(p["id"] for s, p in engine.writes if s is job.STORE) == [1, 2, 3]


def test_a_text_never_answered_is_degraded_not_failed(monkeypatch, capsys):
    engine = _Engine([_row(1), _row(2), _row(3)])
    assert _run(monkeypatch, engine, _flaky({"TA-10-2026-0002": 9})) == 0
    out = capsys.readouterr().out
    assert "[SYNC_STATUS] degraded: 1 text(s) not reachable" in out
    assert "(P" in out.split("[SYNC_STATUS] degraded:")[1]
    assert sorted(p["id"] for s, p in engine.writes if s is job.STORE) == [1, 3]


def test_an_outage_still_fails(monkeypatch, capsys):
    engine = _Engine([_row(n) for n in range(1, 12)])

    def get(path, attempts=4):
        raise RuntimeError("EP API unreachable")

    assert _run(monkeypatch, engine, get) == 1
    assert not engine.writes


def test_nothing_reached_fails_even_below_the_outage_count(monkeypatch):
    def get(path, attempts=4):
        raise RuntimeError("EP API unreachable")

    assert _run(monkeypatch, _Engine([_row(1), _row(2)]), get) == 1


def _http_error(code, headers=None):
    return urllib.error.HTTPError("u", code, "m", headers or {}, io.BytesIO(b""))


def test_get_waits_what_the_server_asks_on_429_and_spaces_requests(monkeypatch):
    calls, sleeps, clock = [], [], [100.0]

    class _Ok(io.BytesIO):
        status = 200

    def urlopen(req, timeout):
        calls.append(clock[0])
        if len(calls) == 1:
            raise _http_error(429, {"Retry-After": "42"})
        return _Ok(json.dumps({"data": []}).encode())

    def sleep(s):
        sleeps.append(s)
        clock[0] += s

    monkeypatch.setattr(procs.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(procs.time, "sleep", sleep)
    monkeypatch.setattr(procs.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(procs, "_last_call", 0.0)
    assert procs._get("x") == {"data": []}
    assert 42 in sleeps
    procs._get("y")
    assert calls[-1] - calls[-2] >= procs._PACE_SECONDS


def test_a_rejection_already_stored_is_not_rewritten_by_the_sql():
    sql = str(job.REJECT)
    assert "IS DISTINCT FROM 'rejected'" in sql


def test_the_last_http_answer_is_named(monkeypatch):
    import urllib.error

    def refuse(*a, **k):
        raise urllib.error.HTTPError("u", 502, "bad gateway", {}, None)

    monkeypatch.setattr(procs.urllib.request, "urlopen", refuse)
    monkeypatch.setattr(procs.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="last answer: HTTP 502"):
        procs._get("z", attempts=2)


def test_a_throttled_answer_is_counted_and_named_for_the_run_row(monkeypatch):
    calls = []

    def urlopen(req, timeout=0):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError("u", 429, "slow down", {}, None)
        answer = io.BytesIO(json.dumps({"data": []}).encode())
        answer.status = 200
        return answer

    monkeypatch.setattr(procs.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(procs.time, "sleep", lambda s: None)
    monkeypatch.setattr(procs, "throttled", 0)
    assert job._throttle_note() == ""
    assert procs._get("x") == {"data": []}
    assert job._throttle_note("; ") == "; 1 EP answer(s) were 429 or 503"
