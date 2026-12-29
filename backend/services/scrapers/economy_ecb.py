"""
ECB + ECB Banking Supervision (SSM) ingestion for the /api/v2/ecb folder.

Verified source map (URL-verification pass, api_econ.md L70-279):
  - news         : RSS feeds (/rss/press.html, /rss/blog.html | SSM /rss/press.xml,
                   /rss/speeches.xml) -> item detail pages are SERVER-RENDERED HTML.
  - publications : ECB RSS (/rss/pub.html, /rss/wppub.html, /rss/statpress.html)
                   -> HTML or PDF; SSM publications listing is JS-rendered (Playwright).
  - events       : conferences listing is JS-rendered (Playwright) -> dated <dl> rows.
  - legal        : no RSS -> Cellar SPARQL (ECB as author), the canonical EU source.

Shared primitives live in economy_common. No LLM is used anywhere.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Iterable

import feedparser
import requests
from bs4 import BeautifulSoup

from services.news.page_widgets import is_site_furniture
from services.retention import FLOOR
from services.scrapers.economy_common import (
    note_partial_read, raise_if_blocked, brussels_day,
    Item, _UA, clean, norm_url, http_get, to_dt, fetch_detail, parse_listing_date,
)

# --- feed map --------------------------------------------------------------
ECB_FEEDS = {
    "news": [
        "https://www.ecb.europa.eu/rss/press.html",
        "https://www.ecb.europa.eu/rss/blog.html",
    ],
    "publication": [
        "https://www.ecb.europa.eu/rss/pub.html",
        "https://www.ecb.europa.eu/rss/wppub.html",
        "https://www.ecb.europa.eu/rss/statpress.html",
    ],
}
SSM_FEEDS = {
    "news": [
        "https://www.bankingsupervision.europa.eu/rss/press.xml",
        "https://www.bankingsupervision.europa.eu/rss/speeches.xml",
    ],
}

# JS-rendered listing pages (date-indexed <dl> injected client-side -> Playwright).
ECB_EVENT_PAGES = ["https://www.ecb.europa.eu/press/conferences/html/index.en.html"]
SSM_EVENT_PAGES = ["https://www.bankingsupervision.europa.eu/press/conferences/html/index.en.html"]
SSM_PUB_PAGES = ["https://www.bankingsupervision.europa.eu/press/other-publications/publications/html/index.en.html"]

_CELLAR_SPARQL = "http://publications.europa.eu/webapi/rdf/sparql"
_ECB_AUTHORITY = "http://publications.europa.eu/resource/authority/corporate-body/ECB"


# --- feed-driven ingestion (news, publications) ----------------------------
def _feed_entries(feed_url: str):
    r = http_get(feed_url)
    if r is None:
        return []
    return feedparser.parse(r.content).entries or []


def ingest_feeds(body_code: str, item_type: str, feed_urls: Iterable[str],
                 *, fetch_bodies: bool = True, limit_per_feed: int | None = None) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for feed_url in feed_urls:
        entries = _feed_entries(feed_url)
        if limit_per_feed:
            entries = entries[:limit_per_feed]
        for e in entries:
            link = norm_url(getattr(e, "link", "") or "")
            if not link or link in seen:
                continue
            seen.add(link)
            title = clean((getattr(e, "title", "") or "").strip()) or link
            summary = clean((getattr(e, "summary", "") or "").strip()) or None
            doc_dt = to_dt(getattr(e, "published_parsed", None) or getattr(e, "updated_parsed", None))
            it = Item(body_code=body_code, item_type=item_type, title=title, public_url=link,
                      summary=summary, document_date=doc_dt, creation_date=now,
                      guid=(getattr(e, "id", None) or link), source_kind="rss")
            if fetch_bodies:
                it.body_txt, it.body_html, it.source_kind = fetch_detail(link)
                if is_site_furniture(it.body_txt):  # no body is better than the menus (B243)
                    it.body_txt = it.body_html = None
            items.append(it)
    return items


def ingest_ecb_news(**kw) -> list[Item]:
    return ingest_feeds("ecb", "news", ECB_FEEDS["news"], **kw)


def ingest_ecb_publications(**kw) -> list[Item]:
    return ingest_feeds("ecb", "publication", ECB_FEEDS["publication"], **kw)


def ingest_ssm_news(**kw) -> list[Item]:
    return ingest_feeds("ecb_ssm", "news", SSM_FEEDS["news"], **kw)


# --- rendered listings (events, SSM publications) --------------------------
def scrape_rendered_listing(body_code: str, item_type: str, pages: Iterable[str],
                            *, fetch_bodies: bool = True, settle_ms: int = 6000) -> list[Item]:
    """Render a JS date-indexed list with Playwright and parse <dt>/<dd> rows."""
    from services.scrapers.waf_browser_fetcher import WafBrowserFetcher

    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    with WafBrowserFetcher(settle_ms=settle_ms, refuse_challenges=True) as fetcher:
        for page in pages:
            res = fetcher.fetch(page, strip_chrome=False)
            if not res.html:
                continue
            soup = BeautifulSoup(res.html, "html.parser")
            import re as _re
            base = _re.match(r"^(https?://[^/]+)", page).group(1)
            for dd in soup.find_all("dd"):
                a = dd.find("a", href=True)
                if not a:
                    continue
                href = a["href"]
                url = norm_url(href if href.startswith("http") else base + href)
                if url in seen or "/shared/" in url:
                    continue
                title = clean(a.get_text(" ", strip=True))
                if not title:
                    continue
                seen.add(url)
                dt_node = dd.find_previous_sibling("dt")
                doc_dt = parse_listing_date(dt_node.get_text(" ", strip=True)) if dt_node else None
                items.append(Item(body_code=body_code, item_type=item_type, title=title,
                                  public_url=url, document_date=doc_dt, creation_date=now,
                                  source_kind="html", guid=url))
    if fetch_bodies:
        for it in items:
            body_txt, body_html, kind = fetch_detail(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind == "pdf":
                it.source_kind = "pdf"
    return items


def ingest_ecb_events(**kw) -> list[Item]:
    return scrape_rendered_listing("ecb", "event", ECB_EVENT_PAGES, **kw)


def ingest_ssm_events(**kw) -> list[Item]:
    return scrape_rendered_listing("ecb_ssm", "event", SSM_EVENT_PAGES, **kw)


def ingest_ssm_publications(**kw) -> list[Item]:
    return scrape_rendered_listing("ecb_ssm", "publication", SSM_PUB_PAGES, **kw)


# --- press history (the ECB's own publications database) -------------------
# The RSS feeds hold the newest items only. Every page under /press/ is also a record of the database
# the website's own lists are built from: versions.json names the current copy, metadata.json its
# field order and size, and data/<n // 1000>/chunk_<n>.json holds the records, newest first.
_FOEDB = "https://www.ecb.europa.eu/foedb/dbs/foedb/publications.en"
HISTORY_SECTIONS = ("pr", "key", "inter", "blog")   # press releases, speeches, interviews, blog


def _foedb_json(url: str, get):
    r = get(url)
    if r is None:
        raise RuntimeError(f"ecb/press history: {url} not read")
    return r.json()


def list_press_history(get=None) -> tuple[dict, list[str]]:
    """({url: (title, date, summary)}, unread) of the four sections, dated FLOOR or later.

    The address is the English page's, normalised as the feed reader's is, so the two readers
    key one item once. A database that cannot be read raises: a part list is not the list.
    """
    get = get or http_get
    version = _foedb_json(f"{_FOEDB}/versions.json", get)[0]
    base = f"{_FOEDB}/{version['version']}/{version['hash']}"
    meta = _foedb_json(f"{base}/metadata.json", get)
    header, size, total = meta["header"], meta["chunk_size"], meta["total_records"]
    width = len(header)
    floor = date.fromisoformat(FLOOR)
    found: dict = {}
    for n in range((total + size - 1) // size):
        values = _foedb_json(f"{base}/data/{n // meta['chunk_group_size']}/chunk_{n}.json", get)
        if not values or len(values) % width:
            raise RuntimeError(f"ecb/press history: chunk {n} is not rows of {width} fields")
        newest = None
        for i in range(0, len(values), width):
            row = dict(zip(header, values[i:i + width]))
            when = brussels_day(datetime.fromtimestamp(row["pub_timestamp"], timezone.utc))
            newest = max(newest or when, when)
            if when.date() < floor:
                continue
            path = next((p for p in row["documentTypes"] or []
                         if p.split("/")[1:2] == ["press"] and p.split("/")[2] in HISTORY_SECTIONS
                         and p.endswith(".en.html")), None)
            if path is None:
                continue
            props = row["publicationProperties"] or {}
            url = norm_url("https://www.ecb.europa.eu" + path)
            title = clean((props.get("Title") or "").strip()) or url
            summary = clean(" ".join(props.get("Subtitle") or []).strip()) or None
            found[url] = (title, when, summary)
        if newest.date() < floor:
            break
    if not found:
        raise RuntimeError("ecb/press history: the database listed nothing")
    return found, []


# --- legal acts (Cellar SPARQL) --------------------------------------------
_LEGAL_CEILING = 9000   # well above what ECB has authored since 2019; reaching it is an error


def _read_ecb_legal_rows() -> list[dict]:
    """One reading of every ECB act Cellar holds in English, dated FLOOR or later."""
    query = f"""
PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
SELECT DISTINCT ?celex ?title ?date WHERE {{
  ?work cdm:work_created_by_agent <{_ECB_AUTHORITY}> .
  ?work cdm:resource_legal_id_celex ?celex .
  ?work cdm:work_date_document ?date .
  FILTER(?date >= "{FLOOR}"^^<http://www.w3.org/2001/XMLSchema#date>)
  ?exp cdm:expression_belongs_to_work ?work .
  ?exp cdm:expression_uses_language <http://publications.europa.eu/resource/authority/language/ENG> .
  ?exp cdm:expression_title ?title .
}}
LIMIT {_LEGAL_CEILING}
"""
    r = requests.get(_CELLAR_SPARQL,
                     params={"query": query, "format": "application/sparql-results+json"},
                     headers={"User-Agent": _UA, "Accept": "application/sparql-results+json"},
                     timeout=90)
    raise_if_blocked("ecb/legal", r.status_code)
    r.raise_for_status()
    rows = r.json()["results"]["bindings"]
    if len(rows) >= _LEGAL_CEILING:
        raise RuntimeError(f"ecb/legal: Cellar answered {len(rows)} rows, the ceiling; the list is cut")
    return rows


def fetch_ecb_legal_acts(limit: int = 0, **_) -> list[Item]:
    """Every ECB legal act dated FLOOR or later (Cellar, author = ECB). CELEX verbatim.

    `limit` is accepted for the sync registry and ignored: until 28 Dec 2026 it kept the newest
    few hundred only, and 505 of 755 acts since 2019 were never stored. Cellar is read twice and
    the two answers joined, because one answer can be short. Nothing read raises.
    """
    found: dict = {}        # celex -> (date, title)
    failures = []
    for attempt in (1, 2):
        try:
            rows = _read_ecb_legal_rows()
        except (requests.RequestException, ValueError, KeyError, RuntimeError) as exc:
            failures.append(f"read {attempt}: {type(exc).__name__} {exc}"[:160])
            continue
        for b in rows:
            celex = b.get("celex", {}).get("value")
            title = clean((b.get("title", {}).get("value") or "").strip())
            date_raw = (b.get("date", {}).get("value") or "")[:10]
            if not celex or not title:
                continue
            # several titles or dates on one act: always the same one, whatever the row order
            old = found.get(celex)
            found[celex] = (max(date_raw, old[0]), min(title, old[1])) if old else (date_raw, title)
    if not found:
        raise RuntimeError("ecb/legal: Cellar gave no act: " + ("; ".join(failures) or "two empty answers"))
    if failures:
        note_partial_read(f"Cellar read once only ({failures[0]})")

    now = datetime.now(timezone.utc)
    items: list[Item] = []
    for celex, (date_raw, title) in sorted(found.items()):
        try:
            doc_dt = datetime.fromisoformat(date_raw).replace(tzinfo=timezone.utc)
        except ValueError:
            doc_dt = None
        url = f"https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{celex}"
        items.append(Item(body_code="ecb", item_type="legal", title=title, public_url=url,
                          summary=f"ECB legal act — CELEX {celex}",
                          body_html=f'<p>{title}</p><p>CELEX <a href="{url}">{celex}</a></p>',
                          body_txt=f"{title}\nCELEX {celex}", document_date=doc_dt,
                          creation_date=now, source_kind="cellar", guid=celex,
                          extras={"celex": celex}))
    return items


# --- ECB Data Portal: catalogue of statistical datasets (dataflows) ---------
# The ECB Data Portal is a statistical/time-series database (millions of series),
# which does NOT fit the row-per-item model. The honest representation is a
# CATALOGUE: one item per SDMX dataflow (dataset), pointing to where the data
# lives + how to query it. The dataflow list comes from the SDMX structure API
# (returns SDMX-ML XML; the JSON variants 406 here).
def ingest_ecb_datasets(*, fetch_bodies: bool = True, **_):
    from xml.etree import ElementTree as ET
    from datetime import datetime, timezone
    from services.scrapers.economy_common import Item, clean
    url = "https://data-api.ecb.europa.eu/service/dataflow/ECB"
    r = http_get(url)
    if r is None:
        return []
    try:
        root = ET.fromstring(r.text)
    except ET.ParseError:
        return []
    ns = {"s": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure",
          "c": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common"}
    now = datetime.now(timezone.utc)
    items = []
    seen = set()
    for df in root.findall(".//s:Dataflow", ns):
        did = df.get("id")
        if not did or did in seen:
            continue
        seen.add(did)
        nm = df.find("c:Name", ns)
        name = clean(nm.text) if nm is not None and nm.text else did
        desc = df.find("c:Description", ns)
        portal = f"https://data.ecb.europa.eu/data/datasets/{did}"
        struct = f"https://data-api.ecb.europa.eu/service/datastructure/ECB/{did}"
        data_api = f"https://data-api.ecb.europa.eu/service/data/{did}"
        lines = [
            f"Dataset: {name}",
            f"Dataflow code: {did}",
            f"Description: {clean(desc.text)}" if (desc is not None and desc.text) else "",
            f"Browse: {portal}",
            f"Data (SDMX): {data_api}/<series key>?format=csvdata",
            f"Structure (SDMX): {struct}",
        ]
        lines = [l for l in lines if l]
        body_txt = clean("\n".join(lines))
        body_html = clean("<ul>" + "".join(f"<li>{l}</li>" for l in lines) + "</ul>")
        items.append(Item(body_code="ecb", item_type="dataset", title=name,
                          public_url=portal, summary=clean(f"ECB statistical dataset {did} — {name}"),
                          body_txt=body_txt, body_html=body_html,
                          document_date=None, creation_date=now,
                          source_kind="sdmx-catalogue", guid=did))
    return items
