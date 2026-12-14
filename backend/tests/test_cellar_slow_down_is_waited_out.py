"""Since about 10 Dec 2026 the Publications Office's SPARQL endpoint answers a burst of a couple of hundred quick calls
with pages that are not results, for about a minute. The in-force refresh (~400 calls a night) read four of those as
"Cellar down" and stopped at 14,000-18,000 of 32,000 laws; the OJ-reference job, run straight after it, got the same
answers. The two jobs now pace their calls, wait a slow-down answer out and ask again, and log what Cellar sent."""
import io
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND.parent))
sys.path.insert(0, str(_BACKEND))

from backend.scripts import leg_export_metadata as lem  # noqa: E402


class _Clock:
    """time.monotonic and time.sleep on a fake clock: a sleep moves the clock on and is recorded."""

    def __init__(self, monkeypatch):
        self.now = 1000.0
        self.sleeps = []
        monkeypatch.setattr(lem.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(lem.time, "sleep", self.sleep)

    def sleep(self, s):
        self.sleeps.append(round(s, 3))
        self.now += s


class _Resp(io.BytesIO):
    def __init__(self, body: bytes, ctype="application/sparql-results+json"):
        super().__init__(body)
        self.status = 200
        self.headers = {"Content-Type": ctype}


def _answer(celexes):
    rows = [{"c": {"value": c}, "f": {"value": "1"}} for c in celexes if c != lem.CONTROL]
    rows.append({"c": {"value": lem.CONTROL}, "f": {"value": "1"},
                 "s": {"value": "http://publications.europa.eu/resource/procedure/2012_11"}})
    return _Resp(json.dumps({"results": {"bindings": rows}}).encode())


def _cellar(monkeypatch, script):
    """Cellar answering call n with script(n, celexes): 'ok', 'page' (200, not JSON), 429, or 'timeout'."""
    asked, times = [], []

    def urlopen(req, timeout=None):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)["query"][0]
        import re
        celexes = re.findall(r'"([^"]+)"\^\^', q)
        asked.append(celexes)
        times.append(lem.time.monotonic())
        what = script(len(asked), celexes)
        if what == "page":
            return _Resp(b"<html><body>Service busy</body></html>", "text/html")
        if what == 429:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "60"}, None)
        if what == "timeout":
            raise TimeoutError("The read operation timed out")
        return _answer(celexes)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return asked, times


def _laws(n):
    return [f"3201{i % 10}R{i:04d}" for i in range(n)]


def test_a_slow_down_page_is_waited_out_and_the_batch_asked_again(monkeypatch):
    clock = _Clock(monkeypatch)
    asked, _ = _cellar(monkeypatch, lambda n, c: "page" if n == 3 else "ok")
    budget = lem.Budget(pace=1.0, pause=60)
    got = lem.cellar_facts(_laws(400), groups=("dossier",), budget=budget, log=lambda m: None)
    assert set(got) == set(_laws(400))                         # every law read, nothing given up
    assert budget.failed == 0 and budget.pauses == 1 and not budget.unreachable
    assert 60 in clock.sleeps                                  # waited a minute
    assert asked[2] == asked[3]                                # then asked the same batch again
    assert len(asked) == 6                                     # 5 batches + the one asked again; no split
    assert budget.pace == 2.0                                  # and slower from then on
    assert "not a result" in budget.report() and "text/html" in budget.report()


def test_a_429_is_a_slow_down_too(monkeypatch):
    _Clock(monkeypatch)
    _cellar(monkeypatch, lambda n, c: 429 if n == 1 else "ok")
    budget = lem.Budget(pace=1.0, pause=60)
    got = lem.cellar_facts(_laws(80), groups=("dossier",), budget=budget, log=lambda m: None)
    assert len(got) == 80 and budget.pauses == 1 and budget.failed == 0
    assert "HTTP 429, Retry-After 60" in budget.report()


