"""Cedefop — news, events, publications (generic EU-agency listing walker) + topics."""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

from services.scrapers.agency_consultations import _degraded, walled
from services.scrapers.economy_common import Item, SourceBlocked, clean, extract_html, stored_complete, _BODY_CAP
from services.scrapers.user_agent import BOT_UA

_BASE = "https://www.cedefop.europa.eu"
_HEADERS = {"User-Agent": BOT_UA}
_MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
_EVENT_NAV = {"/en/events", "/en/events/upcoming-events", "/en/events/past-events"}

# Curated about / theme / tool landing pages, snapshotted as topics.
_TOPIC_PATHS = [
    "/en/about-cedefop/who-we-are",
    "/en/about-cedefop/what-we-do",
    "/en/themes/skills-labour-market",
    "/en/themes/vet-knowledge-centre",
    "/en/themes/delivering-vet-qualifications",
    "/en/themes/statistics",
    "/en/tools/european-skills-index",
    "/en/tools/european-vet-policy-dashboard",
    "/en/tools/skills-forecast",
    "/en/tools/skills-intelligence",
    "/en/tools/matching-skills",
    "/en/tools/european-skills-jobs-survey",
    "/en/tools/apprenticeship-schemes",
    "/en/tools/validation-non-formal-informal-learning",
    "/en/tools/mobility-scoreboard",
    "/en/tools/vet-glossary",
    "/en/tools/key-indicators-on-vet",
    "/en/tools/skills-online-vacancies",
]


STUB_CHARS = 40000      # the anti-bot stub is about 10 KB; a real page is far larger


def cedefop_get(url: str) -> requests.Response | None:
    """One page under our own name, or None when it could not be read. A challenge (a /challenge
    redirect, the stub page, a refusal) raises SourceBlocked: it is never waited out or retried
    (D12, 28 Dec 2026)."""
    try:
        r = requests.get(url, headers=_HEADERS, timeout=40)
    except requests.RequestException:
        return None
    if walled(r) or (r.status_code == 200 and len(r.text) < STUB_CHARS):
        raise SourceBlocked(f"cedefop: challenge or refusal (HTTP {r.status_code})")
    return r if r.status_code == 200 else None


def ingest_cedefop_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    items: list[Item] = []
    now = datetime.now(timezone.utc)
    for path in _TOPIC_PATHS:
        url = _BASE + path
        try:
            r = cedefop_get(url)
        except SourceBlocked as exc:
            if not items:
                raise
            _degraded(f"cedefop topics: {path} and later not read ({exc}); {len(items)} read before it")
            break
        if r is None:
            continue
        time.sleep(2.0)
        soup = BeautifulSoup(r.text, "html.parser")
        h1 = soup.select_one("main h1, h1")
        if h1 and len(h1.get_text(strip=True)) > 2:
            title = clean(h1.get_text(" ", strip=True))
        elif soup.title and soup.title.get_text(strip=True):
            title = clean(soup.title.get_text(strip=True).split(" | ")[0].split(" - ")[0])
        else:
            title = path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").title()
        body_txt, body_html = (extract_html(r.text) if fetch_bodies else (None, None))
        items.append(Item(body_code="cedefop", item_type="topic", title=title[:300],
                          public_url=url, creation_date=now, source_kind="html",
                          guid=url, body_txt=body_txt, body_html=body_html))
    return items


def _fetch_listing(path: str, item_type: str, link_substr: str) -> list[Item]:
    """The bare listing URL (the ?page= pager is walled). Asked once: recent items only, the
    history is already held."""
    from services.scrapers.eu_agency_listing import _anchor_re, _parse_page
    r = cedefop_get(_BASE + path)
    if r is None:
        raise RuntimeError(f"cedefop {path}: listing not read")
    out: dict = {}
    _parse_page(r.text, _anchor_re(link_substr), _BASE, path, "cedefop", item_type,
                "cedefop_drupal", 12, out, datetime.now(timezone.utc))
    return list(out.values())


