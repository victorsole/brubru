"""D12 (B151): Europe's Rail news and IHI topic pages are read as ourselves, never as Chrome, and no
browser is started for them."""
import sys

import pytest

from services.scrapers import economy_common as ec
from services.scrapers import economy_ihi, economy_rail


class _Page:
    status_code, headers, content = 200, {}, b""

    def __init__(self, text, url):
        self.text, self.url = text, url


@pytest.fixture
def site(monkeypatch):
    agents = []

    def get(url, headers=None, **kw):
        agents.append(headers["User-Agent"])
        if "wp-json" in url:
            return _Page("[]", url)
        return _Page("<html><body><main><h1>About IHI</h1><p>" + "partnership research " * 30 + "</p></main></body></html>", url)

    ec.reset_refusals()
    monkeypatch.setattr(ec.requests, "get", get)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)       # a browser would raise
    return agents


def test_rail_news_with_no_post_is_a_failure_and_no_browser_starts(site):
    with pytest.raises(RuntimeError, match="no post"):
        economy_rail.ingest_rail_news(fetch_bodies=False)
    assert site and all("BrubruBot" in a and "Chrome" not in a for a in site)


def test_ihi_topics_are_plain_pages_read_as_ourselves(site):
    items = economy_ihi.ingest_ihi_topics()
    assert len(items) == len(economy_ihi._TOPIC_PATHS) and items[0].title == "About IHI" and items[0].body_txt
    assert all("BrubruBot" in a and "Chrome" not in a for a in site)
    assert "Chrome" not in economy_ihi._UA
