"""D12 (28 Dec 2026) for browser readers: a human or proof-of-work check is never solved.

Two halves. `refuse_challenges(ctx)` aborts the challenge's own script, so the browser cannot run it
even on the way to being detected. `goto_or_stop(page, url)` navigates and, if what came back is a
refusal or a check, prints the degraded line and raises SourceBlocked, so nothing of that page is
read or stored. Rendering a page that shows no check is unchanged.
"""
from __future__ import annotations

import re

from services.scrapers.agency_consultations import CHECK_ADDRESS, _HUMAN_CHECK, _degraded
from services.scrapers.economy_common import SourceBlocked

CHALLENGE_SCRIPTS = re.compile(
    r"\.awswaf\.com/|/\.within\.website/|/_fs-ch-|_Incapsula_Resource"
    r"|/cdn-cgi/challenge-platform/.*orchestrate|challenges\.cloudflare\.com/")
_WALL_STATUSES = (202, 403, 429, 503)


def _wall(resp, url: str, html: str) -> str | None:
    """Why this navigation hit a wall, or None. resp may be None (same-page navigation)."""
    if resp is not None:
        if resp.status in _WALL_STATUSES:
            return f"HTTP {resp.status}"
        if resp.headers.get("x-amzn-waf-action"):
            return "AWS WAF challenge"
    if CHECK_ADDRESS.search(url.split("?")[0]):
        return "sent to a challenge page"
    if _HUMAN_CHECK.search(html[:20000]):
        return "a human or proof-of-work check"
    return None


def _stop(url: str, why: str):
    _degraded(f"browser read stopped at a wall ({why}): {url}")
    raise SourceBlocked(f"{url}: {why}")


async def refuse_challenges(ctx) -> None:
    await ctx.route(CHALLENGE_SCRIPTS, lambda route: route.abort())


def refuse_challenges_sync(ctx) -> None:
    ctx.route(CHALLENGE_SCRIPTS, lambda route: route.abort())


def _already(page, url: str) -> None:
    """Once a browser session has met a wall it asks for nothing more."""
    why = getattr(page.context, "brubru_walled", None)
    if why:
        raise SourceBlocked(f"{url}: not requested, {why}")


async def goto_or_stop(page, url: str, **kwargs):
    _already(page, url)
    resp = await page.goto(url, **kwargs)
    why = _wall(resp, page.url, await page.content())
    if why:
        page.context.brubru_walled = why
        _stop(url, why)
    return resp


def goto_or_stop_sync(page, url: str, **kwargs):
    _already(page, url)
    resp = page.goto(url, **kwargs)
    why = _wall(resp, page.url, page.content())
    if why:
        page.context.brubru_walled = why
        _stop(url, why)
    return resp
