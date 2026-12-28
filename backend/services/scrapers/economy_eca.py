"""
ECA — European Court of Auditors (api_eca.md). /api/v2/eca.

The ECA's site (eca.europa.eu) is a SharePoint single-page app: the listing and
about pages render their content client-side, so ECA is read through Playwright.
Source map (verified 25 Jun 2026):
  - news        : /en/all-news          — .card blocks with a title link to
                  /en/news/<id> and a <time datetime="DD/MM/YYYY">.
  - publication : /en/search-publications — .media__body rows with .media__title a
                  (e.g. "Special report 16/2026: ...") linking to
                  /en/publications/<id> and a <time class="date" datetime="DD-MM-YYYY">.
                  The ECA audit output: special reports, reviews, opinions, annual
                  reports.
  - event       : /en/events            — .card-event blocks with a title link.
  - topic       : about + documents-and-research landing pages.

Playwright-only (SPA), so the refresh runs on the cron with Chromium. Reads from
economy_items (body row seeded by migration 168); 5 mandatory datapoints. Scope:
read:economy. No LLM is used.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from services.retention import FLOOR
from services.scrapers.challenge_guard import goto_or_stop, refuse_challenges
from services.scrapers.economy_common import (
    Item, clean, norm_url, extract_html, http_get, extract_pdf, decode_mixed,
)

_BASE = "https://www.eca.europa.eu"
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")

NEWS_PAGE = f"{_BASE}/en/all-news"
PUB_PAGE = f"{_BASE}/en/search-publications"
EVENTS_PAGE = f"{_BASE}/en/events"

_TOPIC_PATHS = [
    "/en/mission-vision-and-values",
    "/en/governance",
    "/en/organisation",
    "/en/legal-framework",
    "/en/history",
    "/en/what-we-do",
    "/en/the-eu-finances",
    "/en/international-overview",
    "/en/institutional-relations",
    "/en/transparency",
    "/en/topics",
    "/en/multiple-reports",
    "/en/annual-activity-reports",
    "/en/journal",
]

_DATE = re.compile(r"(\d{2})[/-](\d{2})[/-](\d{4})")


def _date(s: str) -> datetime | None:
    m = _DATE.search(s or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=timezone.utc)
    except ValueError:
        return None


def _abs(href: str) -> str:
    return norm_url(href if href.startswith("http") else _BASE + href)


# The rendered page is not the item's text. A news page holds its article twice, the second
# copy in a hidden block that the site's script decodes badly, and a publication page holds
# hidden SharePoint metadata ("|20d56233-...;#3346;#Katar�na KASZASOV�|...") or, for a record,
# only "Access document" and the summaries of OTHER reports. 81 ECA bodies stored U+FFFD,
# 29 the metadata, 27 other reports (18 Oct 2026). The site's own files are read instead:
#   news        : the article file the page loads, ECAHTMLNews/<id>/en/body.html, over the
#                 site's public SharePoint REST API (no browser, no consent banner);
#   publication : the English PDF, ECAPublications/<id>/<id>_EN.pdf.
_NEWS_BODY = "{base}/_api/web/getFileByServerRelativePath(decodedUrl='///ECAHTMLNews/{code}/en/body.html')/$value"
_PUB_PDF = "{base}/ECAPublications/{code}/{code}_EN.pdf"
_CODE = re.compile(r"/en/(news|publications)/([A-Za-z0-9][A-Za-z0-9_.-]+)/?$")


def news_body(url: str) -> tuple[str | None, str | None]:
    """(body_txt, body_html) of an ECA news item from its article file, or (None, None)."""
    m = _CODE.search(url or "")
    if not m or m.group(1) != "news":
        return None, None
    r = http_get(_NEWS_BODY.format(base=_BASE, code=m.group(2)))
    if r is None or not r.content:
        return None, None
    fragment = decode_mixed(r.content)
    text = clean(BeautifulSoup(fragment, "html.parser").get_text("\n", strip=True))
    if len(text) < 200:
        return None, None
    return text, clean(fragment)


def publication_pdf(url: str) -> str | None:
    """The text of an ECA publication's English PDF, or None."""
    m = _CODE.search(url or "")
    if not m or m.group(1) != "publications":
        return None
    pdf_url = _PUB_PDF.format(base=_BASE, code=m.group(2))
    r = http_get(pdf_url)
    if r is None or not r.content.startswith(b"%PDF"):
        return None
    text = extract_pdf(r.content)
    return text if text and len(text) >= 200 else None


