"""The TBT list is retried when the site is slow, never when it says no."""
from __future__ import annotations

import asyncio

import pytest

from services.scrapers.dg_grow.tbt_scraper import ScraperError, TBTScraper


class _Refusal(Exception):
    def __init__(self, status):
        self.status = status


@pytest.mark.parametrize("status,tries", [(403, 1), (429, 1), (500, 3), (None, 3)])
def test_tries_by_answer(monkeypatch, status, tries):
    scraper = TBTScraper()
    scraper.RETRY_PAUSE_SECONDS = 0
    asked = []

    async def fetch(url, **_):
        asked.append(url)
        raise ScraperError("no page") from (_Refusal(status) if status else TimeoutError())

    monkeypatch.setattr(scraper, "_fetch", fetch)
    assert asyncio.run(scraper.get_latest_eu_notifications(limit=5)) == []
    assert len(asked) == tries
    assert scraper.refused
