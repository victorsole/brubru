"""European Institute for Gender Equality — news, events, publications.
Backs /api/v2/eige/{news,events,publications}.

EIGE's newsroom and publications library are server-rendered Drupal listings
(teaser-item cards), paginated with ?page=N (0-indexed). One row per item:
title, date and the page URL. Row IS the content.
"""
from __future__ import annotations

import hashlib
import html as _html
import re
import time
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

from services.scrapers import economy_common
from services.scrapers.economy_common import Item, clean, http_get, snapshot_topics, stored_complete

_BASE = "https://eige.europa.eu"

# Curated about + thematic landing pages, snapshotted as topics.
_TOPIC_PATHS = [
    "/about",
    "/about/our-work",
    "/about/organisation",
    "/about/projects",
    "/about/planning-and-reporting-documents",
    "/about/beijing-platform-for-action",
    "/about/our-work/strategic-foresight",
    "/gender-mainstreaming",
    "/gender-mainstreaming/what-is-gender-mainstreaming",
    "/gender-mainstreaming/policy-areas",
    "/gender-mainstreaming/countries",
    "/gender-mainstreaming/good-practices",
    "/gender-mainstreaming/toolkits",
    "/gender-based-violence",
    "/gender-based-violence/what-is-gender-based-violence",
    "/gender-based-violence/focus-areas",
    "/gender-based-violence/regulatory-and-legal-framework",
    "/gender-based-violence/data-collection",
    "/gender-based-violence/european-institute-gender-equalitys-role-supporting-implementation-istanbul-convention",
    "/gender-equality-index/2025",
    "/gender-statistics/dgs",
    "/publications-resources/thesaurus/overview",
    "/publications-resources/toolkits-guides",
]


