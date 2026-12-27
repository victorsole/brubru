"""A committee work run that reads no page is a failed run, not a successful empty one."""
import asyncio

import pytest

from services.scrapers.committee_work_sync_service import CommitteeWorkSyncService


def test_a_walled_source_fails_the_run(monkeypatch):
    service = CommitteeWorkSyncService(db=object())

    async def fetch(url, **kwargs):
        raise RuntimeError("HTTP 403")

    monkeypatch.setattr(service.scraper, "_fetch", fetch)
    with pytest.raises(RuntimeError, match=r"no committee work page could be read \(.*HTTP 403"):
        asyncio.run(service.sync_all(committees=["ENVI", "ITRE"], skip_existing=True))


def test_pages_without_an_item_fail_the_run_too(monkeypatch):
    service = CommitteeWorkSyncService(db=object())

    async def fetch(url, **kwargs):
        return "<html><body>Just a moment...</body></html>"

    monkeypatch.setattr(service.scraper, "_fetch", fetch)
    with pytest.raises(RuntimeError, match="0 failed"):
        asyncio.run(service.sync_all(committees=["ENVI"], skip_existing=True))
