"""A plain headless Chromium for the few www.europarl.europa.eu reads that need one.

Decision of 27 December 2026: the minutes and Member-page jobs use an ordinary desktop
browser user agent, and only on pages that show no check. So this does nothing else: no
stealth, no fingerprint changes, no challenge solving, no proxies, no retries. Anything that
is not the page or the PDF asked for (a 202 or 405 challenge, a 403, another file where a
PDF is expected) raises `Walled`, and the caller stops reading that source for the run.

One request every two seconds, robots.txt respected. Each call runs in its own thread,
because Playwright's synchronous API refuses to start inside an asyncio loop.
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from services.scrapers.user_agent import BROWSER_UA

PACE_SECONDS = 2.0
_lock = threading.Lock()
_last = 0.0
_rules: dict[str, list[tuple[bool, re.Pattern, int]]] = {}
_HUMAN_CHECK = ("confirm you are human", "captcha", "request could not be satisfied")


class Walled(RuntimeError):
    """The site answered with something other than what was asked for."""


def parse_robots(text: str) -> list[tuple[bool, re.Pattern, int]]:
    """The (allowed, path pattern, length) rules of the `User-agent: *` group."""
    rules, ours, in_header = [], False, False
    for line in text.splitlines():
        key, _, value = line.split("#", 1)[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            ours = (ours and in_header) or value == "*"
            in_header = True
            continue
        in_header = False
        if ours and key in ("allow", "disallow") and value:
            body = re.escape(value.rstrip("$")).replace(r"\*", ".*")
            rules.append((key == "allow", re.compile(body + ("$" if value.endswith("$") else "")), len(value)))
    return rules


def allowed(rules, url: str) -> bool:
    parts = urlsplit(url)
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    hits = [(length, ok) for ok, pattern, length in rules if pattern.match(path)]
    return max(hits)[1] if hits else True


def _pace() -> None:
    global _last
    with _lock:
        wait = PACE_SECONDS - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()


def _check_robots(context, url: str) -> None:
    host = urlsplit(url).netloc
    if host not in _rules:
        _pace()
        response = context.request.get(f"https://{host}/robots.txt", timeout=60000)
        if response.status != 200:
            raise Walled(f"robots.txt of {host} answered {response.status}")
        _rules[host] = parse_robots(response.body().decode("utf-8", "replace"))
    if not allowed(_rules[host], url):
        raise Walled(f"robots.txt disallows {url}")


def _in_browser(work, url: str):
    def run():
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
            try:
                context = browser.new_context(user_agent=BROWSER_UA)
                _check_robots(context, url)
                _pace()
                return work(context)
            finally:
                browser.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(run).result()


def get_pdf(url: str) -> bytes:
    def work(context):
        response = context.request.get(url, timeout=90000)
        if response.status == 404:
            raise FileNotFoundError(f"404 for {url}")
        body = response.body() if response.status == 200 else b""
        if body[:4] != b"%PDF":
            raise Walled(f"no PDF at {url}: status {response.status}")
        return body

    return _in_browser(work, url)


def get_page(url: str) -> str:
    """The HTML of a page that answered 200 and shows no check."""
    def work(context):
        page = context.new_page()
        response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
        status = response.status if response else None
        if status == 404:
            raise FileNotFoundError(f"404 for {url}")
        if status != 200:
            raise Walled(f"{url} answered {status}")
        page.wait_for_timeout(2000)
        html = page.content()
        if any(marker in f"{page.title()} {html[:4000]}".lower() for marker in _HUMAN_CHECK):
            raise Walled(f"human check on {url}")
        return html

    return _in_browser(work, url)
