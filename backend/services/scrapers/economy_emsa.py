"""
EMSA — European Maritime Safety Agency (api_socjust.md). /api/v2/emsa.

EMSA runs a FlexiContent/Joomla site (emsa.europa.eu) with item URLs of the form
/newsroom/latest-news/item/<id>-<slug>.html. Each list card is an
li.fc_bloglist_item whose title link is span.fc_item_title a and whose date sits
in span.date_value as DD.MM.YYYY. Plain requests work (no WAF). Events are only
landing pages with no dated listing, so news + publications only.

Source map (verified 25 Jun 2026):
  - news        : /newsroom/latest-news.html, and /newsroom/press-releases.html back to the
                  retention floor (a list of its own, five to a page; added 28 Dec 2026)
  - publication : /publications/reports.html

Reads from economy_items (body row in migration 150); 5 mandatory datapoints.
Scope: read:economy. No LLM is used.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from services.retention import FLOOR
from services.scrapers.economy_common import (Item, clean, norm_url, http_get, fetch_detail, extract_html,
                                             stored_complete)

_BASE = "https://www.emsa.europa.eu"

NEWS_PAGES = [f"{_BASE}/newsroom/latest-news.html"]
PUB_PAGES = [f"{_BASE}/publications/reports.html"]
# Not in NEWS_PAGES: the history backfill pages those ten at a time.
PRESS_PAGE = f"{_BASE}/newsroom/press-releases.html"
_PRESS_PER_PAGE = 5
_PACE = 1.1
_BODIES_A_RUN = 30        # press-release texts read per run, newest first

# Curated thematic / reference pages (api_socjust.md): EMSA's "what we do" areas
# and its operational systems. Snapshotted as item_type='topic'.
_TOPIC_PATHS = [
    "/we-do.html",
    "/we-do/sustainability/environment.html",
    "/we-do/sustainability/pollution-response-services.html",
    "/we-do/safety/accident-investigation.html",
    "/we-do/safety/ship-safety-standards.html",
    "/we-do/safety/places-of-refuge.html",
    "/we-do/safety/marine-equipment.html",
    "/we-do/safety/maritime-security.html",
    "/we-do/safety/human-element.html",
    "/we-do/digitalisation/maritime-monitoring.html",
    "/we-do/digitalisation/ship-inspection-support.html",
    "/we-do/digitalisation/mss.html",
    "/we-do/surveillance/earthobservationservices.html",
    "/we-do/surveillance/rpas.html",
    "/we-do/assistance/training.html",
    "/we-do/assistance/enlargement.html",
    "/we-do/assistance/visits-and-inspections.html",
    "/we-do/assistance/coast-guard-function.html",
    "/ssn-main.html", "/lrit.html", "/emsw.html", "/copernicus.html", "/cise.html",
]

_DMY = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")


def _parse_dmy(s: str | None) -> datetime | None:
    if not s:
        return None
    m = _DMY.search(s)
    if not m:
        return None
    d, mo, y = map(int, m.groups())
    try:
        return datetime(y, mo, d, tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse(html: str):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    seen = set()
    cards = soup.select("li.fc_bloglist_item, div.fc_bloglist_item")
    for li in cards:
        a = li.select_one("span.fc_item_title a[href], h2.contentheading a[href], a[href*='/item/']")
        if not a or not a.get("href"):
            continue
        href = a["href"]
        url = norm_url(href if href.startswith("http") else _BASE + href)
        if url in seen:
            continue
        title = clean(a.get_text(" ", strip=True))
        if not title or len(title) < 10:
            continue
        seen.add(url)
        # The per-item created date is the single DD.MM.YYYY in the card (div
        # value.field_created). Regex the whole card text: the label div carries
        # no digits, so a class selector would mis-hit it.
        doc_dt = _parse_dmy(li.get_text(" ", strip=True))
        out.append((url, title, doc_dt))
    return out


def _scrape(item_type: str, listing_urls, *, fetch_bodies: bool) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for listing in listing_urls:
        r = http_get(listing)
        if r is None:
            continue
        for url, title, doc_dt in _parse(r.text):
            if url in seen:
                continue
            seen.add(url)
            items.append(Item(body_code="emsa", item_type=item_type, title=title,
                              public_url=url, document_date=doc_dt, creation_date=now,
                              source_kind="html", guid=url))
    if fetch_bodies:
        for it in items:
            body_txt, body_html, kind = fetch_detail(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind == "pdf":
                it.source_kind = "pdf"
    return items


def _press_releases(*, fetch_bodies: bool) -> list[Item]:
    """Every press release dated at or after the retention floor."""
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for page in range(100):
        url = f"{PRESS_PAGE}?start={page * _PRESS_PER_PAGE}"
        if page:
            time.sleep(_PACE)
        r = http_get(url)
        rows = [row for row in _parse(r.text) if row[0] not in seen] if r is not None else []
        if not rows:
            if r is None or page == 0:    # the list never ends before the floor
                print(f"[SYNC_STATUS] degraded: EMSA press releases not read at {url}", flush=True)
            break
        for item_url, title, doc_dt in rows:
            seen.add(item_url)
            if doc_dt and doc_dt.date().isoformat() >= FLOOR:
                items.append(Item(body_code="emsa", item_type="news", title=title, public_url=item_url,
                                  document_date=doc_dt, creation_date=now, source_kind="html",
                                  guid=item_url))
        days = [d for _, _, d in rows if d]
        if days and max(days).date().isoformat() < FLOOR:
            break
    if fetch_bodies:
        for it in [i for i in items if not stored_complete(i.public_url)][:_BODIES_A_RUN]:
            time.sleep(_PACE)
            it.body_txt, it.body_html, kind = fetch_detail(it.public_url)
            if kind == "pdf":
                it.source_kind = "pdf"
    return items


def ingest_emsa_news(*, fetch_bodies: bool = True) -> list[Item]:
    return (_scrape("news", NEWS_PAGES, fetch_bodies=fetch_bodies)
            + _press_releases(fetch_bodies=fetch_bodies))


def _topic_title(soup, path: str) -> str:
    """The page's own name. These pages carry no <h1>, and their first content heading is a news
    card's: two were stored under another article's title (28 Dec 2026)."""
    for node in (soup.select_one("h2.cattitle, h1"), soup.title):
        text = " ".join(node.get_text(" ", strip=True).split()) if node else ""
        text = text.removesuffix(" - EMSA - European Maritime Safety Agency").strip()
        if len(text) > 3:
            return text
    return path.rsplit("/", 1)[-1].replace(".html", "").replace("-", " ").title()


def ingest_emsa_publications(*, fetch_bodies: bool = True) -> list[Item]:
    return _scrape("publication", PUB_PAGES, fetch_bodies=fetch_bodies)


def ingest_emsa_topics(*, fetch_bodies: bool = True) -> list[Item]:
    items: list[Item] = []
    now = datetime.now(timezone.utc)
    for path in _TOPIC_PATHS:
        url = _BASE + path
        r = http_get(url)
        if r is None:
            continue
        body_txt, body_html = (extract_html(r.text) if fetch_bodies else (None, None))
        soup = BeautifulSoup(r.text, "html.parser")
        title = _topic_title(soup, path)
        items.append(Item(body_code="emsa", item_type="topic", title=title[:300],
                          public_url=url, creation_date=now, source_kind="html",
                          guid=url, body_txt=body_txt, body_html=body_html))
    return items
