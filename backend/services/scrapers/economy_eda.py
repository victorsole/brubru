"""
EDA — European Defence Agency (api_defence.md). /api/v2/eda.

eda.europa.eu is server-rendered with a custom card layout (.eda-card), reachable
with plain requests. Source map (verified 25 Jun 2026):
  - news        : /news-and-events/news      — .eda-card (.eda-card-title + a +
                  a <time> with an M/D/YYYY date).
  - publication : /publications-and-data/publications
  - event       : /news-and-events/events
  - topic       : the what-we-do and who-we-are pages.

The EDA supports Member States in developing defence capabilities, defence
research and the EU defence initiatives. Reads from economy_items (body row seeded
by migration 176); 5 mandatory datapoints. Scope: read:economy. No LLM is used.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import urllib.parse

from bs4 import BeautifulSoup

from services.scrapers.economy_common import (
    Item, clean, norm_url, http_get, fetch_detail, snapshot_topics, extract_html,
)

_BASE = "https://eda.europa.eu"

NEWS_PAGE = f"{_BASE}/news-and-events/news"
PUB_PAGE = f"{_BASE}/publications-and-data/publications"
EVENTS_PAGE = f"{_BASE}/news-and-events/events"

_MDY = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")

_TOPIC_PATHS = [
    "/what-we-do",
    "/what-we-do/EU-defence-initiatives",
    "/what-we-do/capability-development",
    "/what-we-do/research-technology",
    "/what-we-do/industry-engagement",
    "/what-we-do/eu-policies",
    "/what-we-do/training-exercises",
    "/what-we-do/enablers",
    "/what-we-do/support-to-operations",
    "/who-we-are",
    "/who-we-are/Missionandfunctions",
    "/who-we-are/history",
    "/publications-and-data/defence-data",
]


def _mdy(s: str) -> datetime | None:
    m = _MDY.search(s or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(3)), int(m.group(1)), int(m.group(2)), tzinfo=timezone.utc)
    except ValueError:
        return None


def _url_day(url: str) -> datetime | None:
    """An event's address names its day: /events/2027/04/19/..."""
    m = re.search(r"/events/(\d{4})/(\d{2})/(\d{2})/", url)
    try:
        return datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=timezone.utc) if m else None
    except ValueError:
        return None


def _parse_cards(html: str, page_url: str = _BASE):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for card in soup.select(".eda-card"):
        te = card.select_one(".eda-card-title")
        a = card.select_one(".eda-card-title a[href]") or card.select_one("a[href]")
        if not a or not a.get("href"):
            continue
        title = clean(te.get_text(" ", strip=True)) if te else clean(a.get_text(" ", strip=True))
        if not title or len(title) < 8:
            continue
        href = a["href"]
        # Resolve against the PAGE, not the site root. EDA's cards carry hrefs relative to
        # the listing they sit on ("factsheets/factsheet--captech-maritime" on
        # /publications-and-data/publications), so rooting them at the domain produced
        # eda.europa.eu/factsheets/... -- a 404 for all 15 stored publications. urljoin gets
        # both cases right, absolute hrefs included.
        url = urllib.parse.urljoin(page_url, href)
        t = card.select_one("time")
        doc_dt = _mdy(t.get("datetime") or t.get_text(" ", strip=True)) if t else None
        doc_dt = doc_dt or _url_day(url)
        out.append((norm_url(url), title, doc_dt))
    return out


def _page_text(url: str) -> tuple[str | None, str | None]:
    """EDA's pages sit inside one <form> (ASP.NET), which extract_html removes as furniture: every
    topic page and many news, events and publications were stored with no text."""
    time.sleep(1.0)
    r = http_get(url)
    if r is None or "html" not in (r.headers.get("content-type") or "").lower():
        return None, None
    soup = BeautifulSoup(r.text, "html.parser")
    for form in soup.find_all("form"):
        form.unwrap()
    return extract_html(str(soup))


def _scrape(url: str, item_type: str, *, fetch_bodies: bool) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    r = http_get(url)
    if r is None:
        return items
    for purl, title, doc_dt in _parse_cards(r.text, url):
        if purl in seen:
            continue
        seen.add(purl)
        items.append(Item(body_code="eda", item_type=item_type, title=title[:300],
                          public_url=purl, document_date=doc_dt, creation_date=now,
                          source_kind="html", guid=purl))
    if fetch_bodies:
        for it in items:
            body_txt, body_html, kind = fetch_detail(it.public_url)
            if not body_txt and kind == "html":
                body_txt, body_html = _page_text(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind == "pdf":
                it.source_kind = "pdf"
    return items


def ingest_eda_news(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _scrape(NEWS_PAGE, "news", fetch_bodies=fetch_bodies)


def ingest_eda_publications(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _scrape(PUB_PAGE, "publication", fetch_bodies=fetch_bodies)


def ingest_eda_events(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _scrape(EVENTS_PAGE, "event", fetch_bodies=fetch_bodies)


def ingest_eda_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    items = snapshot_topics("eda", _BASE, _TOPIC_PATHS, fetch_bodies=fetch_bodies)
    for it in items:
        if fetch_bodies and not it.body_txt:
            it.body_txt, it.body_html = _page_text(it.public_url)
    return items
