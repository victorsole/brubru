"""The rule every Cellar reader relies on: keep asking until the answer holds still, never too fast."""
from __future__ import annotations

import pytest

from services.sync import cellar_union as cu


def _answers(*sizes):
    """Each call returns the next size of one growing result, then repeats the last."""
    calls = []

    def ask(query: str) -> list[dict]:
        calls.append(query)
        return [{"k": str(i)} for i in range(sizes[min(len(calls), len(sizes)) - 1])]
    return ask, calls


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(cu.time, "monotonic", c.monotonic)
    monkeypatch.setattr(cu.time, "sleep", c.sleep)
    monkeypatch.setattr(cu, "_last_request", None)
    return c


def test_it_keeps_asking_until_two_runs_return_the_union(clock):
    ask, calls = _answers(189, 207, 218, 218)          # measured on 27 Dec 2026
    assert len(cu.union_select("q", "k", ask=ask)) == 218
    assert len(calls) == 4


def test_three_runs_are_the_minimum(clock):
    ask, calls = _answers(5)
    cu.union_select("q", "k", ask=ask)
    assert len(calls) == 3


def test_an_answer_that_never_settles_is_reported_with_its_rows(clock):
    ask, _ = _answers(*range(1, 30))
    with pytest.raises(cu.UnstableAnswer) as err:
        cu.union_select("q", "k", ask=ask, max_runs=6)
    assert len(err.value.rows) == 6


def test_requests_are_spaced_across_consecutive_unions(clock):
    times = []

    def ask(query):
        times.append(clock.now)
        return [{"k": "a"}]

    cu.union_select("one", "k", ask=ask)
    cu.union_select("two", "k", ask=ask)
    assert len(times) == 6
    assert min(b - a for a, b in zip(times, times[1:])) >= cu.PACE_SECONDS
