"""28 Dec 2026: Eurofound answered 429 and the snapshot returned nothing, as a success."""
import contextlib

import pytest

from services.scrapers import economy_eurofound as ef
from services.scrapers.economy_common import SourceBlocked, take_partial_reads

PATHS = ["/en/topic/a", "/en/topic/b", "/en/topic/c"]


class _Page:
    url = "about:blank"

    async def wait_for_timeout(self, ms): pass

    async def content(self):
        return "<main><h1>A topic title</h1><p>Text.</p></main>"


class _Obj:
    async def new_context(self, **k): return self
    async def new_page(self): return _Page()
    async def route(self, *a): pass
    async def close(self): pass


def _run(monkeypatch, outcomes):
    seen = []

    @contextlib.asynccontextmanager
    async def fake():
        class _P:
            class chromium:
                @staticmethod
                async def launch(**k):
                    return _Obj()
        yield _P()

    async def goto(page, url, **k):
        seen.append(url)
        got = outcomes[len(seen) - 1]
        if isinstance(got, Exception):
            raise got
        return type("R", (), {"status": got})()

    import playwright.async_api
    monkeypatch.setattr(playwright.async_api, "async_playwright", fake)
    monkeypatch.setattr(ef, "goto_or_stop", goto)
    monkeypatch.setattr(ef, "_TOPIC_PATHS", PATHS)
    take_partial_reads()
    return seen, ef.ingest_eurofound_topics(fetch_bodies=False)


def test_a_wall_on_the_first_page_is_raised(monkeypatch):
    with pytest.raises(SourceBlocked):
        _run(monkeypatch, [SourceBlocked("429")])


def test_a_later_wall_keeps_what_was_read_asks_no_more_and_says_so(monkeypatch):
    seen, items = _run(monkeypatch, [200, SourceBlocked("429"), 200])
    assert len(items) == 1 and len(seen) == 2
    assert "stopped at a wall" in take_partial_reads()[0]


def test_nothing_readable_is_a_failure(monkeypatch):
    with pytest.raises(RuntimeError):
        _run(monkeypatch, [404, TimeoutError(), 404])
