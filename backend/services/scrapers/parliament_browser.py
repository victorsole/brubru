"""Plain requests under a browser name for the www.europarl.europa.eu reads that refuse ours.

Decision of 27 December 2026 (D12), extended on 30 December 2026: Parliament's CloudFront
answers 403 to our own name (BrubruBot) and to no name at all, on committee pages, Member pages,
the press room and committee minutes PDFs, and serves them to an ordinary desktop browser name
with no check. So these reads send that name and nothing else: no headless browser, no stealth,
no fingerprint changes, no challenge solving, no proxies, no retries. Anything that is not the
page or the PDF asked for (a 202 or 405 challenge, a 403, another file where a PDF is expected,
a page that asks to confirm a human) raises `Walled`, and the caller stops reading that source
for the run.

Until 30 December 2026 this drove a headless Chromium. Parliament shows a headless browser a
check (HTTP 202 on the minutes PDFs, from Railway) while a plain request with the same name gets
the file: the browser was what made us look like a bot. Nothing here runs a page's scripts.
(Every normal Parliament page loads AWS's challenge script, so its name is not a sign of a check;
the challenge page itself carries "gokuProps".)

One request every two seconds, robots.txt respected (the `User-agent: *` rules).
"""
from __future__ import annotations

import re
import threading
import time
from urllib.parse import urlsplit

import requests

from services.scrapers.user_agent import BROWSER_UA

PACE_SECONDS = 2.0
_lock = threading.Lock()
_last = 0.0
_rules: dict[str, list[tuple[bool, re.Pattern, int]]] = {}
_HUMAN_CHECK = ("confirm you are human", "captcha", "request could not be satisfied", "gokuprops")
HEADERS = {"User-Agent": BROWSER_UA, "Accept-Language": "en"}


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


def _get(url: str, timeout: int) -> requests.Response:
    _pace()
    return requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)


def _check_robots(url: str) -> None:
    host = urlsplit(url).netloc
    if host not in _rules:
        response = _get(f"https://{host}/robots.txt", 60)
        if response.status_code != 200:
            raise Walled(f"robots.txt of {host} answered {response.status_code}")
        _rules[host] = parse_robots(response.text)
    if not allowed(_rules[host], url):
        raise Walled(f"robots.txt disallows {url}")


def get_pdf(url: str) -> bytes:
    _check_robots(url)
    response = _get(url, 90)
    if response.status_code == 404:
        raise FileNotFoundError(f"404 for {url}")
    body = response.content if response.status_code == 200 else b""
    if body[:4] != b"%PDF":
        raise Walled(f"no PDF at {url}: status {response.status_code}")
    return body


def get_page(url: str) -> str:
    """The HTML of a page that answered 200 and shows no check."""
    _check_robots(url)
    response = _get(url, 60)
    if response.status_code == 404:
        raise FileNotFoundError(f"404 for {url}")
    if response.status_code != 200 or not response.text.strip():
        raise Walled(f"{url} answered {response.status_code}")
    html = response.text
    title = (re.search(r"(?is)<title>(.*?)</title>", html) or [None, ""])[1]
    if any(marker in f"{title} {html[:4000]}".lower() for marker in _HUMAN_CHECK):
        raise Walled(f"human check on {url}")
    return html
