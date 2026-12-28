"""Both FTS years held are loaded, and a file that cannot be read fails the run.

27 Dec 2026: the weekly job read only the latest file, so 556 rows the Commission added to the
2024 file were never loaded, and an unreadable file listed nothing and read success."""
import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from api import cron  # noqa: E402
from services.scrapers import commission_funding as cf  # noqa: E402


def test_an_unreadable_file_raises(monkeypatch):
    monkeypatch.setattr(cf, "read_fts_file", lambda year=None: None)
    with pytest.raises(RuntimeError, match="FTS file could not be read"):
        cf.ingest_eu_funding_recipients()


def test_the_previous_year_job_reads_the_file_of_two_years_ago(monkeypatch):
    import sync_economy as se
    asked = []
    monkeypatch.setattr(cf, "read_fts_file", lambda year=None: asked.append(year))
    monkeypatch.setitem(se.INGESTORS, ("commission", "funding_recipient"), cf.ingest_eu_funding_recipients)
    monkeypatch.setattr(se, "_FAILED", [])
    monkeypatch.setattr(se, "ChunkedDb", lambda **kw: SimpleNamespace(rollback=lambda: None, close=lambda: None))
    monkeypatch.setattr(sys, "argv", ["x", "--body", "commission", "--type", "funding_recipient",
                                      "--no-bodies", "--fail-on-error", "--fts-previous-year"])
    with pytest.raises(SystemExit) as stop:
        se.main()
    assert stop.value.code == 1 and asked == [datetime.now(timezone.utc).year - 2]


def test_the_weekly_heavy_tier_loads_both_years_before_the_columns(monkeypatch):
    jobs = []

    async def run(key, script, args, timeout=None):
        jobs.append((key, args))
        return {"status": "success"}
    monkeypatch.setattr(cron, "_run_script_async", run)
    monkeypatch.setattr(cron, "_record_tier_results", lambda *a, **k: None)
    monkeypatch.setattr(cron, "SessionLocal", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr("services.sync.freshness.record_run", lambda *a, **k: None)
    asyncio.run(cron._run_commission_heavy_bg())
    keys = [k for k, _ in jobs]
    assert dict(jobs)["commission_funding_recipient_previous"][-1] == "--fts-previous-year"
    assert keys.index("fts_commitments") > keys.index("commission_funding_recipient_previous")
