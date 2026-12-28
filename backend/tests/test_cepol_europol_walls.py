"""Both readers swallowed every error, the guard's SourceBlocked included: a walled or unread run
returned [] and was recorded as a success, and after a wall on one item the next was still asked
for (28 Dec 2026)."""
import importlib

import pytest

from services.scrapers.economy_common import SourceBlocked

PATHS = {"cepol": "/newsroom/news/", "europol": "/media-press/newsroom/news/"}


def _listing(body):
    return "".join(f'<article><a href="{PATHS[body]}a-story-number-{i}">A long enough headline {i}</a>'
                   f'<time>1 December 2026</time></article>' for i in range(3))


class _Page:
    listing = ""

    async def wait_for_timeout(self, ms):
        pass

    async def content(self):
        return _Page.listing


class _Ctx:
    async def new_page(self):
        return _Page()


class _Browser:
    async def new_context(self, **kw):
        return _Ctx()

    async def close(self):
        pass


class _Playwright:
    async def __aenter__(self):
        class P:
            class chromium:
                @staticmethod
                async def launch(**kw):
                    return _Browser()
        return P()

    async def __aexit__(self, *a):
        return False


def _setup(monkeypatch, body, goto):
    mod = importlib.import_module(f"services.scrapers.economy_{body}")
    import playwright.async_api as api

    async def nothing(ctx):
        pass

    monkeypatch.setattr(_Page, "listing", _listing(body))
    monkeypatch.setattr(api, "async_playwright", lambda: _Playwright())
    monkeypatch.setattr(mod, "refuse_challenges", nothing)
    monkeypatch.setattr(mod, "goto_or_stop", goto)
    return mod


@pytest.mark.parametrize("body", ["cepol", "europol"])
def test_an_unread_listing_is_a_failed_run_not_an_empty_one(monkeypatch, body):
    async def goto(page, url, **kw):
        raise TimeoutError("no answer")

    mod = _setup(monkeypatch, body, goto)
    with pytest.raises(TimeoutError):
        getattr(mod, f"ingest_{body}_news")(fetch_bodies=False)


@pytest.mark.parametrize("body,kind", [("cepol", "news"), ("cepol", "topics"),
                                       ("europol", "news"), ("europol", "topics")])
def test_the_first_wall_ends_the_run(monkeypatch, body, kind):
    asked = []

    async def goto(page, url, **kw):
        asked.append(url)
        if kind == "topics" or "story-" in url:
            raise SourceBlocked(f"{url}: a check page")

    mod = _setup(monkeypatch, body, goto)
    with pytest.raises(SourceBlocked):
        getattr(mod, f"ingest_{body}_{kind}")(fetch_bodies=True)
    assert len(asked) == (2 if kind == "news" else 1)