def event_page(url: str) -> tuple[str | None, str | None, str | None]:
    """(body_txt, body_html, page_text). The page's own content, from the SharePoint fields of the served page. The rendered
    page gave the site's menu and cookie notice instead, and those were stored as the event's text."""
    r = http_get(url)
    if r is None:
        return None, None, None
    soup = BeautifulSoup(r.text, "html.parser")
    page_text = (soup.select_one("#DeltaPlaceHolderMain") or soup).get_text(" ", strip=True)
    fields = [d for d in soup.select("div.ms-rtestate-field") if d.get_text(strip=True)]
    fields = [d for d in fields if not any(d in other.descendants for other in fields)]
    if not fields:
        return None, None, page_text
    markup = "".join(str(d) for d in fields)
    block = BeautifulSoup(markup, "html.parser")
    for tag in block.find_all(["p", "li", "tr", "br", "h1", "h2", "h3", "h4", "div"]):
        tag.append("\n")
    for cell in block.find_all(["td", "th"]):
        cell.append(" ")
    lines = (" ".join(x.replace("\u200b", "").split()) for x in block.get_text().split("\n"))
    text = "\n".join(x for x in lines if x)
    if len(text) < 200:
        return None, None, page_text
    return clean(text), clean(markup), page_text


def own_body(url: str, item_type: str) -> tuple[str | None, str | None, str | None]:
    """(body_txt, body_html, source_kind) from the item's own file, or (None, None, None)."""
    if item_type == "news":
        txt, html = news_body(url)
        return (txt, html, "html") if txt else (None, None, None)
    if item_type == "publication":
        txt = publication_pdf(url)
        if txt:
            m = _CODE.search(url)
            pdf_url = _PUB_PDF.format(base=_BASE, code=m.group(2))
            return txt, f'<p>PDF document: <a href="{pdf_url}">{pdf_url}</a></p>', "pdf"
    return None, None, None


async def _render(page, url: str, settle: int = 3000) -> str | None:
    try:
        resp = await goto_or_stop(page, url, wait_until="networkidle", timeout=55000)
        await page.wait_for_timeout(settle)
    except Exception:
        return None
    if resp is None or resp.status != 200:
        return None
    return await page.content()


def _parse_news(html: str):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for card in soup.select(".card"):
        a = card.select_one('a[href*="/en/news/"], a[href]')
        if not a or not a.get("href") or "/en/" not in a["href"]:
            continue
        title = clean(a.get_text(" ", strip=True))
        if not title or len(title) < 8:
            continue
        t = card.select_one("time")
        doc_dt = _date(t.get("datetime") or t.get_text(strip=True)) if t else None
        out.append((_abs(a["href"]), title, doc_dt))
    return out


def _parse_publications(html: str):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for media in soup.select(".media, .media__body"):
        a = media.select_one(".media__title a[href], h3 a[href], a[href]")
        if not a or not a.get("href"):
            continue
        title = clean(a.get_text(" ", strip=True))
        if not title or len(title) < 8:
            continue
        t = media.select_one("time")
        doc_dt = _date(t.get("datetime") or t.get_text(strip=True)) if t else None
        out.append((_abs(a["href"]), title, doc_dt))
    return out


def _parse_events(html: str):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for card in soup.select(".card-event, .card"):
        a = card.select_one("a[href]")
        if not a or not a.get("href") or "/en/" not in a["href"]:
            continue
        title = clean(a.get_text(" ", strip=True))
        if not title or len(title) < 6:
            continue
        t = card.select_one("time")
        doc_dt = _date(t.get("datetime") or t.get_text(strip=True)) if t else None
        out.append((_abs(a["href"]), title, doc_dt))
    return out


async def _ingest_listing(url: str, parser, item_type: str, *, fetch_bodies: bool) -> list[Item]:
    from playwright.async_api import async_playwright
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        ctx = await b.new_context(user_agent=_UA)
        await refuse_challenges(ctx)
        page = await ctx.new_page()
        html = await _render(page, url)
        rows = parser(html) if html else []
        for purl, title, doc_dt in rows:
            if purl in seen:
                continue
            seen.add(purl)
            it = Item(body_code="eca", item_type=item_type, title=title[:300],
                      public_url=purl, document_date=doc_dt, creation_date=now,
                      source_kind="html", guid=purl)
            page_text = None
            if fetch_bodies:
                if item_type == "event":
                    txt, html, page_text = event_page(purl)
                    kind = "html"
                else:
                    txt, html, kind = own_body(purl, item_type)
                if txt:
                    it.body_txt, it.body_html, it.source_kind = txt, html, kind
                else:
                    dhtml = await _render(page, purl, settle=2000)
                    if dhtml:
                        it.body_txt, it.body_html = extract_html(dhtml)
            if item_type == "event" and it.document_date is None:
                it.document_date = _event_day(it.title, page_text, it.body_txt)
            items.append(it)
        await b.close()
    return items


