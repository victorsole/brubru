"""
EDPS — European Data Protection Supervisor (api_market.md L421-505). /api/v2/edps.

edps.europa.eu is a Drupal site, server-rendered and reachable with plain requests.
Its listings render as article.node--type-edpsweb-<kind> blocks with a .node__title,
a link field and a <time datetime>. Source map (verified 25 Jun 2026):
  - news          : /press-publications/press-news/news_en       (edpsweb-news)
  - press_release : /press-publications/press-news/press-releases_en (edpsweb-press-release; PDFs)
  - publication   : /press-publications/publications/annual-activity-reports_en
                    + /press-publications/publications/factsheets_en (edpsweb-publication; PDFs)
  - topic         : about + data-protection role/work + technology-monitoring + AI pages.

The EDPS is the EU's independent data-protection authority, supervising the EU
institutions and advising on data-protection legislation. Reads from economy_items
(body row seeded by migration 172); 5 mandatory datapoints. Scope: read:economy.
"""
from __future__ import annotations

import re

from datetime import datetime, timezone

from bs4 import BeautifulSoup

from services.scrapers.agency_consultations import _degraded, _fetch
from services.scrapers.economy_common import (parse_listing_date, 
    Item, clean, norm_url, http_get, fetch_detail, _iso_dt, snapshot_topics,
    intentionally_empty,
)

_BASE = "https://www.edps.europa.eu"

NEWS_PAGE = f"{_BASE}/press-publications/press-news/news_en"
PRESS_PAGE = f"{_BASE}/press-publications/press-news/press-releases_en"
PUB_PAGES = [f"{_BASE}/press-publications/publications/annual-activity-reports_en",
             f"{_BASE}/press-publications/publications/factsheets_en"]

# Addresses followed to where they answered on 28 Dec 2026 (the site moved under /our-work and /organisation).
_TOPIC_PATHS = [
    "/organisation_en",
    "/organisation/supervisor_en",
    "/our-work_en",
    "/our-work/legal-frameworks/data-protection_en",
    "/our-work/our-role-supervisor_en",
    "/our-work/our-role-advisor_en",
    "/our-work/search-publications/our-work-by-type/audits_en",
    "/data-protection/our-role-supervisor/complaints_en",
    "/our-work/search-publications/our-work-by-type/guidelines_en",
    "/our-work/our-role-technology-monitoring_en",
    "/our-work/search-publications/our-work-by-type/techdispatch_en",
    "/our-work/our-role-technology-monitoring/techsonar_en",
    "/our-work/our-role-dpos_en",
    "/our-work/cooperation_en",          # new page for the dead international-cooperation (A5, 2979b79a)
    "/our-work/our-role-under-ai-act_en",
    "/our-work/search-publications/subjects/artificial-intelligence_en",
]


def _best_link(node):
    for sel in ('a.edps-card-title-link[href]', '.field[class*="link"] a[href]', 'a[href$=".pdf"]', ".node__title a[href]"):
        a = node.select_one(sel)
        if a and a.get("href"):
            return a
    for a in node.select("a[href]"):
        if a.get("href") and not a.find("img") and len(a.get_text(strip=True)) > 3:
            return a
    return None


def _clean_href(href: str) -> str:
    """Some cards carry a padded link with one slash ("  https:/www.edps...")."""
    return re.sub(r"^https?:/+(?=www\.)", "https://", href.strip())


def _parse_nodes(html: str):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for node in soup.select('[class*="node--type-edpsweb"]'):
        if "node--view-mode-full" in (node.get("class") or []):
            continue          # the listing page's own wrapper, not a card: it pairs its title with a card's link
        te = node.select_one(".node__title, .edps-card-title")
        title = clean(te.get_text(" ", strip=True)) if te else ""
        a = _best_link(node)
        if not title or not a or not a.get("href"):
            continue
        href = _clean_href(a["href"])
        url = norm_url(href if href.startswith("http") else _BASE + href)
        t = node.select_one("time[datetime]")
        doc_dt = _iso_dt(t["datetime"]) if t and t.get("datetime") else None
        if doc_dt is None:        # the cards print "22 DEC 2026" (28 Dec 2026)
            day = node.select_one(".field--name-field-edpsweb-date")
            doc_dt = parse_listing_date(day.get_text(" ", strip=True)) if day else None
        out.append((url, title, doc_dt, ".pdf" in url.lower()))
    return out


def _scrape(pages, item_type: str, *, fetch_bodies: bool, must_list: bool = False) -> list[Item]:
    # EDPS sits behind a WAF that returns 202/empty (and 403 to curl) for raw HTTP
    # clients (Aug 2026), so http_get gets nothing. Render the listings through the
    # headless-browser WafBrowserFetcher (same tool as FRA / eu_osha); the
    # node--type-edpsweb markup the parser expects is unchanged.
    from services.scrapers.waf_browser_fetcher import WafBrowserFetcher
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    page_list = pages if isinstance(pages, list) else [pages]
    if must_list:       # the news listing: a plain read under our own name shows every card
        html_by_page = {page: _fetch(page) for page in page_list}
    else:
        with WafBrowserFetcher(refuse_challenges=True) as f:
            html_by_page = {page: getattr(f.fetch(page, strip_chrome=False), "html", None) for page in page_list}
    for page in page_list:
        html = html_by_page.get(page)
        if not html:
            continue
        for url, title, doc_dt, is_pdf in _parse_nodes(html):
            if url in seen:
                continue
            seen.add(url)
            items.append(Item(body_code="edps", item_type=item_type, title=title[:300],
                              public_url=url, document_date=doc_dt, creation_date=now,
                              source_kind="pdf" if is_pdf else "html", guid=url))
    if must_list and not items and any(html_by_page.values()):
        why = f"edps {item_type}: the page was read but 0 items were parsed"
        _degraded(why)
        raise RuntimeError(why)
    if fetch_bodies:
        for it in items:
            body_txt, body_html, kind = fetch_detail(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind in ("pdf", "html"):
                it.source_kind = kind
    return items


def ingest_edps_news(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _scrape(NEWS_PAGE, "news", fetch_bodies=fetch_bodies, must_list=True)


@intentionally_empty(
    "EDPS merged press-releases into the single press-news feed (Europa ECL "
    "migration, Aug 2026); `edps/news` carries it. Delete this marker when a "
    "distinct listing resurfaces."
)
def ingest_edps_press_releases(*, fetch_bodies: bool = True, **_) -> list[Item]:
    # EDPS collapsed press-releases + publications into the single press-news feed
    # (Europa ECL migration, Aug 2026): the old /press-releases_en and
    # /publications/*_en listings now all redirect to the same news content. Running
    # them here would mislabel news items as press_release, so return nothing until
    # a distinct source resurfaces. edps `news` carries the merged feed.
    return []


@intentionally_empty(
    "EDPS merged publications into the single press-news feed (Europa ECL "
    "migration, Aug 2026); `edps/news` carries it. Delete this marker when a "
    "distinct listing resurfaces."
)
def ingest_edps_publications(*, fetch_bodies: bool = True, **_) -> list[Item]:
    # See ingest_edps_press_releases: the distinct publications listing is gone;
    # returning [] avoids mislabeling the merged press-news feed as publications.
    return []


def ingest_edps_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    # edps.europa.eu rate-limits bursts; pace requests and retry harder.
    return snapshot_topics("edps", _BASE, _TOPIC_PATHS, fetch_bodies=fetch_bodies,
                           pace=1.0, retries=2)