def ingest_cedefop_news(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _with_text(_fetch_listing("/en/news", "news", "/en/news/"), fetch_bodies)


def _event_start_date(card) -> datetime | None:
    """Cedefop renders the start date as <span class="day">29</span>
    <span class="month">JUN</span> <span class="year">2026</span> inside
    .field-ced-event-date .date.start (no machine-readable <time datetime>)."""
    start = card.select_one(".field-ced-event-date .date.start") or card.select_one(".date.start")
    if not start:
        return None
    day = start.select_one(".day")
    month = start.select_one(".month")
    year = start.select_one(".year")
    if not (day and month and year):
        return None
    mon = _MONTHS.get(month.get_text(strip=True).upper()[:3])
    try:
        d, y = int(day.get_text(strip=True)), int(year.get_text(strip=True))
    except ValueError:
        return None
    if not mon:
        return None
    try:
        return datetime(y, mon, d, tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_event_cards(html: str, out: dict[str, Item], now) -> int:
    """Parse one events listing page card-by-card. div.group-content wraps exactly
    one event link + one date field, so each event is paired with its own start
    date (zip-by-index would misalign on the leading nav link)."""
    new = 0
    for card in BeautifulSoup(html, "html.parser").select("div.group-content"):
        link = next((a for a in card.select('a[href*="/en/events/"]')
                     if a.get_text(strip=True)
                     and a.get("href", "").rstrip("/") not in _EVENT_NAV
                     and a.get("href", "").rstrip("/").startswith("/en/events/")), None)
        if not link:
            continue
        href = link.get("href", "")
        url = href if href.startswith("http") else _BASE + href
        if url in out:
            continue
        title = clean(link.get_text(" ", strip=True))
        if len(title) < 6:
            continue
        dt = _event_start_date(card)
        lines = [l for l in [title, f"Date: {dt.date()}" if dt else ""] if l]
        out[url] = Item(
            body_code="cedefop", item_type="event", title=title[:120],
            public_url=url, summary=title[:200],
            body_txt=clean("\n".join(lines)),
            body_html=clean("<ul>" + "".join(f"<li>{l}</li>" for l in lines) + "</ul>"),
            document_date=dt, creation_date=now, source_kind="cedefop_drupal", guid=url)
        new += 1
    return new


def ingest_cedefop_events(*, fetch_bodies: bool = True, **_) -> list[Item]:
    # Cedefop walls the ?page= pager behind a bot challenge, so only the first
    # (no-param) page of each listing is fetchable; it carries the nearest
    # upcoming + most-recent past events, each correctly dated. The deeper history
    # is held in the DB and date-backfilled from detail pages by
    # scripts/backfill_event_dates.py.
    now = datetime.now(timezone.utc)
    out: dict[str, Item] = {}
    for path in ("/en/events", "/en/events/past-events"):
        try:
            r = cedefop_get(f"{_BASE}{path}")
        except SourceBlocked as exc:
            if not out:
                raise
            _degraded(f"cedefop events: {path} not read ({exc}); {len(out)} read before it")
            break
        if r is not None:
            _parse_event_cards(r.text, out, now)
        time.sleep(2.0)
    return _with_text(list(out.values()), fetch_bodies)


def cedefop_event_date(url: str) -> datetime | None:
    """One Cedefop event page's start date (the date backfill). A challenge raises SourceBlocked."""
    r = cedefop_get(url)
    return _event_start_date(BeautifulSoup(r.text, "html.parser")) if r is not None else None


# The date the site migration stamped on publications whose own date it lost (also seen on tenders).
_MIGRATION_STAMPS = {"2009-11-27", "2009-11-30"}


def publication_day(html: str) -> datetime | None:
    """A publication page's own date (article:published_time). None for the site-migration stamp:
    that day is when the site moved, not when the document came out."""
    m = re.search(r'article:published_time" content="(\d{4})-(\d{2})-(\d{2})', html)
    if not m or "-".join(m.groups()) in _MIGRATION_STAMPS:
        return None
    return datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=timezone.utc)


_ITEM_PAGE = re.compile(r"/en/(publications/\d+|news/[^/?]+|events/[^/?]+)$")
_MIN_TEXT = 60


def page_body(html: str) -> tuple[str | None, str | None]:
    """An item page's own text (the node's body field, not the side blocks')."""
    soup = BeautifulSoup(html, "html.parser")
    fields = sorted(soup.select(".field-node--body"), key=lambda d: -len(d.get_text(strip=True)))
    if not fields or len(fields[0].get_text(strip=True)) < _MIN_TEXT:
        return None, None
    field = fields[0]
    for tag in field(["script", "style", "noscript", "form", "iframe"]):
        tag.decompose()
    blocks = [b for b in field.find_all(["p", "li", "h2", "h3", "h4", "td"]) if not b.find_parent(["p", "li", "td"])]
    text = "\n".join(t for t in (" ".join(b.get_text().split()) for b in blocks) if t)
    text = clean(text or " ".join(field.get_text(" ").split()))
    html = str(field)
    # The giant-body rule: the text is cut at the cap; markup over it is dropped, not cut mid-tag.
    return text[:_BODY_CAP], html if len(html) <= _BODY_CAP else None


def read_item_page(item: Item) -> None:
    """The listing gives a title and a date; the text (and a publication's date) is on the page."""
    if not _ITEM_PAGE.search(item.public_url) or item.public_url.removeprefix(_BASE) in _EVENT_NAV or stored_complete(item.public_url):
        return
    r = cedefop_get(item.public_url)
    if r is None:
        return
    text, html = page_body(r.text)
    if text:
        item.body_txt, item.body_html, item.source_kind = text, html, "html"
    if item.item_type == "publication":
        item.document_date = publication_day(r.text) or item.document_date
    time.sleep(2.0)


def _with_text(items: list[Item], fetch_bodies: bool) -> list[Item]:
    if fetch_bodies:
        for item in items:
            try:
                read_item_page(item)
            except SourceBlocked as exc:
                _degraded(f"cedefop: item pages not read ({exc})")
                break
    return items


def ingest_cedefop_publications(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _with_text(_fetch_listing("/en/publications", "publication", "/en/publications/"), fetch_bodies)
