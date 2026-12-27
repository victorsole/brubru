"""The weekly Cellar reconciles run one at a time in their own Saturday slot, each with its own run
row, and nothing else runs them (27 Dec 2026)."""
import asyncio
import datetime
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

from api import cron  # noqa: E402

import cron_dispatch  # noqa: E402


def test_one_at_a_time_with_the_stated_timeouts_and_a_failure_does_not_stop_the_next(monkeypatch):
    seen, rows, running = [], [], []

    async def runner(key, script, args=None, timeout=600):
        running.append(key)
        await asyncio.sleep(0)
        assert running == [key]
        running.remove(key)
        seen.append((key, args, timeout))
        return {"status": "failed" if len(seen) == 1 else "success"}

    monkeypatch.setattr(cron, "_run_script_async", runner)
    monkeypatch.setattr(cron, "_wait_for_the_cellar_tiers", lambda: asyncio.sleep(0))
    monkeypatch.setattr(cron, "_record_tier_results", lambda tier, res, keys: rows.append((tier, keys[0], res[keys[0]]["status"])))
    asyncio.run(cron._run_cellar_reconcile_bg())
    assert [(k, t) for k, _, t in seen] == [
        ("cjeu_case_law_full_year", 3600), ("reconcile_register_documents", 2700), ("reconcile_register_bodies", 900),
        ("reconcile_secondary_acts", 900), ("reconcile_general_publications", 600),
        ("reconcile_general_publication_bodies", 900)]
    assert all("--apply" in a for _, a, _ in seen[1:])
    assert rows[0] == ("cellar_reconcile", "cjeu_case_law_full_year", "failed") and len(rows) == 6


def test_the_slot_is_saturday_23_brussels_and_no_other_hour():
    start = datetime.datetime(2026, 12, 21)                       # a Monday; two clock seasons
    for first in (start, datetime.datetime(2027, 6, 21)):
        fired = [first + datetime.timedelta(hours=h) for h in range(7 * 24)
                 if "cellar_reconcile" in dict(cron_dispatch.decide_tiers(first + datetime.timedelta(hours=h)))]
        assert len(fired) == 1 and fired[0].weekday() == 5 and fired[0].hour in (21, 22)


@pytest.mark.parametrize("ends_after, waited, status", [(0, 0, "success"), (3, 180, "success"),
                                                        (999, 1800, "degraded")])
def test_the_reconcile_waits_for_the_tiers_that_read_cellar_up_to_the_cap(monkeypatch, ends_after, waited, status):
    from services.sync import freshness

    flight, rows, naps = {}, [], []
    if ends_after:
        flight["/api/cron/sync/tier/warm#1.0"] = 1.0
    flight["/api/cron/sync/daily#2.0"] = 2.0                      # another tier is not waited for

    async def nap(seconds):
        naps.append(seconds)
        if len(naps) >= ends_after:
            flight.pop("/api/cron/sync/tier/warm#1.0", None)

    monkeypatch.setattr(cron, "_IN_FLIGHT", flight)
    monkeypatch.setattr(asyncio, "sleep", nap)
    monkeypatch.setattr(cron, "SessionLocal", lambda: type("Db", (), {"close": lambda self: None})())
    monkeypatch.setattr(freshness, "record_run", lambda db, **k: rows.append(k))
    asyncio.run(cron._wait_for_the_cellar_tiers())
    assert sum(naps) == waited and [r["status"] for r in rows] == [status]
    assert rows[0]["source_key"] == "cellar_reconcile_wait"
    assert (rows[0]["error"] is None) == (waited == 0)