_MONTH_NAMES = ("january february march april may june july august september october november december",
                "janvier février mars avril mai juin juillet août septembre octobre novembre décembre")
_MONTHS = {m: i for names in _MONTH_NAMES for i, m in enumerate(names.split(), 1)}
_D = r"(\d{1,2})(?:(?: and |-)\d{1,2})? (" + "|".join(_MONTHS) + r") (20\d\d)"
_WEEKDAY = r"(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day"
# A conference page names its day in one of these ways. A date alone is not read: the same pages
# name reports, earlier awards and past presidencies by their dates.
_HELD = tuple(re.compile(p, re.I) for p in (
    r"\b" + _D + r" ?(?:,| from) ?\d{1,2} ?[:.h] ?\d",          # "14 June 2024, 10:00"
    r"\bOn " + _WEEKDAY + " " + _D,                               # "On Thursday 27 October 2022"
    r"\b(?:meet|held) [^.]{0,40}?\bon " + _D,                     # "meet in Lisbon on 21 and 22 June 2021"
    r"^(?:Countdown )?" + _D,                                     # the text opens with the day
))


def _event_day(title: str, page_text: str | None, body_txt: str | None = None) -> datetime | None:
    """The first day of a conference, from a phrase that says when it is held. None before the
    floor, and None when the page names no day in one of those ways."""
    texts = [" ".join((t or "").replace("\u200b", "").split()) for t in (body_txt, page_text)]
    found = [m for i, t in enumerate(texts) for p in (_HELD if i == 0 else _HELD[:3]) for m in [p.search(t)] if m]
    if not found:
        return None
    m = found[0]
    try:
        day = datetime(int(m[3]), _MONTHS[m[2].lower()], int(m[1]), tzinfo=timezone.utc)
    except ValueError:
        return None
    return day if day.date().isoformat() >= FLOOR else None


def _page_title(soup) -> str:
    """The page's own title. Not the first <h1>: Court of Auditors pages open with a
    SharePoint breadcrumb heading, "Skip Navigation Links" + the page's internal name,
    and the real heading comes second. 12 of 14 topic rows were stored as "Skip
    Navigation Links Governance", "... OrgChartStructure" (18 Oct 2026), and the body
    fetcher then refused every real page because its text did not name such a title.
    og:title carries the heading the site shows ("Governance", "Organisation")."""
    og = soup.select_one('meta[property="og:title"]')
    if og and og.get("content") and clean(og["content"]):
        return clean(og["content"])
    for h in soup.select("main h1, h1"):
        t = clean(h.get_text(" ", strip=True))
        if t and not t.lower().startswith("skip navigation links"):
            return t
    return ""


async def _ingest_topics_async(*, fetch_bodies: bool) -> list[Item]:
    from playwright.async_api import async_playwright
    items: list[Item] = []
    now = datetime.now(timezone.utc)
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        ctx = await b.new_context(user_agent=_UA)
        await refuse_challenges(ctx)
        page = await ctx.new_page()
        for path in _TOPIC_PATHS:
            url = _BASE + path
            html = await _render(page, url, settle=2200)
            if not html:
                continue
            soup = BeautifulSoup(html, "html.parser")
            title = _page_title(soup)
            # The SPA h1 is a route slug; prefer a real heading or the slug text.
            if not title or "-" in title and " " not in title:
                title = clean(path.rsplit("/", 1)[-1].replace("-", " ").title())
            body_txt, body_html = (extract_html(html) if fetch_bodies else (None, None))
            items.append(Item(body_code="eca", item_type="topic", title=title[:300],
                              public_url=norm_url(url), creation_date=now, source_kind="html",
                              guid=norm_url(url), body_txt=body_txt, body_html=body_html))
        await b.close()
    return items


def ingest_eca_news(*, fetch_bodies: bool = True, **_) -> list[Item]:
    import asyncio
    return asyncio.run(_ingest_listing(NEWS_PAGE, _parse_news, "news", fetch_bodies=fetch_bodies))


def ingest_eca_publications(*, fetch_bodies: bool = True, **_) -> list[Item]:
    import asyncio
    return asyncio.run(_ingest_listing(PUB_PAGE, _parse_publications, "publication", fetch_bodies=fetch_bodies))


def ingest_eca_events(*, fetch_bodies: bool = True, **_) -> list[Item]:
    import asyncio
    return asyncio.run(_ingest_listing(EVENTS_PAGE, _parse_events, "event", fetch_bodies=fetch_bodies))


def ingest_eca_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    import asyncio
    return asyncio.run(_ingest_topics_async(fetch_bodies=fetch_bodies))
