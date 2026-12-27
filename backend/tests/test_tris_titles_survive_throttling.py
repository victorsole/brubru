"""The TRIS title refresh survives a throttled TRIS (20 Oct 2026).

refresh_tris_titles.py calls `TRISScraper._safe_notification` directly. The run state that
method and `_via_scrapedo` use (`uncertain_ids`, `paid_fetches`) was created only by the
new-notification sweep, so the first throttled id raised AttributeError, and the daily tier
recorded tris_titles failed on 17, 19 and 20 Oct (cron red: "twice in a row"). The existing
tests build the scraper with `__new__` and set the state by hand, so they could not see it:
these build it the way production does.
"""
import asyncio
import importlib
import pathlib
import sys
from types import SimpleNamespace

BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from services.scrapers.dg_grow.tris_scraper import TRISScraper  # noqa: E402


def test_the_refresh_records_a_throttled_run_as_degraded_not_failed(monkeypatch, capsys):
    mod = importlib.import_module("scripts.refresh_tris_titles")
    rows = [SimpleNamespace(notification_number=n, title="Lufttüchtigkeitshinweis Nr. 40B der Behörde",
                            source_url=f"https://technical-regulation-information-system.ec.europa.eu/en/notification/{n}")
            for n in (27990, 27991)]

    class _Conn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, q): return rows

    class _Session:
        def __init__(self, engine): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def commit(self): raise AssertionError("nothing to write")

    tris = TRISScraper()

    async def refused(plan):
        yield {"type": "end", "throttled": True, "stopped_at": plan["ids"][0]}
    tris._run_spider = refused
    sync = importlib.import_module("services.scrapers.dg_grow.dg_grow_sync_service")
    monkeypatch.setattr(sync, "DGGrowSyncService", lambda db: SimpleNamespace(tris=tris))
    monkeypatch.setattr(mod, "create_engine", lambda url, **kw: SimpleNamespace(connect=_Conn))
    monkeypatch.setattr(mod, "Session", _Session)
    monkeypatch.setattr(mod, "_db_url", lambda: "postgresql://unused")

    assert asyncio.run(mod.run(apply=True, limit=30, max_seconds=240)) == 0
    out = capsys.readouterr().out
    degraded = [ln for ln in out.splitlines() if ln.startswith("[SYNC_STATUS] degraded:")]
    assert degraded and "rate limited (429)" in degraded[-1] and "read 0" in degraded[-1]
    # Not a time-budget stop: two of those in a row are red, a throttled TRIS is not.
    from services.sync.freshness import BUDGET_STOP
    assert BUDGET_STOP not in degraded[-1]
