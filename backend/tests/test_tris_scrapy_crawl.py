"""The real Scrapy crawl (child process) against a local stand-in for TRIS."""
from __future__ import annotations

import asyncio
import pathlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from services.scrapers.dg_grow.tris_scraper import TRISScraper

PAGE = (pathlib.Path(__file__).parent / "fixtures" / "tris_notification_27983.html").read_bytes()


class _Site:
    def __init__(self, pages: dict, robots: str = "User-agent: *\nDisallow: /search/\n"):
        self.pages, self.hits, self.agents = pages, [], set()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                site.agents.add(self.headers.get("User-Agent"))
                if self.path == "/robots.txt":
                    return self._send(200, robots.encode())
                nid = int(self.path.rsplit("/", 1)[-1])
                site.hits.append((nid, time.monotonic()))
                answers = site.pages.get(nid, [(500, b"", {})])
                status, body, headers = answers.pop(0) if len(answers) > 1 else answers[0]
                self._send(status, body, headers)

            def _send(self, status, body, headers=None):
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def scraper(self):
        s = TRISScraper()
        s.BASE_URL = f"http://127.0.0.1:{self.server.server_address[1]}"
        return s


@pytest.fixture
def site():
    made = []

    def make(pages, **kw):
        made.append(_Site(pages, **kw))
        return made[-1]

    yield make
    for s in made:
        s.server.shutdown()


OK = [(200, PAGE, {})]


def test_walk_retry_after_and_user_agent(site):
    web = site({101: [(429, b"", {"Retry-After": "2"}), (200, PAGE, {})], 103: OK})
    scraper = web.scraper()
    got = []
    asyncio.run(scraper.get_recent_notifications(frontier=100, recheck=0, miss_limit=2, on_item=got.append))
    assert [g["reference"] for g in got] == ["2026/0266/ES"] * 2
    assert [n for n, _ in web.hits] == [101, 101, 102, 103, 104, 105]
    assert web.hits[1][1] - web.hits[0][1] >= 2                        # Retry-After waited out
    assert all(b[1] - a[1] >= 1 for a, b in zip(web.hits, web.hits[1:]))  # never faster than 1 a second
    assert scraper.last_frontier == 103 and not scraper.throttled
    assert all(a.startswith("BrubruBot/") for a in web.agents)


def test_a_429_that_persists_ends_the_run_as_throttled(site):
    web = site({101: [(429, b"", {"Retry-After": "1"})]})
    scraper = web.scraper()
    asyncio.run(scraper.get_recent_notifications(frontier=100, recheck=5))
    assert scraper.throttled and scraper.last_frontier == 100
    assert [n for n, _ in web.hits] == [101] * 4                       # three waits, then stop


def test_403_stops_the_run(site):
    web = site({1: [(403, b"", {})]})
    scraper = web.scraper()
    asyncio.run(scraper.get_recent_notifications(frontier=0, recheck=0))
    assert scraper.blocked and [n for n, _ in web.hits] == [1]


def test_robots_txt_is_obeyed(site):
    web = site({1: OK}, robots="User-agent: *\nDisallow: /en/\n")
    scraper = web.scraper()
    out = asyncio.run(scraper.get_recent_notifications(frontier=0, recheck=0))
    assert out == [] and web.hits == [] and scraper.fetch_error
