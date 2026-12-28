"""
Fusion for Energy — F4E (api_euratom_ju.md). /api/v2/f4e.

fusionforenergy.europa.eu is a WordPress site, server-rendered, plain requests. Its
press releases and publications are listed as titled PDF links. Source map (verified
25 Jun 2026):
  - press_release : /press-releases/ — titled PDF links (multilingual; deduplicated
                    by title to one entry per release).
  - publication   : /publications/   — titled PDF links.
  - topic         : the about, fusion-explainer, ITER and governance pages.

F4E is the EU agency that manages Europe's contribution to ITER and the Broader
Approach fusion-energy projects. Reads from economy_items (body row seeded by
migration 188); 5 mandatory datapoints. Scope: read:economy. No LLM is used.

  - news          : the site's posts through WordPress's JSON API (/wp-json/wp/v2/posts, with the
    text inline). The press-releases page stopped adding PDFs after 5 March 2025; F4E's
    announcements have continued as news posts.

(The Governing Board "Meetings & Decisions" PDFs are a deeper follow-up: most are
untitled download links inside a meetings table rather than titled list items.)
"""
from __future__ import annotations

import html
import re
import time
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from services.retention import expired_item
from services.scrapers.economy_common import (
    Item, clean, norm_url, http_get, fetch_detail, snapshot_topics,
    extract_dateline_or_url_date, extract_url_date,
)

_LANG_SUFFIX = re.compile(r"[ _-]+(EN|ES|FR|IT|DE)$", re.I)
_NOISE = re.compile(r"\b(press[ _-]?release|factsheet|fact[ _-]?sheet|final|v\d+|sin)\b", re.I)


def _title_from_filename(url: str) -> str:
    stem = url.rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    stem = stem.replace("_", " ").replace("-", " ")
    stem = _LANG_SUFFIX.sub("", stem)
    stem = _NOISE.sub("", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" -_")
    return clean(stem[:1].upper() + stem[1:]) if stem else ""

_BASE = "https://fusionforenergy.europa.eu"
PRESS_PAGE = f"{_BASE}/press-releases/"
PUB_PAGE = f"{_BASE}/publications/"
NEWS_API = f"{_BASE}/wp-json/wp/v2/posts?per_page=100&_fields=date,link,title,content&page="
NEWS_MAX_PAGES = 30      # 11 pages held 1,025 posts on 27 Dec 2026

_TOPIC_PATHS = [
    "/our-mission-values/", "/what-is-fusion/", "/merits-of-fusion-energy/",
    "/developing-fusion/", "/iter/", "/the-device/", "/iter-the-story-so-far/",
    "/discover-the-benefits-of-fusion-for-europe/", "/governance-committees/",
    "/governance-committees/governing-board/", "/get-involved/",
    "/key-reference-documents/",
]


