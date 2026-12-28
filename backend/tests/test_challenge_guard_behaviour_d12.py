"""D12 behaviour the source-reading guard tests cannot see (coordinator, 28 Dec 2026).

1. refuse_challenges registers a route that ABORTS every challenge script, async and sync.
2. The shared WafBrowserFetcher, told to refuse, stops at a wall: it names the run degraded and
   returns no page, so a caller (EDPS, ECB, ESRB listings) parses nothing from a check.
"""
import asyncio
from types import SimpleNamespace

from services.scrapers import challenge_guard as g
from services.scrapers.waf_browser_fetcher import WafBrowserFetcher


class _Route:
    def __init__(self):
        self.aborted = False

    def abort(self):
        self.aborted = True


class _SyncCtx:
    def __init__(self):
        self.routes = []
        self.pages = []

    def route(self, pattern, handler):
        self.routes.append((pattern, handler))

    def new_page(self):
        page = _SyncPage(self)
        self.pages.append(page)
        return page


class _AsyncCtx(_SyncCtx):
    async def route(self, pattern, handler):
        self.routes.append((pattern, handler))


def _aborts(ctx):
    [(pattern, handler)] = ctx.routes
    assert pattern is g.CHALLENGE_SCRIPTS
    route = _Route()
    handler(route)
    return route.aborted


def test_the_async_guard_aborts_challenge_scripts():
    ctx = _AsyncCtx()
    asyncio.run(g.refuse_challenges(ctx))
    assert _aborts(ctx)


def test_the_sync_guard_aborts_challenge_scripts():
    ctx = _SyncCtx()
    g.refuse_challenges_sync(ctx)
    assert _aborts(ctx)


class _SyncPage:
    def __init__(self, ctx, status=202, html="<html><title>x</title></html>"):
        self.context, self.status, self.html, self.url = ctx, status, html, ""
        self.waited = False

    def goto(self, url, **kw):
        self.url = url
        return SimpleNamespace(status=self.status, headers={})

    def content(self):
        return self.html

    def wait_for_timeout(self, ms):
        self.waited = True       # the old path waited here for the challenge to clear

    def wait_for_load_state(self, *a, **k):
        pass

    def title(self):
        return "x"

    def inner_text(self, sel):
        return "challenge page text"

    def evaluate(self, *a, **k):
        return None

    def close(self):
        pass


def _fetcher(refuse: bool) -> WafBrowserFetcher:
    f = WafBrowserFetcher(refuse_challenges=refuse)
    f._ctx = _SyncCtx()
    return f


def test_the_refusing_fetcher_stops_at_a_202_and_marks_the_run(capsys):
    f = _fetcher(True)
    res = f.fetch("https://www.edps.europa.eu/press-publications/press-news/news_en")
    assert not res.html and res.error and "SourceBlocked" in res.error
    assert not f._ctx.pages[0].waited
    assert "[SYNC_STATUS] degraded: browser read stopped at a wall (HTTP 202)" in capsys.readouterr().out


def test_the_fetcher_not_told_to_refuse_is_unchanged(capsys):
    f = _fetcher(False)
    f.fetch("https://example.europa.eu/")
    assert f._ctx.pages[0].waited
    assert "degraded" not in capsys.readouterr().out
