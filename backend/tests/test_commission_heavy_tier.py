"""Each commission dataset leaves its own run row, and one failure shows (27 Dec 2026).

The tier's own row was `success` when any one of six types worked: the run of 27 December read
RASFF, EBTI and expert groups, not state aid, and recorded success. Calls the tier's real job with
the script runner and the run recorder replaced."""
import asyncio
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from api import cron  # noqa: E402
from scripts import sync_economy  # noqa: E402
from services.sync import freshness  # noqa: E402


class _Db:
    def close(self): pass


def _run(monkeypatch, failing=()):
    calls, rows = [], []

    async def runner(name, script, args=None, timeout=600):
        calls.append((name, script, args))
        return {"status": "failed", "stderr_tail": "boom"} if name in failing else {"status": "success"}

    monkeypatch.setattr(cron, "_run_script_async", runner)
    monkeypatch.setattr(cron, "SessionLocal", _Db)
    monkeypatch.setattr(freshness, "record_run", lambda db, **k: rows.append(k))
    asyncio.run(cron._run_commission_heavy_bg())
    return calls, rows


def test_every_dataset_has_its_own_row_and_its_script(monkeypatch):
    calls, rows = _run(monkeypatch)
    keys = [r["source_key"] for r in rows]
    for t in ("rasff_notification", "tariff_ruling", "tariff_code", "funding_recipient", "expert_group",
              "state_aid_case", "dma_case"):
        assert f"commission_{t}" in keys
    assert keys[-2:] == ["fts_commitments", "cron_dispatch"] and rows[-1]["status"] == "success"
    by_name = {n: (s, a) for n, s, a in calls}
    assert by_name["commission_dma_case"] == ("scripts/sync_competition_cases.py", ["--type", "dma_case", "--apply"])
    assert "--fail-on-error" in by_name["commission_tariff_ruling"][1]


def test_one_failure_degrades_the_tier_and_names_it(monkeypatch):
    _, rows = _run(monkeypatch, failing=("commission_state_aid_case",))
    row = {r["source_key"]: r for r in rows}
    assert row["commission_state_aid_case"]["status"] == "failed"
    assert row["cron_dispatch"]["status"] == "degraded"
    assert "commission_state_aid_case: boom" in row["cron_dispatch"]["error"]


def test_the_committees_register_has_a_daily_job(monkeypatch):
    assert "commission_comitology_committee" in cron._DAILY_TIER_RECORDED


class _Chunked:
    def __init__(self, **k): pass
    def close(self): pass
    def rollback(self): pass


@pytest.mark.parametrize("outcome", ["empty", "raises", "reads"])
def test_fail_on_error_exits_1_unless_something_was_read(monkeypatch, outcome):
    def run_one(db, body, itype, **k):
        if outcome == "raises":
            raise RuntimeError("source down")
        return 0 if outcome == "empty" else 3

    monkeypatch.setattr(sync_economy, "ChunkedDb", _Chunked)
    monkeypatch.setattr(sync_economy, "_run_one", run_one)
    monkeypatch.setattr(sys, "argv", ["x", "--body", "commission", "--type", "tariff_ruling", "--fail-on-error"])
    if outcome == "reads":
        sync_economy.main()
    else:
        with pytest.raises(SystemExit) as stop:
            sync_economy.main()
        assert stop.value.code == 1


@pytest.mark.parametrize("item_type", ["geographical_indication", "third_country_gi"])
def test_the_gi_registers_have_a_weekly_job_that_fails_on_an_empty_read(monkeypatch, item_type):
    calls, rows = _run(monkeypatch)
    by_name = {n: (s, a) for n, s, a in calls}
    script, args = by_name[f"commission_{item_type}"]
    assert script == "scripts/sync_economy.py"
    assert args[:4] == ["--body", "commission", "--type", item_type] and "--fail-on-error" in args
    assert ("commission", item_type) in sync_economy.INGESTORS
