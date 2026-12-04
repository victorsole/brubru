"""An institution the directory returns nothing for is kept, flagged, and does not stop the night's run.

From 2 Dec 2026 the Publications Office directory held 4 units and no member for the European Parliament,
6,622 officials the day before. The sync refused all 6,734 absences at once and failed every night (a red
cron run each time), so the 112 real departures in the other institutions were never marked either.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

import httpx
import pytest

_BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _BACKEND / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CB = "http://publications.europa.eu/resource/authority/corporate-body/"


def _listed():
    return ([(f"ep{i}", CB + "EP") for i in range(6622)] + [(f"com{i}", CB + "COM") for i in range(2130)]
            + [(f"omb{i}", CB + "OMB") for i in range(81)])


def test_the_absent_institution_is_kept_and_the_others_departures_are_marked():
    sync = _load("sync_who_is_who")
    seen = {f"com{i}" for i in range(4, 2130)} | {f"omb{i}" for i in range(31, 81)}
    gone, kept = sync._departures(_listed(), seen, {CB + "COM", CB + "OMB"}, 0.10)
    assert sorted(gone) == sorted([f"com{i}" for i in range(4)] + [f"omb{i}" for i in range(31)])
    assert kept == {CB + "EP": 6622}
    note = sync._kept_note(kept)
    assert "EP (6622)" in note and "not marked removed" in note
    assert sync._kept_note({}) is None


def test_an_ordinary_night_marks_every_absence_and_keeps_nothing():
    sync = _load("sync_who_is_who")
    listed = _listed()
    seen = {k for k, _ in listed} - {"ep1", "com2", "omb3"}
    gone, kept = sync._departures(listed, seen, {CB + "EP", CB + "COM", CB + "OMB"}, 0.10)
    assert sorted(gone) == ["com2", "ep1", "omb3"] and kept == {}


def test_a_small_institution_that_leaves_is_still_marked_when_the_run_is_within_the_limit():
    sync = _load("sync_who_is_who")
    listed = _listed()
    seen = {k for k, i in listed if i != CB + "OMB"}
    gone, kept = sync._departures(listed, seen, {CB + "EP", CB + "COM"}, 0.10)
    assert len(gone) == 81 and kept == {}


def test_a_half_answer_from_an_institution_is_still_refused():
    sync = _load("sync_who_is_who")
    listed = _listed()
    seen = {f"ep{i}" for i in range(3000)} | {k for k, i in listed if i != CB + "EP"}
    with pytest.raises(RuntimeError, match="refusing to mark them removed"):
        sync._departures(listed, seen, {CB + "EP", CB + "COM", CB + "OMB"}, 0.10)


def test_an_absent_institution_does_not_excuse_a_partial_answer_elsewhere():
    sync = _load("sync_who_is_who")
    seen = {f"com{i}" for i in range(1000)} | {f"omb{i}" for i in range(81)}
    with pytest.raises(RuntimeError, match="1130 of 2211"):
        sync._departures(_listed(), seen, {CB + "COM", CB + "OMB"}, 0.10)


def test_the_run_is_recorded_degraded_with_the_reason_and_exits_clean(monkeypatch, capsys):
    sync = _load("sync_who_is_who")
    recorded = {}
    import core.database
    import services.sync.freshness as freshness

    class S:
        def close(self):
            pass

    monkeypatch.setattr(core.database, "SessionLocal", lambda: S())
    monkeypatch.setattr(freshness, "record_run", lambda s, **kw: recorded.update(kw))
    monkeypatch.setattr(sync, "_run", lambda dry_run, max_share=0.10: (9109, sync._kept_note({CB + "EP": 6622})))
    monkeypatch.setattr(sys, "argv", ["sync_who_is_who.py"])
    assert sync.main() == 0
    assert recorded["status"] == "degraded" and "EP (6622)" in recorded["error"] and recorded["items_added"] == 9109
    assert "[SYNC_STATUS] degraded: the directory returned no official for: EP (6622)" in capsys.readouterr().out
    monkeypatch.setattr(sync, "_run", lambda dry_run, max_share=0.10: (15806, None))
    assert sync.main() == 0 and recorded["status"] == "success" and recorded["error"] is None


def _fetch_with(monkeypatch, answers):
    from services.scrapers import who_is_who_ingest as wi
    calls = []

    class Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, *a, **k):
            calls.append(1)
            got = answers[len(calls) - 1]
            if isinstance(got, Exception):
                raise got
            return httpx.Response(got, json={"results": {"bindings": [{"n": {"value": "1"}}]}})

    monkeypatch.setattr(httpx, "Client", Client)
    return wi, calls


def test_a_momentary_502_is_asked_again(monkeypatch):
    wi, calls = _fetch_with(monkeypatch, [502, 502, 200])
    assert len(wi.fetch_rows(pause=0)) == 1 and len(calls) == 3


def test_a_directory_that_keeps_refusing_returns_nothing_after_three_tries(monkeypatch):
    wi, calls = _fetch_with(monkeypatch, [502, 502, 502, 200])
    assert wi.fetch_rows(pause=0) == [] and len(calls) == 3


def test_a_timeout_is_asked_again_once_only(monkeypatch):
    wi, calls = _fetch_with(monkeypatch, [httpx.ReadTimeout("timed out"), 200])
    assert len(wi.fetch_rows(pause=0)) == 1 and len(calls) == 2
    wi, calls = _fetch_with(monkeypatch, [httpx.ReadTimeout("timed out"), httpx.ReadTimeout("timed out"), 200])
    with pytest.raises(httpx.ReadTimeout):
        wi.fetch_rows(pause=0)
    assert len(calls) == 2
