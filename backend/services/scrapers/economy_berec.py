"""
BEREC — Body of European Regulators for Electronic Communications
(api_market.md). /api/v2/berec.

BEREC runs a Drupal site (berec.europa.eu). Listings are server-rendered and page with ?page=N; news
and press releases are read back to the retention floor. Source map
(verified):
  - news         : /en/news/latest-news + /en/news/press-releases — .news-teaser-article
                   cards (heading link + .teaser-date "25 May 2026"). Detail = HTML.
  - publications : /en/news/publications — .publication-article.news-teaser-article cards.
  - events       : /en/events — article[about] with .event-top-title link and an
                   .event-formatted-date ("09 June 2026" / "10-11 September 2026").

No LLM is used.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from services.retention import FLOOR
from services.scrapers.economy_common import (
    Item, clean, norm_url, http_get, fetch_detail, parse_listing_date, extract_html, stored_complete,
)

_BASE = "https://www.berec.europa.eu"

NEWS_PAGES = [f"{_BASE}/en/news/latest-news", f"{_BASE}/en/news/press-releases"]
PUB_PAGES = [f"{_BASE}/en/news/publications"]
EVENT_PAGES = [f"{_BASE}/en/events"]

_PACE = 1.1
_BODIES_A_RUN = 60        # texts read per list per run, newest first
# The site links the same page as /en/..., /index%2Ephp/en/... and /index%2ephp/en/...: 100 of 177
# news rows were second and third copies (28 Dec 2026).
_INDEX_PHP = re.compile(r"/index(?:\.|%2[eE])php(?=/)")


def canonical(url: str) -> str:
    return _INDEX_PHP.sub("", norm_url(url))


# Curated reference + thematic landing pages, snapshotted as topics.
_TOPIC_PATHS = [
    "/en/mission-strategy",
    "/en/tasks",
    "/en/tools",
    "/en/board-of-regulators",
    "/en/working-groups",
    "/en/external-cooperation",
    "/en/public-consultation-procedure",
    "/en/all-topics",
    "/en/all-topics/introduction-to-evolution-of-wireless-networks",
    "/en/all-topics/introduction-to-digital-markets",
    "/en/all-topics/introduction-to-roaming",
    "/en/all-topics/introduction-to-end-user-protection",
    "/en/all-topics/introduction-to-cybersecurity-and-resilience",
    "/en/annual-work-programme",
]


def ingest_berec_topics(*, fetch_bodies: bool = True) -> list[Item]:
    items: list[Item] = []
    now = datetime.now(timezone.utc)
    for path in _TOPIC_PATHS:
        url = _BASE + path
        r = http_get(url)
        if r is None:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        h1 = soup.select_one("main h1, h1")
        if h1 and len(h1.get_text(strip=True)) > 2:
            title = clean(h1.get_text(" ", strip=True))
        elif soup.title and soup.title.get_text(strip=True):
            title = clean(soup.title.get_text(strip=True).split(" | ")[0].split(" - ")[0])
        else:
            title = path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").title()
        body_txt, body_html = (extract_html(r.text) if fetch_bodies else (None, None))
        items.append(Item(body_code="berec", item_type="topic", title=title[:300],
                          public_url=url, creation_date=now, source_kind="html",
                          guid=url, body_txt=body_txt, body_html=body_html))
    return items


def _parse(html: str, item_type: str):
    soup = BeautifulSoup(html, "html.parser")
    main = soup.select_one("main") or soup
    out = []
    if item_type == "event":
        cards = main.select("article[about]")
    else:
        cards = main.select(".news-teaser-article")
    for c in cards:
        if item_type == "event":
            a = c.select_one(".event-top-title a") or c.find("a", href=True)
            de = c.select_one(".event-formatted-date")
        else:
            a = c.select_one("h2 a, h3 a, h4 a") or c.find("a", href=True)
            de = c.select_one(".teaser-date")
        href = (a["href"] if a and a.get("href") else c.get("about"))
        if not href:
            continue
        url = canonical(href if href.startswith("http") else _BASE + href)
        title = clean(a.get_text(" ", strip=True)) if a else None
        if not title:
            continue
        doc_dt = parse_listing_date(de.get_text(" ", strip=True)) if de else None
        out.append((url, title, doc_dt))
    return out


def _scrape(item_type: str, listing_urls, *, fetch_bodies: bool, max_pages: int) -> list[Item]:
    """Each listing page by page, until a page adds nothing or everything it adds is older than the floor."""
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for listing in listing_urls:
        for page in range(max_pages):
            sep = "&" if "?" in listing else "?"
            url = listing if page == 0 else f"{listing}{sep}page={page}"
            if page or seen:
                time.sleep(_PACE)
            r = http_get(url)
            if r is None:
                print(f"[SYNC_STATUS] degraded: BEREC listing not read at {url}", flush=True)
                break
            new = [row for row in _parse(r.text, item_type) if row[0] not in seen]
            for u, title, doc_dt in new:
                if u in seen:
                    continue
                seen.add(u)
                if doc_dt is None or doc_dt.date().isoformat() >= FLOOR:
                    items.append(Item(body_code="berec", item_type=item_type, title=title,
                                      public_url=u, document_date=doc_dt, creation_date=now,
                                      source_kind="html", guid=u))
            days = [d for _, _, d in new if d]
            if not new or (days and max(days).date().isoformat() < FLOOR):
                break
    if fetch_bodies:
        newest = sorted(items, key=lambda i: i.document_date.date().isoformat() if i.document_date else "",
                        reverse=True)
        for it in [i for i in newest if not stored_complete(i.public_url)][:_BODIES_A_RUN]:
            time.sleep(_PACE)
            body_txt, body_html, kind = fetch_detail(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind == "pdf":
                it.source_kind = "pdf"
    return items


def ingest_berec_news(*, fetch_bodies: bool = True, max_pages: int = 100) -> list[Item]:
    return _scrape("news", NEWS_PAGES, fetch_bodies=fetch_bodies, max_pages=max_pages)


def ingest_berec_publications(*, fetch_bodies: bool = True, max_pages: int = 4) -> list[Item]:
    return _scrape("publication", PUB_PAGES, fetch_bodies=fetch_bodies, max_pages=max_pages)


def ingest_berec_events(*, fetch_bodies: bool = True, max_pages: int = 4) -> list[Item]:
    return _scrape("event", EVENT_PAGES, fetch_bodies=fetch_bodies, max_pages=max_pages)
