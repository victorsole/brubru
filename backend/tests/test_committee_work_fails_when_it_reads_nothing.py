"""A committee work run that reads nothing is never a success: degraded when the site walls it,
failed when its pages open and hold nothing."""
import asyncio

import pytest

from services.scrapers.committee_work_sync_service import CommitteeWorkSyncService


def _service(monkeypatch, answer):
    service = CommitteeWorkSyncService(db=object())

    async def fetch(url, **kwargs):
        if isinstance(answer, str):
            return answer
        raise answer(url)

    monkeypatch.setattr(service.scraper, "_fetch", fetch)
    return service


@pytest.mark.parametrize("refusal", ["HTTP 403: Forbidden", "anti-bot interstitial served for x"])
def test_a_walled_source_is_degraded_and_the_wall_is_named(monkeypatch, refusal, capsys, tmp_path):
    service = _service(monkeypatch, lambda url: RuntimeError(refusal))
    result = asyncio.run(service.sync_all(committees=["ENVI", "ITRE"], skip_existing=True))
    assert result["added"] == 0 and result["degraded"].startswith("D12:") and refusal in result["degraded"]
    # The service runs in a child process (scripts/run_scheduled_service.py, B093): the child
    # prints the wall as a [SYNC_STATUS] line and api/cron records the run as degraded.
    from api import cron
    from scripts import run_scheduled_service as runner

    class Db:
        def close(self):
            pass

    async def job(db, args):
        return result

    monkeypatch.setattr(runner, "SessionLocal", Db)
    monkeypatch.setitem(runner.SERVICES, "committee_work", job)
    assert runner.main(["committee_work"]) == 0
    printed = capsys.readouterr().out
    assert f"[SYNC_STATUS] degraded: {result['degraded']}" in printed.splitlines()
    child = tmp_path / "child.py"
    child.write_text("".join(f"print({line!r})\n" for line in printed.splitlines()))
    run = cron._run_script("committee_work", str(child), [], timeout=60)
    assert run["status"] == "degraded" and result["degraded"] in run["stderr_tail"]


def test_a_server_error_still_fails_the_run(monkeypatch):
    service = _service(monkeypatch, lambda url: RuntimeError("HTTP 500: boom"))
    with pytest.raises(RuntimeError, match=r"no committee work page could be read \(.*HTTP 500"):
        asyncio.run(service.sync_all(committees=["ENVI"], skip_existing=True))


def test_open_pages_without_an_item_fail_the_run(monkeypatch):
    service = _service(monkeypatch, "<html><body>No documents</body></html>")
    with pytest.raises(RuntimeError, match="0 failed"):
        asyncio.run(service.sync_all(committees=["ENVI"], skip_existing=True))