def test_a_cellar_that_keeps_asking_to_slow_down_stops_the_run_as_unreachable(monkeypatch):
    clock = _Clock(monkeypatch)
    asked, _ = _cellar(monkeypatch, lambda n, c: "page")
    budget = lem.Budget(pace=1.0, pause=60)
    with pytest.raises(lem.CellarDown, match="slow down"):
        lem.cellar_facts(_laws(400), groups=("dossier",), budget=budget, log=lambda m: None)
    assert len(asked) == lem.Budget.PAUSES_IN_A_ROW            # the stop is raised, not swallowed by the call
    assert budget.unreachable                                  # so the job reports the source, not itself
    assert [s for s in clock.sleeps if s >= 60] == [60, 120]   # waited a minute, then two


def test_the_pace_spaces_the_calls(monkeypatch):
    _Clock(monkeypatch)
    _, times = _cellar(monkeypatch, lambda n, c: "ok")
    lem.cellar_facts(_laws(400), groups=("dossier",), budget=lem.Budget(pace=1.0, pause=60), log=lambda m: None)
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert len(times) == 5 and min(gaps) >= 1.0


def test_without_a_pause_a_slow_down_still_counts_as_a_failed_call(monkeypatch):
    # the other jobs that share this reader (eu_laws_cellar, the export filler) keep their behaviour
    clock = _Clock(monkeypatch)
    asked, _ = _cellar(monkeypatch, lambda n, c: "page")
    budget = lem.Budget()
    with pytest.raises(lem.CellarDown, match="failed the control law"):
        lem.cellar_facts(_laws(400), groups=("dossier",), budget=budget, log=lambda m: None)
    assert len(asked) == lem.Budget.FAILS_IN_A_ROW and budget.pauses == 0
    assert not [s for s in clock.sleeps if s >= 60]


def test_a_timeout_is_not_a_slow_down(monkeypatch):
    # one batch Cellar cannot answer in time is split, as before (24-27 Nov 2026); no pause is spent on it
    _Clock(monkeypatch)
    slow = _laws(80)[5]
    _cellar(monkeypatch, lambda n, c: "timeout" if slow in c else "ok")
    budget = lem.Budget(pace=1.0, pause=60)
    got = lem.cellar_facts(_laws(80), groups=("dossier",), budget=budget, log=lambda m: None)
    assert set(got) == set(_laws(80)) - {slow}
    assert budget.pauses == 0 and budget.failed == 0
    assert "TimeoutError" in budget.report()


def test_a_pause_that_would_outrun_the_time_budget_stops_the_run(monkeypatch):
    _Clock(monkeypatch)
    _cellar(monkeypatch, lambda n, c: "page")
    budget = lem.Budget(seconds=30, pace=1.0, pause=60)
    with pytest.raises(lem.CellarDown, match="time budget spent waiting for Cellar"):
        lem.cellar_facts(_laws(80), groups=("dossier",), budget=budget, log=lambda m: None)
    assert budget.unreachable                                  # the source made us wait: reported as the source


def test_the_oj_reference_job_waits_a_slow_down_out(monkeypatch):
    from backend.scripts import fill_eu_laws_oj_reference as oj
    clock = _Clock(monkeypatch)
    calls = []

    def urlopen(req, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            return _Resp(b"", "text/html")
        return _Resp(json.dumps({"results": {"bindings": []}}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    budget = lem.Budget(pace=oj.PACE_SECONDS, pause=oj.PAUSE_SECONDS)
    oj._ask(["32020R0001"], budget)
    assert len(calls) == 2 and budget.pauses == 1 and 60 in clock.sleeps
    assert "0 bytes, not a result" in budget.report()


def test_the_jobs_turn_the_pacing_on():
    from backend.scripts import fill_eu_laws_oj_reference as oj
    from backend.scripts import refresh_eu_laws_in_force as inf
    for job in (oj, inf):
        src = Path(job.__file__).read_text()
        assert "Budget(BUDGET_SECONDS, pace=PACE_SECONDS, pause=PAUSE_SECONDS)" in src
        assert "budget.unreachable" in src and "budget.report()" in src
        assert job.PACE_SECONDS >= 1.0 and job.PAUSE_SECONDS >= 60
