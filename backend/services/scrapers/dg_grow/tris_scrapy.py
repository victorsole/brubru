"""The TRIS fetcher: one Scrapy crawl, one request at a time.

Runs as its own process (`python -m services.scrapers.dg_grow.tris_scrapy`) because Twisted's
reactor cannot be restarted inside the sync job. It reads a plan as JSON on stdin and writes one
JSON line per notification on stdout, then a final "end" line. Logs go to stderr.

How it behaves towards TRIS: robots.txt is obeyed, one request at a time per domain, at least a
second apart with AutoThrottle, under Brubru's own user agent, never through a proxy. A 429 is
waited out (Retry-After when sent); if it persists the crawl ends as throttled. A 403 ends it as
blocked. TRIS answers 500 for an id that does not exist, which is a miss.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

import scrapy
from scrapy.crawler import CrawlerProcess

from services.scrapers.user_agent import BOT_UA

BASE_URL = "https://technical-regulation-information-system.ec.europa.eu"
BACKOFF = (60, 120, 240)   # seconds, when a 429 carries no Retry-After
MAX_WAIT = 600             # a longer Retry-After ends the run instead
MIN_DELAY = 1.0
MISS_STATUSES = (404, 500)

SETTINGS = {
    "USER_AGENT": BOT_UA,
    "ROBOTSTXT_OBEY": True,
    "CONCURRENT_REQUESTS": 1,
    "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
    "DOWNLOAD_DELAY": 3.0,
    "AUTOTHROTTLE_ENABLED": True,
    "AUTOTHROTTLE_START_DELAY": 3.0,
    "AUTOTHROTTLE_TARGET_CONCURRENCY": 1.0,
    "AUTOTHROTTLE_MAX_DELAY": 60.0,
    "DOWNLOAD_TIMEOUT": 60,
    "RETRY_ENABLED": True,
    "RETRY_TIMES": 2,
    "RETRY_HTTP_CODES": [408, 502, 503, 504],   # 429 is waited out by the spider, Retry-After honoured
    "HTTPPROXY_ENABLED": False,
    "TELNETCONSOLE_ENABLED": False,
    "LOG_LEVEL": "WARNING",
    "TWISTED_REACTOR": "twisted.internet.asyncioreactor.AsyncioSelectorReactor",
}


def retry_after_seconds(value: str | None, attempt: int) -> float:
    """Seconds to wait after a 429: the header (a number or a date), else the back-off step."""
    text = (value or "").strip()
    if text.isdigit():
        return max(float(text), MIN_DELAY)
    if text:
        try:
            return max((parsedate_to_datetime(text) - datetime.now(timezone.utc)).total_seconds(), MIN_DELAY)
        except (TypeError, ValueError):
            pass
    return float(BACKOFF[min(attempt, len(BACKOFF) - 1)])


class Walk:
    """Which id to read next. New ids upwards from the frontier until `miss_limit` in a row do not
    exist, then the `recheck` ids at and below it; or exactly `ids`."""

    def __init__(self, frontier=None, recheck=20, max_new=400, miss_limit=60, ids=None):
        self.ids = list(ids) if ids is not None else None
        self.base = frontier if frontier is not None else 27740
        self.recheck, self.max_new, self.miss_limit = recheck, max_new, miss_limit
        self.misses = self.new = 0
        self.frontier = self.base
        self.up = self.ids is None
        self.current = self.base + 1
        self.below = list(range(self.base, max(self.base - recheck, 0), -1)) if ids is None else []

    def next_id(self) -> int | None:
        if self.ids is not None:
            return self.ids.pop(0) if self.ids else None
        if self.up:
            if self.misses < self.miss_limit and self.new < self.max_new:
                self.current += 1
                return self.current - 1
            self.up = False
        return self.below.pop(0) if self.below else None

    def record(self, nid: int, found: bool) -> None:
        if self.ids is not None or not self.up:
            return
        if found:
            self.new += 1
            self.misses = 0
            self.frontier = nid
        else:
            self.misses += 1


class TrisSpider(scrapy.Spider):
    name = "tris"
    handle_httpstatus_list = [403, 429, *MISS_STATUSES]

    def __init__(self, plan: dict, emit, parse_page, **kwargs):
        super().__init__(**kwargs)
        self.base_url = plan.get("base_url", BASE_URL)
        self.walk = Walk(plan.get("frontier"), plan.get("recheck", 20), plan.get("max_new", 400),
                         plan.get("miss_limit", 60), plan.get("ids"))
        seconds = plan.get("max_seconds")
        self.deadline = time.monotonic() + seconds if seconds else None
        self.emit, self.parse_page = emit, parse_page
        self.parent = os.getppid()
        self.outcome = {"type": "end", "throttled": False, "blocked": False, "budget_hit": False,
                        "error": None, "stopped_at": None, "read": 0, "finished": False}

    def _request(self, nid: int, attempt: int = 0):
        return scrapy.Request(f"{self.base_url}/en/notification/{nid}", callback=self.parse,
                              errback=self.failed, dont_filter=True, priority=1,
                              meta={"nid": nid, "attempt": attempt})

    def _next(self):
        if os.getppid() != self.parent:   # the job that started the crawl is gone
            return None
        nid = self.walk.next_id()
        if nid is None:
            self.outcome["finished"] = True
            return None
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.outcome.update(budget_hit=True, stopped_at=nid)
            return None
        return self._request(nid)

    async def start(self):               # Scrapy 2.13+
        for request in self.start_requests():
            yield request

    def start_requests(self):
        request = self._next()
        if request is not None:
            yield request

    async def parse(self, response):
        nid, attempt = response.meta["nid"], response.meta["attempt"]
        if response.status == 429:
            header = response.headers.get("Retry-After")
            wait = retry_after_seconds(header.decode() if header else None, attempt)
            over_budget = self.deadline is not None and time.monotonic() + wait >= self.deadline
            if attempt >= len(BACKOFF) or wait > MAX_WAIT or over_budget:
                self.outcome.update(throttled=True, stopped_at=nid)
                return
            self.logger.warning("TRIS: 429 at id %s; waiting %.0fs", nid, wait)
            await asyncio.sleep(wait)
            yield self._request(nid, attempt + 1)
            return
        if response.status == 403:
            self.outcome.update(blocked=True, stopped_at=nid)
            return
        detail = None
        if response.status not in MISS_STATUSES:
            detail = self.parse_page(response.text, nid)
            if not (detail and detail.get("reference")):
                detail = None
        self.walk.record(nid, detail is not None)
        if detail is not None:
            self.outcome["read"] += 1
            self.emit({"type": "item", "detail": detail})
        request = self._next()
        if request is not None:
            yield request

    def failed(self, failure):
        """A request that failed after Scrapy's retries, or one robots.txt forbids. Not a miss."""
        nid = failure.request.meta.get("nid")
        self.outcome.update(error=f"id {nid}: {failure.value.__class__.__name__}", stopped_at=nid)

    def closed(self, reason):
        self.outcome["frontier"] = self.walk.frontier
        self.emit(self.outcome)


def main() -> int:
    plan = json.loads(sys.stdin.read() or "{}")
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)   # anything else that prints goes to stderr

    def emit(record: dict) -> None:
        out.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        out.flush()

    from services.scrapers.dg_grow.tris_scraper import TRISScraper
    parser = TRISScraper()
    process = CrawlerProcess(SETTINGS, install_root_handler=True)
    process.crawl(TrisSpider, plan=plan, emit=emit,
                  parse_page=lambda html, nid: parser._parse_notification_detail(parser._parse_html(html), nid))
    process.start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
