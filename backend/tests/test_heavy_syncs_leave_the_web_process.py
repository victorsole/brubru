"""The authority-label and amendment syncs run as child processes outside the daily tier's hours,
and the daily tier records each job as it ends.

The backend restarted silently 2 to 9 minutes into those in-process syncs on 21, 22, 24, 25 and
27 Dec 2026, and the daily tier, which recorded its jobs only at its end, left no trace of them."""
import asyncio
import datetime
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from api import cron  # noqa: E402
from services.schedulers import amendment_sync_scheduler as amend  # noqa: E402


def _fake_runner(calls, result=None, die_after=None):
    async def run(name, script, args=None, timeout=600):
        if die_after is not None and len(calls) >= die_after:
            raise KeyboardInterrupt("the container is gone")
        calls.append((name, script, list(args or []), timeout))
        return result or {"status": "success"}
    return run


def test_the_label_sync_is_a_child_process_with_its_own_run_row(monkeypatch):
    calls, rows = [], []
    monkeypatch.setattr(cron, "_verify_cron_secret", lambda a: None)
    monkeypatch.setattr(cron, "_run_script_async", _fake_runner(calls, {"status": "degraded", "stderr_tail": "x"}))
    monkeypatch.setattr(cron, "_record_tier_results", lambda tier, res, keys: rows.append((tier, dict(res))))
    out = asyncio.run(cron.cron_sync_authority_labels(authorization="x", nal="country", lang=None, limit=None))
    assert calls == [("authority_labels", "scripts/sync_eu_authority_labels.py", ["--nal", "country"], 1500)]
    assert rows == [("authority_labels", {"authority_labels": {"status": "degraded", "stderr_tail": "x"}})]
    assert out["status"] == "degraded" and (BACKEND / calls[0][1]).exists()


def test_the_daily_tier_records_each_job_as_it_ends(monkeypatch):
    calls, rows = [], []
    monkeypatch.setattr(cron, "_verify_cron_secret", lambda a: None)
    monkeypatch.setattr(cron, "_run_script_async", _fake_runner(calls, die_after=4))
    monkeypatch.setattr(cron, "_record_tier_results", lambda tier, res, keys: rows.extend(res))
    with pytest.raises(BaseException):
        asyncio.run(cron.cron_sync_daily(authorization="x"))
    recorded = set(cron._TENDERATOR_CHAIN + cron._DAILY_TIER_RECORDED)
    assert rows == [c[0] for c in calls if c[0] in recorded] and rows


def test_a_job_is_not_recorded_twice():
    rows = []
    real = cron._record_tier_results
    cron._record_tier_results = lambda tier, res, keys: rows.extend(res)
    try:
        results = cron._RecordedAsDone("daily", ("a",))
        results["a"] = {"status": "success"}
        results["b"] = {"status": "success"}
    finally:
        cron._record_tier_results = real
    assert rows == ["a"] and list(results.unrecorded()) == ["b"]


def test_the_amendment_sync_runs_in_a_child_and_a_dead_child_is_recorded(monkeypatch):
    from services.sync import freshness
    calls, rows = [], []
    monkeypatch.setattr(cron, "_run_script_async", _fake_runner(calls, {"status": "failed", "error": "timeout_3600s"}))
    monkeypatch.setattr(freshness, "record_run", lambda db, **kw: rows.append(kw))
    monkeypatch.setattr(amend, "SessionLocal", lambda: type("S", (), {"close": lambda self: None})())
    asyncio.run(amend._run_amendment_sync_in_a_child())
    assert calls[0][1] == "scripts/sync_ep_amendments.py" and (BACKEND / calls[0][1]).exists()
    assert rows[0]["source_key"] == "ep_amendments" and rows[0]["status"] == "failed"


def test_neither_sync_starts_in_the_daily_tiers_hours(monkeypatch):
    import cron_dispatch
    hours = [h for h in range(24)
             if any(label == "authority_labels" for label, _ in cron_dispatch.decide_tiers(
                 datetime.datetime(2027, 1, 5, h)))]
    assert hours == [17]
    jobs = []
    monkeypatch.setattr(amend, "_amendment_scheduler", None)
    monkeypatch.setattr(amend.AsyncIOScheduler, "add_job", lambda self, fn, **kw: jobs.append((fn, kw["trigger"])))
    monkeypatch.setattr(amend.AsyncIOScheduler, "start", lambda self: None)
    amend.start_amendment_sync_scheduler()
    fn, trigger = jobs[0]
    assert fn is amend._run_amendment_sync_in_a_child
    assert str(next(f for f in trigger.fields if f.name == "hour")) == "22"
    amend._amendment_scheduler = None


@pytest.mark.parametrize("route, tier, listed, kwargs", [
    ("cron_sync_hot_6h", "hot_6h", "_HOT_TIER_RECORDED", {"days": 2}),
    ("cron_sync_warm_12h", "warm_12h", "_WARM_TIER_RECORDED", {}),
    ("cron_sync_weekly", "weekly", "_WEEKLY_TIER_RECORDED", {}),
    ("cron_sync_monthly", "monthly", "_MONTHLY_TIER_RECORDED", {}),
])
def test_every_tier_has_written_its_rows_when_the_container_dies(monkeypatch, route, tier, listed, kwargs):
    """The daily tier has its own test above. A tier killed mid-run must leave the finished jobs' rows."""
    calls, done, rows = [], [], []
    keys = set(getattr(cron, listed))

    async def run(name, *args, **kw):
        if len([k for k in done if k in keys]) == 2:
            raise KeyboardInterrupt("the container is gone")
        done.append(name)
        return {"status": "success"}

    monkeypatch.setattr(cron, "_verify_cron_secret", lambda a: None)
    monkeypatch.setattr(cron, "_run_script_async", run)
    monkeypatch.setattr(cron, "_record_tier_results", lambda t, res, k: rows.extend((t, key) for key in res))
    with pytest.raises(BaseException):
        asyncio.run(getattr(cron, route)(authorization="x", **kwargs))
    assert rows == [(tier, k) for k in done if k in keys] and len(rows) == 2


@pytest.mark.parametrize("route, listed, kwargs", [
    ("cron_sync_hot_6h", "_HOT_TIER_RECORDED", {"days": 2}),
    ("cron_sync_warm_12h", "_WARM_TIER_RECORDED", {}),
    ("cron_sync_weekly", "_WEEKLY_TIER_RECORDED", {}),
    ("cron_sync_monthly", "_MONTHLY_TIER_RECORDED", {}),
])
def test_a_tier_that_ends_writes_each_listed_job_once(monkeypatch, route, listed, kwargs):
    rows = []

    async def run(name, *args, **kw):
        return {"status": "success"}

    monkeypatch.setattr(cron, "_verify_cron_secret", lambda a: None)
    monkeypatch.setattr(cron, "_run_script_async", run)
    monkeypatch.setattr(cron, "_record_tier_results", lambda t, res, keys: rows.extend(k for k in keys if k in res))
    asyncio.run(getattr(cron, route)(authorization="x", **kwargs))
    assert sorted(rows) == sorted(getattr(cron, listed))
