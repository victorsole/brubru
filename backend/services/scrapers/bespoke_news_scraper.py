"""
Bespoke per-site news scraper (MEUB "News") — the holdout EU bodies that have no
RSS and don't use the EC ECL component. Each is a distinct JS-rendered CMS, so we
render with Playwright and extract items by a per-site **news-detail link rule**
(the URL signature that distinguishes real articles from nav). Date is taken from
the URL where the site encodes it.

NO LLM / NO Anthropic. Link rules discovered 1 Jun 2026 by harvesting each site's
rendered DOM. Many sites wrap the article link around an image (empty anchor text),
so the title resolver falls back: anchor text -> aria-label/title attr -> img alt
-> slug-derived headline. CJEU press releases are dated PDFs on the jcms query page
(rich anchor titles); EEAS surfaces its delegation press releases (HQ items AJAX-load
and are not captured). EDPS, EUAA, CdT use the slug/attr fallback.
"""

from __future__ import annotations

import copy
import html as _html
import logging
import re
from datetime import date, timedelta
from typing import Dict, List, Optional
from urllib.parse import urljoin, urlparse, unquote

from bs4 import BeautifulSoup

from services.scrapers.dg_news_scraper import _clean, _canon_url, _slug_id
from services.scrapers.economy_common import (
    _NON_PUBLICATION_DATE_CLASSES, extract_item_date, parse_listing_date,
)

logger = logging.getLogger(__name__)


