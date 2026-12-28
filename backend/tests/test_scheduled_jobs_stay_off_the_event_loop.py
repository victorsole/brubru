"""B093 (27 Dec 2026): scheduled coroutines did synchronous work on the web server's event loop,
/health went unanswered for two minutes and Railway restarted the backend."""
import ast
import inspect
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

BACKEND = Path(__file__).resolve().parents[1]

# What a coroutine in api/cron.py may await: each leaves the loop free.
_CRON_MAY_AWAIT = {
    "_run_script_async", "run_in_threadpool", "asyncio.to_thread", "_asyncio.to_thread",
    "asyncio.sleep", "_asyncio.wait_for", "_wait_for_the_cellar_tiers", "_sync_service_child",
}


def _awaited(tree):
    return [ast.unparse(n.value.func) if isinstance(n.value, ast.Call) else ast.unparse(n.value)
            for n in ast.walk(tree) if isinstance(n, ast.Await)]


def test_cron_endpoints_await_only_what_leaves_the_loop_free():
    awaited = _awaited(ast.parse((BACKEND / "api" / "cron.py").read_text()))
    assert awaited, "nothing read"
    assert sorted(set(awaited) - _CRON_MAY_AWAIT) == []


def _scheduled(monkeypatch):
    """Every callable the in-app schedulers register, by starting them with add_job captured."""
    jobs = []
    monkeypatch.setattr(AsyncIOScheduler, "add_job", lambda self, fn, *a, **kw: jobs.append(fn))
    monkeypatch.setattr(AsyncIOScheduler, "start", lambda self, *a, **kw: None)
    from services import email_scheduler
    from services.rss import rss_scheduler
    from services.schedulers import (amendment_sync_scheduler, notification_scheduler,
                                     tender_match_scheduler)
    for module, start in ((email_scheduler, "start_email_scheduler"),
                          (amendment_sync_scheduler, "start_amendment_sync_scheduler"),
                          (notification_scheduler, "start_notification_scheduler"),
                          (tender_match_scheduler, "start_tender_match_scheduler")):
        for name, value in list(vars(module).items()):
            if name.startswith("_") and name.endswith("_scheduler") and not callable(value):
                monkeypatch.setattr(module, name, None)
        monkeypatch.setenv("ENABLE_IN_APP_SCHEDULERS", "true")
        getattr(module, start)()
    rss_scheduler.RSSScheduler().start()
    return jobs


def test_no_scheduled_coroutine_does_blocking_work(monkeypatch):
    jobs = _scheduled(monkeypatch)
    assert len(jobs) >= 12, [j.__name__ for j in jobs]
    blocking = {"SessionLocal", "query", "execute", "commit", "run", "process_source_feeds",
                "process_all_feeds", "cleanup_old_entries", "get_feed_health_report", "send", "sleep_sync"}
    bad = []
    for job in jobs:
        if not inspect.iscoroutinefunction(job):
            continue  # APScheduler runs a plain function in a thread
        tree = ast.parse(textwrap.dedent(inspect.getsource(job)))
        called = {(n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", ""))
                  for n in ast.walk(tree) if isinstance(n, ast.Call)}
        if called & blocking:
            bad.append((job.__name__, sorted(called & blocking)))
    assert bad == []


def test_the_child_runner_loads_every_service_and_its_models():
    """In a child nothing else has imported the models a relationship names."""
    code = (
        "import importlib, sys; sys.path.insert(0, '.');"
        "import scripts.run_scheduled_service as r;"
        "[importlib.import_module(m) for m in ("
        "'services.scrapers.oeil_sync_service', 'services.scrapers.eurlex_sync_service',"
        "'services.scrapers.texts_adopted_sync_service', 'services.scrapers.commission_doc_sync_service',"
        "'services.scrapers.committee_work_sync_service', 'services.analysis.legislative_journey_service')];"
        "from sqlalchemy.orm import configure_mappers; configure_mappers(); print(sorted(r.SERVICES))"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-1500:]
    assert "journey_precompute" in out.stdout


@pytest.mark.parametrize("endpoint,names", [
    ("cron_sync_oeil", ["oeil"]),
    ("cron_sync_all", ["oeil", "eurlex", "committee_work", "texts_adopted_rss", "commission_docs"]),
])
def test_the_endpoint_runs_its_services_as_child_processes(monkeypatch, endpoint, names):
    import asyncio
    from api import cron

    ran = []

    async def fake(name, script, args=None, timeout=0):
        ran.append((script, args[0]))
        return {"status": "success"}

    monkeypatch.setattr(cron, "_run_script_async", fake)
    monkeypatch.setattr(cron, "_verify_cron_secret", lambda a: None)
    asyncio.run(getattr(cron, endpoint)(authorization="x", days=2))
    assert ran == [("scripts/run_scheduled_service.py", n) for n in names]


def test_the_runner_exits_non_zero_when_its_service_raises(monkeypatch, capsys):
    from scripts import run_scheduled_service as r

    class Db:
        def close(self):
            pass

    async def boom(db, args):
        raise RuntimeError("source is down")

    monkeypatch.setattr(r, "SessionLocal", Db)
    monkeypatch.setitem(r.SERVICES, "oeil", boom)
    assert r.main(["oeil"]) == 1
    assert "[ERROR] oeil: RuntimeError: source is down" in capsys.readouterr().out


def test_a_failed_child_still_answers_500(monkeypatch):
    import asyncio
    from fastapi import HTTPException
    from api import cron

    async def fake(name, script, args=None, timeout=0):
        return {"status": "failed", "stderr_tail": "rc=1: [ERROR] boom"}

    monkeypatch.setattr(cron, "_run_script_async", fake)
    monkeypatch.setattr(cron, "_verify_cron_secret", lambda a: None)
    for call in (cron.cron_precompute_journeys(authorization="x", limit=1),
                 cron.cron_sync_eurlex(authorization="x", days=2)):
        with pytest.raises(HTTPException) as err:
            asyncio.run(call)
        assert err.value.status_code == 500 and "boom" in err.value.detail


def test_a_successful_childs_counts_reach_the_log_and_the_run_row(monkeypatch, caplog, tmp_path):
    """The counts were in a line the parent threw away on success."""
    import logging
    from api import cron
    from scripts import run_scheduled_service as r
    from services.sync import freshness

    line = r.count_line("oeil", {"added": 3, "updated": 5, "errors": [], "skipped": 7})
    assert line == "[OK] oeil: added=3 updated=5 skipped=7"
    child = tmp_path / "child.py"
    child.write_text(f"print('noise added=99')\nprint({line!r})\n")
    with caplog.at_level(logging.INFO):
        res = cron._run_script("oeil", str(child), timeout=60)
    assert res["status"] == "success" and res["added"] == 3 and res["updated"] == 5
    assert "[CRON] oeil: " + line in caplog.text and "noise" not in caplog.text

    rows = []

    class Db:
        def close(self):
            pass

    monkeypatch.setattr(cron, "SessionLocal", Db)
    monkeypatch.setattr(freshness, "record_run", lambda db, **kw: rows.append((kw["source_key"], kw["items_added"])))
    cron._record_tier_results("hot_6h", {"oeil": res, "eurlex": {"status": "success"}}, ("oeil", "eurlex"))
    assert rows == [("oeil", 3), ("eurlex", None)]