def ingest_eige_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return snapshot_topics("eige", _BASE, _TOPIC_PATHS, fetch_bodies=fetch_bodies)
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")
_HEADERS = {"User-Agent": _UA}
# teaser-title links, in document order; the publication date sits in the markup
# shortly after each title, so we read it from the window up to the next title.
_TITLE = re.compile(r'teaser-title[^>]*>\s*<a href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_DATE = re.compile(r'(\d{1,2}\s+[A-Z][a-z]{2}\s+\d{4})')


def _txt(x: str) -> str:
    return _html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", x)).strip())


def _date(seg: str) -> datetime | None:
    m = _DATE.search(_txt(seg))
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%d %b %Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _partial(what: str) -> None:
    """A listing that stopped early. sync_economy's own collector when it has one, else the
    status line the cron reads."""
    report = getattr(economy_common, "note_partial_read", None)
    if report:
        report(what)
    print(f"[SYNC_STATUS] degraded: {what}", flush=True)


def _walk(path: str, item_type: str, max_pages: int = 120, under: str | None = None) -> list[Item]:
    under = under or path
    s = requests.Session()
    s.headers.update(_HEADERS)
    now = datetime.now(timezone.utc)
    out: dict[str, Item] = {}
    for page in range(max_pages):
        try:
            r = s.get(f"{_BASE}{path}", params={"page": page}, timeout=40)
        except requests.RequestException as exc:
            _partial(f"eige {path}: page {page} not read ({type(exc).__name__}); {len(out)} item(s) before it")
            break
        if r.status_code != 200:
            _partial(f"eige {path}: page {page} answered {r.status_code}; {len(out)} item(s) before it")
            break
        new = 0
        matches = list(_TITLE.finditer(r.text))
        for i, tm in enumerate(matches):
            href, raw = tm.group(1), tm.group(2)
            title = _txt(raw)
            # without the query: "?language_content_entity=en" is the same page, and was stored twice
            url = (href if href.startswith("http") else _BASE + href).split("?", 1)[0]
            # only items under the listing's own path (skip sidebar/related links)
            if not title or f"{under}/" not in url or url.endswith("/past") or url in out:
                continue
            window = r.text[tm.end(): matches[i + 1].start() if i + 1 < len(matches) else tm.end() + 600]
            dt = _date(window)
            lines = [title, f"Date: {dt.date()}" if dt else ""]
            lines = [l for l in lines if l]
            out[url] = Item(
                body_code="eige", item_type=item_type, title=clean(title)[:120], public_url=url,
                summary=clean(title)[:200],
                body_txt=clean("\n".join(lines)),
                body_html=clean("<ul>" + "".join(f"<li>{l}</li>" for l in lines) + "</ul>"),
                document_date=dt, creation_date=now, source_kind="eige_drupal", guid=url)
            new += 1
        if new == 0:
            break
        time.sleep(PACE_SECONDS)
    return list(out.values())


# Item pages read per run, and for how long: the stock of title-only rows (800 on 27 Dec 2026)
# clears over a few runs without overrunning the job; a row read once is skipped afterwards.
PAGES_PER_RUN = 150
SECONDS_PER_RUN = 300
NEWEST_FIRST = 20
PACE_SECONDS = 1.0
FIRST_YEAR = 2019         # older events are deleted by the retention rule: not read, not written
_MIN_TEXT = 120          # the site's boilerplate block is also a "body" field, of up to 95 characters


def page_body(html: str) -> tuple[str | None, str | None]:
    """The item's own text: the longest body field of the page's main part."""
    soup = BeautifulSoup(html, "html.parser")
    main = soup.select_one("main") or soup
    fields = sorted(main.select(".field--name-body"), key=lambda d: -len(d.get_text(strip=True)))
    if not fields or len(fields[0].get_text(strip=True)) < _MIN_TEXT:
        return None, None
    field = fields[0]
    for tag in field(["script", "style", "noscript", "form", "iframe"]):
        tag.decompose()
    blocks = [b for b in field.find_all(["p", "li", "h2", "h3", "h4", "td"]) if not b.find_parent(["p", "li", "td"])]
    text = "\n".join(t for t in (" ".join(b.get_text().split()) for b in blocks) if t)
    text = clean(text or " ".join(field.get_text(" ").split()))
    html = str(field)
    cap = economy_common._BODY_CAP      # the giant-body rule
    return text[:cap], html if len(html) <= cap else None


def _with_text(items: list[Item], item_type: str, fetch_bodies: bool) -> list[Item]:
    """Read the item's page for each row stored without its text (the listing gives only a title)."""
    if not fetch_bodies:
        return items
    end, read = time.monotonic() + SECONDS_PER_RUN, 0
    today = datetime.now(timezone.utc).date().isoformat()
    # The newest of the listing first; the rest in an order that changes daily, so pages that hold
    # no text cannot keep the older ones from ever being read.
    queue = items[:NEWEST_FIRST] + sorted(items[NEWEST_FIRST:],
                                          key=lambda i: hashlib.md5((i.public_url + today).encode()).hexdigest())
    for it in queue:
        if read >= PAGES_PER_RUN or time.monotonic() >= end:
            break
        if stored_complete(it.public_url):
            continue
        read += 1
        r = http_get(it.public_url)
        if r is not None:
            text, html = page_body(r.text)
            if text:
                it.body_txt, it.body_html, it.source_kind = text, html, "html"
        time.sleep(1.0)
    return items


def ingest_eige_news(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _with_text(_walk("/newsroom/news", "news"), "news", fetch_bodies)


def ingest_eige_events(*, fetch_bodies: bool = True, **_) -> list[Item]:
    # /newsroom/events lists what is coming; everything held is under /newsroom/events/past, whose
    # item addresses are /newsroom/events/<name> (27 Dec 2026: 1 event read against 60 stored).
    found = {i.public_url: i for path in ("/newsroom/events", "/newsroom/events/past")
             for i in _walk(path, "event", max_pages=200, under="/newsroom/events")}
    kept = [i for i in found.values() if i.document_date is None or i.document_date.year >= FIRST_YEAR]
    return _with_text(kept, "event", fetch_bodies)


def ingest_eige_publications(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _with_text(_walk("/publications-resources/publications", "publication"), "publication", fetch_bodies)