def _base(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


def _attr(name: str, attrs: str):
    m = re.search(name + r'="([^"]*)"', attrs)
    return m.group(1) if m else None


def _slug_title(path: str) -> str:
    """Derive a readable headline from the URL slug (sentence case).

    Used when the article anchor wraps only an image / icon and the real
    title lives in a sibling heading node that we don't have a handle on.
    """
    seg = [x for x in path.rstrip("/").split("/") if x][-1]
    seg = seg[:-3] if seg.endswith("_en") else seg
    seg = re.sub(r"^\d{4,}[_-]?", "", seg)            # strip leading id/date
    text = unquote(seg).replace("-", " ").replace("_", " ").strip()
    text = re.sub(r"\s+", " ", text)
    return (text[:1].upper() + text[1:]) if text else ""


# A title attribute that is a call to action, not the item's title. ENISA writes
# `title="Acess to the publication: <title>"` (sic) on every card link.
# Link text that is a button, not a headline. Kept out of the "text" source so it can
# never replace a real title taken from a card's other link.
_CTA_TEXT = re.compile(r"^\s*(?:read|learn|find out|discover|see|view)\s+(?:more|all|the full)\b|"
                       r"^\s*acc?ess\s+(?:to\s+)?the\s+(?:publication|article|story)\b", re.I)
_ATTR_TITLE_PREFIX = re.compile(r"^\s*(?:acc?ess\s+to\s+the\s+publication|read\s+more)\s*:\s*", re.I)
# A machine token is not a headline. CPVO's image links carry
# alt="field_file_image_title_text" -- the Drupal FIELD NAME, not a description -- which
# is 27 characters and therefore passed the length check and was stored as the title of a
# news item (24 Sep 2026). No headline is a single lowercase word run joined by
# underscores or hyphens, so this costs nothing and stops the class.
_MACHINE_TOKEN = re.compile(r"^[a-z0-9]+(?:[_-][a-z0-9]+){2,}$")


def _is_machine_token(value: str) -> bool:
    return bool(_MACHINE_TOKEN.match(value.strip()))


# A link that wraps a whole card carries the headline as a heading INSIDE it. CPVO's
# card is one <a> around type label, <h2> headline, teaser and date: the whole text was
# stored as the title when it fitted 220 characters ("Official Announcement Official
# Publications 5.2026 The Official Gazette of the CPVO has been published. ... 15 October
# 2026"), the slug when it did not (18 Oct 2026).
_INNER_HEADING = re.compile(r"<h([1-4])\b[^>]*>(.*?)</h\1\s*>", re.S | re.I)


def _resolve_title_with_source(attrs: str, inner: str, path: str) -> tuple[str | None, str]:
    """(title, source): heading inside the anchor -> anchor text -> aria-label/title
    attr -> img alt -> slug.

    The source matters because a card links one item twice: an image link first (no
    text, so the title comes from an attribute or the image's alt text: "Banner
    promoting the ENISA NIS 360 report...") and the headline link after it. The caller
    lets a later anchor-TEXT title replace an earlier fallback (15 Sep 2026: 19 of 20
    ENISA titles were the attribute or the alt text)."""
    # Same bounds as anchor text: the CJEU's `<a><h3>Information</h3></a>` stays refused.
    for hm in _INNER_HEADING.finditer(inner or ""):
        h = _clean(hm.group(2))
        if 15 <= len(h) <= 220 and not _CTA_TEXT.match(h):
            return h, "text"
    t = _clean(_html.unescape(inner))
    if 15 <= len(t) <= 220 and not _CTA_TEXT.match(t):
        return t, "text"
    for a in ("aria-label", "title"):
        v = _attr(a, attrs)
        if v:
            v = _ATTR_TITLE_PREFIX.sub("", _clean(_html.unescape(v)))
            if 15 <= len(v) <= 220 and not _is_machine_token(v):
                return v, "attr"
    alt = re.search(r'alt="([^"]{15,220})"', inner)
    if alt and not _is_machine_token(_clean(alt.group(1))):
        return _clean(alt.group(1)), "alt"
    st = _slug_title(path)
    return (st, "slug") if len(st) >= 12 else (None, "none")


def _resolve_title(attrs: str, inner: str, path: str) -> str | None:
    """Title resolution: anchor text -> aria-label/title attr -> img alt -> slug."""
    return _resolve_title_with_source(attrs, inner, path)[0]


# Per-site config: institution, source_key, url (news page), link_re (matched
# against the href PATH), optional date_re (groups -> y[,m[,d]]), item_type.
BESPOKE_SOURCES: List[Dict] = [
    # `required`: an institution that publishes every working day. Parsing ZERO items
    # from it is a failure of ours (block page, consent wall, changed markup), never a
    # quiet publisher, so sync_bespoke_news exits non-zero instead of DEGRADED/0.
    {"institution": "COUNCIL", "url": "https://www.consilium.europa.eu/en/press/press-releases/",
     "link_re": r"/en/press/press-releases/\d{4}/\d{2}/\d{2}/[^/]+", "date_re": r"/press-releases/(\d{4})/(\d{2})/(\d{2})/", "type": "press",
     "required": True,
     # Read FIRST, before the browser. The listing page sits behind a WAF (403 to a
     # plain client) while this feed answers 200 with real titles, summaries and
     # timestamps (measured 15 Sep 2026). The Playwright listing stays as fallback.
     "rss": "https://www.consilium.europa.eu/en/rss/pressreleases.ashx"},
    {"institution": "ECA", "url": "https://www.eca.europa.eu/en/all-news",
     "link_re": r"/en/news/[A-Za-z0-9][A-Za-z0-9_-]{4,}", "date_re": r"NEWS(\d{4})[_-](\d{2})", "type": "news"},
    {"institution": "EIB", "url": "https://www.eib.org/en/press/all/index.htm",
     "link_re": r"/en/press/(?:all|news)/[a-z0-9][a-z0-9-]{8,}", "type": "press"},
    # `exclude` added 11 Sep 2026: "Access all stories" links to the stories hub and
    # was stored as a news row.
    {"institution": "COR", "url": "https://www.cor.europa.eu/en/news",
     "link_re": r"/en/news/(?:stories/)?[a-z0-9][a-z0-9-]{8,}",
     "exclude": ["/en/news/all-stories"], "type": "news"},
    {"institution": "OMBUDSMAN", "url": "https://www.ombudsman.europa.eu/en/news-documents",
     "link_re": r"/en/news-document/en/\d+", "type": "news"},
    {"institution": "ECHA", "url": "https://echa.europa.eu/news",
     "link_re": r"/-/[a-z][a-z0-9-]{15,}", "type": "news"},
    # ECHA's news ALERTS stopped on 17 August 2026 (checked at the source on 24 Sep:
    # the alerts archive's newest entry is that day), and its live stream moved to the
    # weekly. Without this the feed showed a 37-day-old agency that in fact publishes
    # every Tuesday. The date is in the URL, month spelled out.
    {"institution": "ECHA", "url": "https://echa.europa.eu/news-and-events/e-news-archive",
     "link_re": r"/view-article/-/journal_content/title/echa-weekly-\d{1,2}-[a-z]+-20\d\d",
     "date_re": r"echa-weekly-(\d{1,2})-([a-z]+)-(20\d\d)",
     "source_key": "ECHA_WEEKLY", "type": "news", "limit": 30,
     # The archive's link text is only the day ("23 September"), so the parser would
     # fall back to the URL slug ("Echa weekly 23 september 2026").
     "title_template": "ECHA Weekly, {date.day} {date:%B %Y}"},
    {"institution": "ENISA", "url": "https://www.enisa.europa.eu/news",
     "link_re": r"/news/[a-z][a-z0-9-]{9,}", "type": "news"},
    {"institution": "EUIPO", "url": "https://www.euipo.europa.eu/en/news-and-events",
     "link_re": r"/en/news/(?:podcasts/)?[a-z][a-z0-9-]{9,}", "type": "news"},
    # `exclude` added 11 Sep 2026: without it this rule matched the listing page's own
    # URL, which was stored as a news row titled "Press Releases and News".
    {"institution": "EUAA", "url": "https://www.euaa.europa.eu/news-events/press-releases",
     "link_re": r"/news-events/[a-z][a-z0-9-]{9,}",
     "exclude": ["/news-events/press-releases", "/news-events/news", "/news-events/events"], "type": "news"},
    {"institution": "EUROJUST", "url": "https://www.eurojust.europa.eu/media-and-events/press-releases-and-news",
     "link_re": r"/news/[a-z][a-z0-9-]{9,}", "type": "news"},
    {"institution": "FRA", "url": "https://fra.europa.eu/en/news-and-events/news",
     "link_re": r"/en/news/\d{4}/[a-z0-9-]{5,}", "date_re": r"/news/(\d{4})/", "type": "news"},
    {"institution": "EU-OSHA", "source_key": "OSHA", "url": "https://osha.europa.eu/en/oshnews",
     "link_re": r"/en/oshnews/[a-z][a-z0-9-]{9,}", "type": "news"},
    {"institution": "ACER", "url": "https://www.acer.europa.eu/news-and-events/news",
     "link_re": r"/news/[a-z][a-z0-9-]{9,}", "type": "news"},
    {"institution": "ECDC", "url": "https://www.ecdc.europa.eu/en/news-events",
     "link_re": r"/en/news-events/[a-z][a-z0-9-]{9,}", "type": "news"},
    {"institution": "CEPOL", "url": "https://www.cepol.europa.eu/newsroom/news/news",
     "link_re": r"/newsroom/news/[a-z][a-z0-9-]{9,}", "type": "news"},
    {"institution": "EIT", "url": "https://www.eit.europa.eu/news-events/news",
     "link_re": r"/news-events/news/[a-z][a-z0-9-]{5,}", "type": "news"},
    {"institution": "CPVO", "url": "https://cpvo.europa.eu/en/news-and-events/news",
     "link_re": r"/en/news-and-events/news/[a-z][a-z0-9-]{5,}", "type": "news"},
    {"institution": "CDT", "url": "https://cdt.europa.eu/en/news",
     "link_re": r"^/en/news/[a-z0-9][a-z0-9-]{5,}$", "type": "news"},
    # --- added 1 Jun 2026: image-wrapped-anchor sites (title via slug fallback) ---
    {"institution": "EDPS", "url": "https://www.edps.europa.eu/press-publications/press-news/press-releases_en",
     "link_re": r"^/press-publications/press-news/press-releases/\d{4}/[a-z0-9-]{8,}",
     "date_re": r"/press-releases/(\d{4})/", "type": "press"},
    {"institution": "EUAA", "url": "https://www.euaa.europa.eu/news-events/press-releases",
     "link_re": r"^/news-events/[a-z][a-z0-9-]{9,}$",
     "exclude": ["/news-events/press-releases", "/news-events/news", "/news-events/events"], "type": "news"},
    # EEAS is handled by a dedicated card parser (see EEAS_SOURCES / scrape_eeas)
    # because its filter pages are card aggregators with real titles, not a single
    # link signature.
    # CJEU: the jcms query page lists every press release as a dated PDF with a
    # rich anchor title; newest-first, so cap to keep the archive from flooding.
    {"institution": "CJEU", "url": "https://curia.europa.eu/jcms/jcms/Jo2_7052/en/?jsp=jcore/query.jsp",
     "link_re": r"(?:^|/)upload/docs/application/pdf/\d{4}-\d{2}/cp\d+en\.pdf$",
     "date_re": r"/pdf/(\d{4})-(\d{2})/", "type": "press", "limit": 60},
]

_A = re.compile(r'<a\b([^>]*)\bhref="([^"#?]+)"([^>]*)>(.*?)</a>', re.S)


# ---------------------------------------------------------------------------
# Dates from the item's own LISTING CARD (11 September 2026)
# ---------------------------------------------------------------------------
# Measured that day with this parser on the live listings, no database writes: 17
# of the 20 configs above dated few or none of their items (EIT 0 of 49, EIB 0 of
# 17, ENISA 0 of 14, ...). Only `date_re` read a date, and only from the URL. The
# date was printed on the listing all along -- ACER `related-new-date`, EIB
# `card-row-date`, a <time datetime> on EUAA and EU-OSHA, plain "September 09,
# 2026" text on EUIPO -- and rows were dated at all only because a backfill later
# read each item page.
#
# Why the CARD and not the item page: a card belongs to its item by construction.
# An item page can carry OTHER items' dates -- related publications, "latest news"
# rails -- and the first <time> on it is not guaranteed to be the page's own.
#
# Checked before trusting it: across ENISA, EUROJUST, OSHA, ACER, ECDC, EIT, COR,
# CEPOL, CDT and EUAA, the card date and the item page's own date agreed on every
# item where both existed (about 25), none disagreed.
#
# The card is the largest ancestor of the item's link that contains no OTHER item
# link (by the config's own link rule). Capped, so a page listing a single item
# cannot hand its whole body over as "the card".
_CARD_MAX_HTML = 20000
# Any 3-9 letter word in the month slot, abbreviations included ("01 Sept 2026" on
# CEPOL, "Jun. 22, 2026"): parse_listing_date then keeps only real month names, and
# its table knows "sept", which a full-names-only pattern and strptime's %b do not.
_CARD_DAY_FIRST = re.compile(r"\b\d{1,2}\s+[A-Za-z]{3,9}\.?\s+\d{4}\b")
_CARD_MONTH_FIRST = re.compile(r"\b[A-Za-z]{3,9}\.?\s+\d{1,2},\s*\d{4}\b")


def _card_text_date(card) -> Optional[date]:
    """The card's only written-out date, or None.

    EUIPO prints "September 09, 2026" in a styling span with no date class, so no
    structured carrier sees it. Taken only when the card holds exactly ONE distinct
    date, after removing elements whose class says the date is something other than
    publication (a deadline, an event) -- a card announcing "apply by 30 September
    2026" must not be stored as published on 30 September.
    """
    c = copy.copy(card)
    for el in c.find_all(class_=True):
        # An element inside one already removed is still in this list, with its attributes
        # gone: reading its class raised AttributeError and failed the whole source (EDPS,
        # every run from 1 Dec 2026, once a card nested two such elements).
        if el.decomposed:
            continue
        tokens = [t.lower() for t in (el.get("class") or [])]
        if any(bad in t for t in tokens for bad in _NON_PUBLICATION_DATE_CLASSES):
            el.decompose()
    text = c.get_text(" ", strip=True)
    found = set()
    for rx in (_CARD_DAY_FIRST, _CARD_MONTH_FIRST):
        for m in rx.finditer(text):
            dt = parse_listing_date(m.group(0))
            if dt is not None:
                found.add(dt.date())
    if len(found) != 1:
        return None
    nd = found.pop()
    if not (date(1990, 1, 1) <= nd <= date.today() + timedelta(days=1)):
        return None
    return nd


def _card_date(soup, key: str, is_item_link, absolute) -> Optional[date]:
    """Publication date from the listing card of the item whose canonical URL is `key`."""
    for a in soup.find_all("a", href=True):
        if _canon_url(absolute(a["href"])) != key:
            continue
        card = a
        while card.parent is not None and card.parent.name not in ("body", "html", "[document]"):
            items_in_parent = {_canon_url(absolute(x["href"]))
                               for x in card.parent.find_all("a", href=True)
                               if is_item_link(x["href"])}
            if len(items_in_parent) > 1:
                break
            card = card.parent
        card_html = str(card)
        if len(card_html) > _CARD_MAX_HTML:
            continue
        dt, _carrier = extract_item_date(card_html)
        if dt is not None:
            return dt.date()
        nd = _card_class_numeric_date(card)
        if nd is not None:
            return nd
        nd = _card_text_date(card)
        if nd is not None:
            return nd
    return None


# The date alone, or followed by ECHA's regulation tags ("17/06/2026 | REACH | CLP").
_NUMERIC_DMY = re.compile(r"^\s*(\d{1,2})[./](\d{1,2})[./](\d{4})\s*(?:\|[\sA-Za-z0-9|&/-]*)?$")


def _card_class_numeric_date(card) -> Optional[date]:
    """A numeric date in an element whose CLASS says it is the date: ECHA prints
    `<dd class="NewsDate">24/09/2026</dd>` under each headline, and its article pages
    carry no date at all (the 24 Sep 2026 release has only "ECHA/NR/26/27"), so this
    card is the only carrier. Every ECHA news item since 17 Aug was refused as
    undated for want of it.

    Read DAY-FIRST (the convention on every EU site) and only when the element's
    whole text is the date, its class is not a deadline/event class, and the card
    holds exactly one such date. A slash date in running text is never read here:
    "09/10/2026" alone cannot say which convention its author used."""
    found = set()
    for el in card.find_all(class_=True):
        tokens = [t.lower() for t in (el.get("class") or [])]
        if not any("date" in t for t in tokens):
            continue
        if any(bad in t for t in tokens for bad in _NON_PUBLICATION_DATE_CLASSES):
            continue
        m = _NUMERIC_DMY.match(el.get_text(" ", strip=True))
        if not m:
            continue
        try:
            found.add(date(int(m.group(3)), int(m.group(2)), int(m.group(1))))
        except ValueError:
            continue
    if len(found) != 1:
        return None
    nd = found.pop()
    return nd if date(1990, 1, 1) <= nd <= date.today() + timedelta(days=1) else None


_MONTHS = {m: i for i, m in enumerate(
    ("january february march april may june july august september october november december").split(), 1)}


def _date_from_url(date_re, url: str):
    """The day a URL names, or None.

    Reads three captured groups in any order, because publishers disagree: most name
    the day as `/2026/04/05/`, ECHA names it `.../echa-weekly-23-september-2026`. A
    numeric-only reader left every ECHA weekly undated, so the write guard refused the
    whole stream and the feed stopped on 17 August 2026.

    The four-digit group is the year, a month NAME is the month, and what remains is
    read as (month, day) in that order, which is what every numeric pattern here uses.
    """
    if not date_re:
        return None
    m = date_re.search(url)
    if not m or len(m.groups()) < 3:
        return None
    groups = [(g or "").strip() for g in m.groups()[:3]]
    year = next((int(g) for g in groups if g.isdigit() and len(g) == 4), None)
    month = next((_MONTHS[g.lower()] for g in groups if g.lower() in _MONTHS), None)
    rest = [int(g) for g in groups if g.isdigit() and len(g) != 4]
    if year is None:
        return None
    if month is None:
        if len(rest) != 2:
            return None
        month, day = rest
    elif len(rest) == 1:
        day = rest[0]
    else:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_bespoke(html: str, cfg: Dict) -> List[Dict]:
    # Relative hrefs resolve against a page's <base href> if present (CJEU sets
    # <base href=".../site/">), otherwise against the page URL.
    bm = re.search(r'<base[^>]+href="([^"]+)"', html or "", re.I)
    # The base itself may be relative: the Ombudsman declares `<base href="/">`, and
    # joining a link against "/" produced `/en/news-document/en/231701` -- a URL
    # nothing can fetch, stored for 17 rows beside absolute twins of 9 of them.
    resolve_base = urljoin(cfg["url"], bm.group(1)) if bm else cfg["url"]
    link_re = re.compile(cfg["link_re"])
    date_re = re.compile(cfg["date_re"]) if cfg.get("date_re") else None
    exclude = set(cfg.get("exclude") or [])
    limit = cfg.get("limit")
    out: List[Dict] = []
    seen: set = set()
    by_key: Dict[str, Dict] = {}
    soup = None      # parsed once, and only if some item needs its card read

    def _absolute(href: str) -> str:
        href = href.strip()
        return href if href.startswith("http") else urljoin(resolve_base, href)

    def _is_item_link(href: str) -> bool:
        p = urlparse(href.strip()).path
        return p.rstrip("/") not in exclude and bool(link_re.search(p))
    for m in _A.finditer(html or ""):
        if limit and len(out) >= limit:
            break
        pre, href, post, inner = m.group(1), m.group(2), m.group(3), m.group(4)
        # ENISA writes `href="/news/slug "`. The space went into source_url AND
        # entry_key, so the same article was stored once with it and once without.
        href = href.strip()
        attrs = pre + post
        path = urlparse(href).path
        if path.rstrip("/") in exclude:
            continue
        if not link_re.search(path):
            continue
        title, title_source = _resolve_title_with_source(attrs, inner, path)
        if not title:
            continue
        url = href if href.startswith("http") else urljoin(resolve_base, href)
        key = _canon_url(url)
        if key in seen:
            prev = by_key.get(key)
            if prev is not None and title_source == "text" and prev["_title_source"] != "text":
                prev["title"], prev["_title_source"] = title[:480], "text"
            continue
        seen.add(key)
        nd = None
        day_precise = False
        nd = _date_from_url(date_re, url)
        day_precise = nd is not None
        if not day_precise:
            # A URL that names only a year or a month is not a publication date, and
            # it is never stored as one: FRA's /news/2026/ became 1 January on 57 rows,
            # the CJEU's /pdf/2026-04/ the 1st of April on 50 (15 Sep 2026). The card's
            # real date is used; without one the item goes out UNDATED, so the write
            # guard dates a new item from its own page (or its PDF's dateline) or
            # refuses it, and the upsert leaves an existing row's date alone instead of
            # overwriting a corrected date with the placeholder on every sync.
            if soup is None:
                soup = BeautifulSoup(html or "", "html.parser")
            nd = _card_date(soup, key, _is_item_link, _absolute)
        if nd is not None and cfg.get("title_template"):
            # A listing whose link text is just a day needs the title built, not guessed.
            title = cfg["title_template"].format(date=nd)
        item = {
            "title": title[:480], "summary": None, "news_date": nd, "image_url": None,
            "source_url": url, "external_id": _slug_id(url), "item_type": cfg.get("type", "news"),
            "institution": cfg["institution"], "commission_dg": None,
            "source_key": cfg.get("source_key") or cfg["institution"],
            "entry_key": key, "_title_source": title_source,
        }
        by_key[key] = item
        out.append(item)
    for item in out:
        item.pop("_title_source", None)
    return out


_ATOM_NS = "{http://www.w3.org/2005/Atom}"


def parse_rss_items(xml: bytes | str, cfg: Dict) -> List[Dict]:
    """Items from an RSS 2.0 feed, shaped exactly like parse_bespoke's output.

    entry_key is `_canon_url(link)`, the same identity the listing parser writes, so
    a row first seen on the listing page and later in the feed is one row. Links not
    matching the source's `link_re` are dropped for the same reason the listing
    parser drops them. Date: the URL's own date (`date_re`), else the item's
    `a10:updated` / `pubDate`; never the fetch time.
    """
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    try:
        root = ET.fromstring(xml if isinstance(xml, (bytes, bytearray)) else xml.encode("utf-8"))
    except ET.ParseError:
        return []
    link_re = re.compile(cfg["link_re"])
    date_re = re.compile(cfg["date_re"]) if cfg.get("date_re") else None
    out: List[Dict] = []
    seen: set = set()
    for item in root.iter("item"):
        url = (item.findtext("link") or "").strip()
        title = _clean(item.findtext("title") or "")
        if not url or not title or not link_re.search(urlparse(url).path):
            continue
        key = _canon_url(url)
        if key in seen:
            continue
        seen.add(key)
        nd = _date_from_url(date_re, url)
        if nd is None:
            raw = (item.findtext(f"{_ATOM_NS}updated") or "").strip()
            if len(raw) >= 10 and re.match(r"\d{4}-\d{2}-\d{2}", raw):
                nd = date(int(raw[:4]), int(raw[5:7]), int(raw[8:10]))
            else:
                try:
                    nd = parsedate_to_datetime(item.findtext("pubDate") or "").date()
                except (TypeError, ValueError):
                    nd = None
        summary = _clean(item.findtext("description") or "") or None
        out.append({
            "title": title[:480], "summary": summary, "news_date": nd, "image_url": None,
            "source_url": url, "external_id": _slug_id(url), "item_type": cfg.get("type", "news"),
            "institution": cfg["institution"], "commission_dg": None,
            "source_key": cfg.get("source_key") or cfg["institution"],
            "entry_key": key,
        })
    return out


def _fetch_rss(cfg: Dict) -> List[Dict]:
    """The source's RSS feed, or [] on any failure (the caller then renders the page)."""
    import requests
    try:
        r = requests.get(cfg["rss"], timeout=30)
    except Exception as e:
        logger.warning(f"[BESPOKE-NEWS] rss fetch failed {cfg['rss']}: {type(e).__name__}: {e}")
        return []
    if r.status_code != 200:
        logger.warning(f"[BESPOKE-NEWS] rss HTTP {r.status_code} {cfg['rss']}")
        return []
    items = parse_rss_items(r.content, cfg)
    if not items:
        logger.warning(f"[BESPOKE-NEWS] rss parsed 0 items {cfg['rss']} ({len(r.content)} bytes)")
    return items


class BespokeFetchError(RuntimeError):
    """The listing page could not be fetched at all.

    Distinct from "fetched fine and parsed to zero", and the distinction is the
    whole point: this function used to swallow a fetch failure, log a warning and
    return [], which is indistinguishable from a quiet source. COUNCIL news went
    70 days without a single row while the nightly job recorded `success` 352
    times, because an empty list is not an error anywhere up the chain.
    """


def scrape_bespoke(cfg: Dict, fetcher) -> List[Dict]:
    """Items from one bespoke listing page.

    Raises BespokeFetchError when the page cannot be fetched, so the caller can
    report an unreachable source rather than an empty one. Returns [] only when
    the page really did fetch and yield nothing.
    """
    if cfg.get("rss"):
        rss_items = _fetch_rss(cfg)
        if rss_items:
            return rss_items
    try:
        res = fetcher.fetch(cfg["url"], expand_accordions=False, strip_chrome=False)
    except Exception as e:
        logger.warning(f"[BESPOKE-NEWS] fetch failed {cfg['url']}: {e}")
        raise BespokeFetchError(f"{cfg['institution']}: {type(e).__name__}: {e}") from e
    html = res.html or ""
    if not html:
        # The fetcher catches the browser's exception and returns it in `error`. Saying
        # only "empty response body" hid it: OMBUDSMAN and EDPS failed every run from
        # 7 Oct 2026 with nothing in the log to say why (8 Oct 2026).
        why = getattr(res, "error", None) or "no HTML and no error"
        raise BespokeFetchError(f"{cfg['institution']}: empty response body ({why[:300]})")
    items = parse_bespoke(html, cfg)
    # A WAF answers with a real, non-empty HTML page and an HTTP error status.
    # consilium.europa.eu returns 403 to a non-browser client (measured 15 Sep 2026),
    # and such a page parsed to zero items, which the caller could only report as a
    # quiet publisher: Council news last landed 9 Sep while every run said success.
    # Only an error status WITH nothing parsed is unreachable. ECHA's first response
    # is also a 403, yet its JS challenge clears and the rendered page carries the
    # listing, so a status check on its own would fail a source that works.
    status = getattr(res, "nav_status", None)
    if not items and isinstance(status, int) and status >= 400:
        # ONE retry after a pause (28 Sep 2026). ECHA's e-news archive answered the
        # Railway container with the challenge stub on 8 runs in 3 days, yet cleared on
        # the next navigation once the browser held the challenge cookie (measured in
        # the container: 200, 228 KB). A persistent block still fails below.
        import time as _time
        _time.sleep(6)
        try:
            res = fetcher.fetch(cfg["url"], expand_accordions=False, strip_chrome=False)
            html = res.html or ""
            items = parse_bespoke(html, cfg) if html else []
            status = getattr(res, "nav_status", None)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[BESPOKE-NEWS] retry failed {cfg['url']}: {e}")
    if not items and isinstance(status, int) and status >= 400:
        raise BespokeFetchError(
            f"{cfg['institution']}: HTTP {status} from {cfg['url']} and 0 items parsed "
            f"({len(html)} chars: a block/challenge page, not a listing)")
    if not items:
        logger.info(f"[BESPOKE-NEWS] 0 items {cfg['institution']} {cfg['url']} "
                    f"({len(html)} chars fetched, so this is a PARSE result, not a fetch failure)")
    return items


# ---------------------------------------------------------------------------
# EEAS (European External Action Service)
#
# EEAS filter pages are server-rendered "card" aggregators: each result card
# carries the REAL title (h5 card-title) and links to wherever the item lives
# (HQ /eeas/<slug>_en, /delegations/<country>/..., mission pages, or EXTERNAL
# Commission/Council pages). We keep EEAS-internal links only — external ones
# are already covered by the Commission/Council scrapers — and take the title
# from the card so we don't fall back to slugs. One parser, run across every
# EEAS category the user curated (press releases, statements, speeches, op-eds,
# reports, publications, campaigns, stories).
# ---------------------------------------------------------------------------

EEAS_SOURCES: List[Dict] = [
    {"type": "press",       "url": "https://www.eeas.europa.eu/filter-page/press-material_en?f%5B0%5D=pm_category%3APress%20release"},
    {"type": "statement",   "url": "https://www.eeas.europa.eu/filter-page/press-material_en?f%5B0%5D=pm_category%3AStatement/Declaration"},
    {"type": "speech",      "url": "https://www.eeas.europa.eu/filter-page/press-material_en?f%5B0%5D=pm_category%3ASpeech/Remark"},
    {"type": "oped",        "url": "https://www.eeas.europa.eu/filter-page/press-material_en?f%5B0%5D=pm_category%3AOp-ed"},
    {"type": "report",      "url": "https://www.eeas.europa.eu/filter-page/publications_en?f%5B0%5D=publication_type%3AReport"},
    {"type": "publication", "url": "https://www.eeas.europa.eu/filter-page/publications_en?f%5B0%5D=publication_type%3AMiscellaneous"},
    {"type": "publication", "url": "https://www.eeas.europa.eu/filter-page/publications_en"},
    {"type": "campaign",    "url": "https://www.eeas.europa.eu/eeas/campaigns_en"},
    {"type": "news",        "url": "https://www.eeas.europa.eu/search_en?fulltext=&created=&created_1=&f%5B0%5D=ct%3Astory"},
]

# Match a FULL result card. NB: `card\b` is wrong here — `\b` also matches the
# nested card-body / card-footer / card-title divs (hyphen is a word boundary),
# which fragments each card and loses the footer date. Anchor on `card` followed
# by a space or the closing quote so only the top-level card div starts a block.
_EEAS_CARD = re.compile(r'<div class="card[ "].*?(?=<div class="card[ "]|<footer|</main)', re.S)
_EEAS_TITLE = re.compile(r'card-title[^"]*"[^>]*>\s*<a[^>]*href="([^"#?]+)"[^>]*>(.*?)</a>', re.S)
# Each card footer carries the publication date: e.g. node__meta ... 08.06.2026
_EEAS_DATE = re.compile(r'node__meta[^>]*>.*?(\d{1,2}\.\d{2}\.\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4})', re.S)
_EEAS_HOST = "eeas.europa.eu"
_EEAS_LIMIT = 50


def _eeas_date(block: str):
    """Pull the card-footer date ('08.06.2026' or '8 June 2026') -> date, or None."""
    from datetime import datetime as _dt
    m = _EEAS_DATE.search(block or "")
    if not m:
        return None
    s = m.group(1).strip()
    for fmt in ("%d.%m.%Y", "%d %B %Y", "%d %b %Y"):
        try:
            return _dt.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _eeas_internal(href: str) -> bool:
    """Keep EEAS-internal links; drop external Commission/Council mirrors."""
    if href.startswith("http"):
        return _EEAS_HOST in urlparse(href).netloc
    return href.startswith("/") and not href.startswith("//")


def parse_eeas_cards(html: str, src: Dict) -> List[Dict]:
    out: List[Dict] = []
    seen: set = set()
    item_type = src.get("type", "news")
    for block in _EEAS_CARD.finditer(html or ""):
        if len(out) >= _EEAS_LIMIT:
            break
        tm = _EEAS_TITLE.search(block.group(0))
        if not tm:
            continue
        href = tm.group(1)
        if not _eeas_internal(href):
            continue
        title = _clean(_html.unescape(tm.group(2)))
        if not (15 <= len(title) <= 300):
            continue
        url = href if href.startswith("http") else urljoin("https://www.eeas.europa.eu/", href)
        key = _canon_url(url)
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "title": title[:480], "summary": None, "news_date": _eeas_date(block.group(0)),
            "image_url": None,
            "source_url": url, "external_id": _slug_id(url), "item_type": item_type,
            "institution": "EEAS", "commission_dg": None, "source_key": "EEAS",
            "entry_key": key,
        })
    return out


def scrape_eeas(fetcher) -> List[Dict]:
    """Scrape every curated EEAS filter page; dedup across them by canonical URL."""
    items: List[Dict] = []
    seen: set = set()
    for src in EEAS_SOURCES:
        try:
            res = fetcher.fetch(src["url"], expand_accordions=False, strip_chrome=False)
        except Exception as e:
            logger.warning(f"[EEAS-NEWS] fetch failed {src['url']}: {e}")
            continue
        for it in parse_eeas_cards(res.html or "", src):
            if it["entry_key"] in seen:
                continue
            seen.add(it["entry_key"])
            items.append(it)
    if not items:
        logger.info("[EEAS-NEWS] 0 items across all EEAS sources")
    return items