def _scrape_pdfs(url: str, item_type: str, *, fetch_bodies: bool, en_only: bool,
                 retained_only: bool = False) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    r = http_get(url)
    if r is None:
        return items
    soup = BeautifulSoup(r.text, "html.parser")
    main = soup.select_one("main") or soup
    for a in main.select('a[href*=".pdf"]'):
        href = a.get("href", "")
        if ".pdf" not in href.lower():
            continue
        fname = href.rsplit("/", 1)[-1]
        # press releases come in EN/ES/FR/IT; keep the EN copy (or the only copy)
        if en_only and re.search(r"[ _-](ES|FR|IT|DE)\.pdf$", fname, re.I):
            continue
        # title prefers the link text, else the filename
        title = clean(a.get_text(" ", strip=True))
        if not title or len(title) < 8 or title.upper() in ("EN", "ES", "FR", "IT", "DE"):
            title = _title_from_filename(href)
        if not title or len(title) < 6:
            continue
        u = norm_url(href if href.startswith("http") else _BASE + href)
        key = title.lower()
        if u in seen or key in seen:
            continue
        seen.add(u)
        seen.add(key)
        # F4E's listing markup carries NO date: no <time>, no date in the link
        # text (which is often just "EN"), nothing in the surrounding block. All
        # 157 stored press releases were therefore undated. The filename usually
        # embeds one, so set that here -- it is the only date available on a
        # discovery run -- and refine it below from the PDF's own dateline, which
        # is what the publisher actually printed.
        items.append(Item(body_code="f4e", item_type=item_type, title=title[:300],
                          public_url=u, document_date=extract_url_date(u),
                          creation_date=now, source_kind="pdf", guid=u))
    if retained_only:
        # The page lists releases since 2007; what retention removes is not read again each day.
        items = [it for it in items if not expired_item(item_type, it.document_date)]
    if fetch_bodies:
        for it in items:
            time.sleep(1.0)
            body_txt, body_html, kind = fetch_detail(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind in ("pdf", "html"):
                it.source_kind = kind
            # The dateline in the PDF beats the filename: five releases carry
            # `140620101200` (14 June 2010) in the name, which is when F4E
            # migrated the file, while the documents say 2006, 2007 and 2008.
            # Measured across all 157: 157/157 dated, 126 from the dateline,
            # 6 from a yearless dateline plus the filename's year, 19 from the
            # filename alone, and 6 where the two disagreed and the dateline won.
            dt, _prov = extract_dateline_or_url_date(body_txt or "", it.public_url)
            if dt is not None:
                it.document_date = dt
    return items


def _post_body(content: str) -> tuple[str | None, str | None]:
    """(text, html) of a post's content. One line per block: the posts split words across several
    inline links ("I|T|ER"), which a line-per-tag reading breaks apart."""
    soup = BeautifulSoup(content, "html.parser")
    for tag in soup(["script", "style", "noscript", "form", "iframe"]):
        tag.decompose()
    blocks = soup.find_all(["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "td", "th"])
    lines = [" ".join(b.get_text().split()) for b in blocks
             if not b.find_parent(["p", "li", "figcaption", "td", "th"])]
    text = "\n".join(line for line in lines if line) or " ".join(soup.get_text(" ").split())
    return (text.replace("\x00", ""), str(soup).replace("\x00", "")) if text else (None, None)


def ingest_f4e_news(*, fetch_bodies: bool = True, **_) -> list[Item]:
    """Every post, newest first; the whole archive is eleven requests with the text included."""
    items: list[Item] = []
    now = datetime.now(timezone.utc)
    total = 1
    for page in range(1, NEWS_MAX_PAGES + 1):
        if page > total:
            break
        if page > 1:
            time.sleep(1.0)
        r = http_get(f"{NEWS_API}{page}")
        if r is None:
            # A short list would read as complete: fail the read, the next run takes it whole.
            raise RuntimeError(f"f4e/news: page {page} of {total} of the posts API did not answer")
        total = int(r.headers.get("x-wp-totalpages") or total)
        posts = r.json()
        for post in posts:
            title = clean(html.unescape((post.get("title") or {}).get("rendered") or ""))
            link, stamp = post.get("link"), (post.get("date") or "")[:10]
            if not title or not link or not stamp:
                continue
            content = (post.get("content") or {}).get("rendered") or ""
            body_txt, body_html = _post_body(content) if fetch_bodies else (None, None)
            items.append(Item(body_code="f4e", item_type="news", title=title[:300], public_url=link,
                              document_date=datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc),
                              creation_date=now, source_kind="wp_json", guid=link,
                              body_txt=body_txt, body_html=body_html))
    return items


def ingest_f4e_press_releases(*, fetch_bodies: bool = True, **_) -> list[Item]:
    # Most file names carry no date; the PDF's own dateline does. Without it a release is undated and
    # the news write guard refuses it: 8 releases of 2022 to 2026 never came in (28 Dec 2026).
    # A release already held with its text is not fetched again.
    return _scrape_pdfs(PRESS_PAGE, "press_release", fetch_bodies=fetch_bodies, en_only=True,
                        retained_only=True)


def ingest_f4e_publications(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _scrape_pdfs(PUB_PAGE, "publication", fetch_bodies=False, en_only=False)


def ingest_f4e_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return snapshot_topics("f4e", _BASE, _TOPIC_PATHS, fetch_bodies=fetch_bodies)
