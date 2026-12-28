"""A news page that was read but gave no item is a failure named on the run, not a quiet zero."""
import asyncio
import sys
from types import SimpleNamespace

import pytest

from services.scrapers import economy_edps as edps, economy_ihi as ihi
from services.scrapers.economy_common import SourceBlocked

CARD = ('<article class="node node--type-edpsweb-page node--view-mode-full"><h1 class="node__title">A person</h1>'
        '<article class="node node--type-edpsweb-news node--view-mode-teaser"><div class="edps-card-date">'
        '<div class="field--name-field-edpsweb-date"><span>22</span> <span>DEC</span> <span>2026</span></div></div>'
        '<div class="edps-card-title"><h2><a class="edps-card-title-link" href="/press-news/news/2026/an-opinion">'
        'An opinion is published</a></h2></div></article></article>')


def test_an_edps_card_is_read_and_the_page_wrapper_is_not(monkeypatch):
    monkeypatch.setattr(edps, "_fetch", lambda url: CARD)
    [item] = edps.ingest_edps_news(fetch_bodies=False)
    assert item.title == "An opinion is published" and item.public_url.endswith("/an-opinion")
    assert str(item.document_date.date()) == "2026-12-22"


def test_edps_news_with_nothing_parsed_raises_and_names_the_run(monkeypatch, capsys):
    monkeypatch.setattr(edps, "_fetch", lambda url: "<html><title>News</title><p>redesigned</p></html>")
    with pytest.raises(RuntimeError, match="0 items"):
        edps.ingest_edps_news(fetch_bodies=False)
    assert "[SYNC_STATUS] degraded: edps news" in capsys.readouterr().out


def test_an_edps_wall_stays_a_wall(monkeypatch):
    def blocked(url):
        raise SourceBlocked("wall")
    monkeypatch.setattr(edps, "_fetch", blocked)
    with pytest.raises(SourceBlocked):
        edps.ingest_edps_news(fetch_bodies=False)


def _browser(monkeypatch, html):
    class Browser:
        async def new_context(self, **kw):
            return SimpleNamespace(new_page=self._page, route=self._route)

        async def _page(self):
            return object()

        async def _route(self, *a):
            pass

        async def close(self):
            pass

    class PW:
        async def __aenter__(self):
            async def launch(**kw):
                return Browser()
            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))

        async def __aexit__(self, *a):
            return False

    async def render(page, url, **kw):
        return html
    monkeypatch.setitem(sys.modules, "playwright.async_api", SimpleNamespace(async_playwright=PW))
    monkeypatch.setattr(ihi, "_render", render)


def test_ihi_news_with_nothing_parsed_raises_and_names_the_run(monkeypatch, capsys):
    _browser(monkeypatch, '<a href="/about-ihi">About the undertaking</a>')
    with pytest.raises(RuntimeError, match="0 items"):
        ihi.ingest_ihi_news(fetch_bodies=False)
    assert "[SYNC_STATUS] degraded: ihi news" in capsys.readouterr().out


def test_ihi_news_parsed_or_not_read_at_all_does_not_raise(monkeypatch, capsys):
    _browser(monkeypatch, '<a href="/news/a-long-enough-slug">A news headline of the day</a>')
    assert len(ihi.ingest_ihi_news(fetch_bodies=False)) == 1
    _browser(monkeypatch, None)           # a wall or an unreachable page: named by the fetch, not here
    assert ihi.ingest_ihi_news(fetch_bodies=False) == []
    assert "0 items" not in capsys.readouterr().out
