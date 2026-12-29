"""
ESM — European Stability Mechanism (api_econ.md L718-779).
/api/v2/esm — ESM is intergovernmental (NOT an EU institution), so it lives in
its own folder rather than eu-financial-institutions.

ESM runs a Drupal site (esm.europa.eu). Source map (verified):
  - news         : /newsroom — .views-row (node--type-news) with a title link and
                   a <time datetime>; ?page=N paginated. Detail = HTML.
  - publications : /publications — .views-row (node--type-publications /
                   annual-report) with a title link and a <time datetime>;
                   ?page=N paginated. Detail = HTML (links to the PDF).
  - events       : /events — .views-row with an .event-title link and an
                   .event-date-wrapper (day + month, NO year). The listing is
                   upcoming events only, so the year is resolved to the next
                   occurrence from today. Detail = HTML.

No LLM is used.
"""
from __future__ import annotations

import logging

from datetime import date, datetime, timezone

import re

from bs4 import BeautifulSoup

from services.scrapers.economy_common import (
    Item, clean, norm_url, http_get, fetch_detail, extract_html,
)

logger = logging.getLogger(__name__)

_BASE = "https://www.esm.europa.eu"
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _iso(dt_attr: str | None) -> datetime | None:
    if not dt_attr:
        return None
    try:
        return datetime.fromisoformat(dt_attr.replace("Z", "+00:00"))
    except ValueError:
        return None


def _title(row) -> str | None:
    """The row's title, preferring a HEADING over a wrapper field.

    Order matters and was wrong (fixed 8 September 2026). `.field--name-title` used
    to be checked before the bare heading, and on ESM's new node cards that field
    wraps the WHOLE card, so every news title came out as
        "25/08/2026 Press releases ESM raises $2 billion with 5-year maturity..."
    with the date and category glued to the front. The card's <h3> carries the clean
    title on its own. A heading IS the title, so it wins; `.field--name-title` stays
    as a fallback for any listing that has no heading.
    """
    el = (row.select_one(".event-title a") or row.select_one("h2 a, h3 a, h4 a")
          or row.select_one("h2, h3, h4")
          or row.select_one(".field--name-title"))
    if el:
        return clean(el.get_text(" ", strip=True))
    a = row.find("a", href=True)
    return clean(a.get_text(" ", strip=True)) if a else None


def _event_date(row) -> datetime | None:
    """ESM event listings give day + month but no year; resolve to the next
    occurrence from today (the listing is upcoming events only)."""
    w = row.select_one(".event-date-wrapper")
    if not w:
        return None
    day_el = w.select_one(".event-date")
    mon_el = w.select_one(".event-month")
    if not (day_el and mon_el):
        return None
    try:
        day = int(day_el.get_text(strip=True))
    except ValueError:
        return None
    month = _MONTHS.get(mon_el.get_text(strip=True).lower()[:3])
    if not month:
        return None
    now = datetime.now(timezone.utc)
    for year in (now.year, now.year + 1):
        try:
            cand = datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            return None
        if cand.date() >= now.date():
            return cand
    return cand


# --- what an ESM page holds that is not the item ---------------------------
# Every page carries a site banner, and most end with a press-contact block (names, titles, telephone
# numbers, e-mail addresses): personal data that says nothing about the item. Only that goes: the
# related content (attachments, slide file names), the authors and the publication disclaimer stay.
_BANNER = ".region-notification-banner, .block-esm-notifications-banner, #contacts"
_CARD_GROUP = ".field--name-field-editor, .card_profile_group--wrapper, .nrautowide"
_CARD = ".card_profile--wrapper, .card_profile, .nrmodule"
_CONTACT_TITLE = re.compile(r"(?:(?:press|media) )?contacts?", re.I)
# Contacts typed into the article itself (joint releases list other institutions' people too): a
# "Contacts" / "please contact" line, or a signature block with no heading, and after it only short
# lines. Whatever address or number is left in the running text is replaced.
_CONTACT_HEAD = re.compile(r"(?:(?:press|media) )?contacts?[ \t]*:?|[^\n]{0,80}please contact[^\n]{0,40}", re.I)
_PERSONAL = re.compile(r"[\w.+-]+@(?:[\w-]+\.)+[A-Za-z]{2,}|\(?\+\d{2,3}\)?[ \d]{6,}\d")
_SENTENCE_END = (".", "?", "!", "\u201d", '"', "*", "-")
_REMOVED = "(contact removed)"
_DISCLAIMER = re.compile(r"INVESTORS DISCLAIMER|\b(?:ESM|EFS[FD])\b[^\n.]{0,60}DISCLAIMER\b|DISCLAIMER\s+Basis of access")


def _cut_typed_contacts(soup) -> None:
    """Remove typed contacts from the HTML: the block at the end, then any address still in the text."""
    for link in soup.select("a[href^='mailto:']"):
        if link.get_text(strip=True):
            link.unwrap()
        else:
            link.decompose()
    nodes = [n for n in soup.find_all(string=True) if n.strip()]
    lines = [n.strip() for n in nodes]
    start = next((i for i, line in enumerate(lines) if _CONTACT_HEAD.fullmatch(line)
                  and _PERSONAL.search("\n".join(lines[i:i + 40]))), None)
    if start is None or any(len(line) > 200 for line in lines[start:]):
        start = next((i for i, line in enumerate(lines) if _PERSONAL.search(line)), None)
        if start is not None and all(len(line) <= 200 for line in lines[start:]):
            while start and len(lines[start - 1]) <= 90 and not lines[start - 1].endswith(_SENTENCE_END):
                start -= 1
        else:
            start = None
    if start is not None:
        for node in nodes[start:]:
            node.extract()
    for node in soup.find_all(string=_PERSONAL):
        node.replace_with(_PERSONAL.sub(_REMOVED, node))


def _cut_contact_cards(soup) -> None:
    """The banner, every card holding a telephone number or address, and every block headed "Contact"."""
    for node in soup.select(_BANNER):
        node.decompose()
    for group in soup.select(_CARD_GROUP):
        if group.decomposed:
            continue
        head = group.find(["h2", "h3", "h4"])
        if head and _CONTACT_TITLE.fullmatch(head.get_text(" ", strip=True)):
            group.decompose()
    for card in soup.select(_CARD):
        if not card.decomposed and _PERSONAL.search(str(card)):
            card.decompose()


def clean_esm(body_txt: str | None, body_html: str | None) -> tuple[str | None, str | None]:
    """(body_txt, body_html) of an ESM page or stored row without banner and contacts.

    The investor disclaimer is not an article: (None, None)."""
    if not body_html or "<main" not in body_html and "<div" not in body_html and "<article" not in body_html:
        return body_txt, body_html
    soup = BeautifulSoup(body_html, "html.parser")
    _cut_contact_cards(soup)
    _cut_typed_contacts(soup)
    txt, html = extract_html(str(soup))
    if not txt:   # too short for the extractor: keep what the page does say
        node = soup.find("main") or soup.find("article") or soup
        txt = clean(node.get_text("\n", strip=True)) or None
        html = str(node) if txt else None
    if txt and _DISCLAIMER.search(txt[:600]):
        return None, None
    return txt, html


# --- what the newsroom lists that is not news -------------------------------
_NOT_NEWS = re.compile(r"\bquiz\b|^test scheduler|^happy new year|^esm timeline$|join the webinar", re.I)
_VERSION = re.compile(r"\s*(?:\(|-\s*)(?:Bulgarian|Greek|French|German|Italian|Spanish|Croatian|Slovenian|"
                      r"Dutch|Portuguese) version\)?\s*$", re.I)


_INTERVIEW = re.compile(r"interview|entrevista|intervista", re.I)
_BEFORE_WITH = re.compile(r"^(.*?)\s+(?:interviewed by|(?:in )?(?:an )?interview with)\b", re.I)
_NOT_AN_OUTLET = {"in", "with", "by", "the", "interview", "interviewed", "excerpts", "from", "version", "an", "a",
                  "and", "of", "on", "for", "mit", "der", "die", "den", "im", "de", "le", "la", "il", "news",
                  "agency", "newspaper", "magazine", "radio", "tv", "daily", "weekly"}


def _words(title: str) -> set[str]:
    return {w for w in re.findall(r"\w+", _VERSION.sub("", title).lower()) if len(w) > 1}


def _day_of(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def news_only(found: dict) -> dict:
    """{url: (title, date, ...)} without the pages that are not news (quiz, test pages, the videos
    and photos section) and without a translated copy of an interview also listed in English: the
    English one is itself an interview, at most a day apart and names the same outlet. A translation
    with no such twin is kept: it is the only copy."""
    english = [(row[0], _day_of(row[1]), _words(row[0])) for url, row in found.items()
               if not _VERSION.search(row[0]) and (_INTERVIEW.search(row[0]) or "/interviews/" in url)]
    # the people interviewed are whoever English titles name before "in interview with": not outlets
    people = {w for row in found.values() if (m := _BEFORE_WITH.search(row[0])) for w in _words(m.group(1))}
    out = {}
    for url, row in found.items():
        title = row[0]
        if _NOT_NEWS.search(title) or "/videos-and-photos/" in url:
            continue
        if _VERSION.search(title):
            mine, when = _words(title), _day_of(row[1])
            if when and any(day and abs((day - when).days) <= 1 and mine & other - people - _NOT_AN_OUTLET
                            and mine & other & people for _, day, other in english):
                continue
        out[url] = row
    return out


def parse_news_cards(html: str) -> list[tuple]:
    """(url, title, date, None) of one newsroom page, for the history walk."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for row in soup.select(".views-row") or soup.select("article.node--type-news"):
        a = row.select_one(".event-title a") or row.select_one("h2 a, h3 a") or row.find("a", href=True)
        title = _title(row)
        if not a or not a.get("href") or not title:
            continue
        href = a["href"]
        stamp = row.select_one("time[datetime]")
        out.append((norm_url(href if href.startswith("http") else _BASE + href), title,
                    _iso(stamp.get("datetime")) if stamp else None, None))
    return out


def _scrape(item_type: str, path: str, *, date_mode: str,
            fetch_bodies: bool, max_pages: int) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for page in range(max_pages):
        url = f"{_BASE}{path}" if page == 0 else f"{_BASE}{path}?page={page}"
        r = http_get(url)
        if r is None:
            break
        soup = BeautifulSoup(r.text, "html.parser")
        # ESM's Drupal markup changed and `.views-row` no longer exists on
        # /newsroom (measured 8 September 2026: the page fetches fine, 200 and
        # ~160KB, but `.views-row` matches ZERO elements). The loop hit
        # `if not rows: break` on page 0 and returned an empty list in under a
        # second, so `esm` looked like a dead fetcher when the fetch was healthy
        # and only the selector had rotted.
        #
        # `.views-row` is tried FIRST so any ESM listing still on the old markup
        # keeps working, then the node-card form. `article.node--type-news` is
        # deliberately narrow: the page also renders one `article.node--type-page`
        # for itself, whose <time> is the PAGE's timestamp, and a bare `article`
        # selector would turn that into a bogus dated item.
        rows = (soup.select(".views-row")
                or soup.select("article.node--type-news")
                or soup.select("article.node--type-publication")
                or soup.select("article.node--type-event"))
        if not rows:
            # Reaching here means the listing rendered but matched no known row
            # shape, i.e. the markup moved again. Say so: a silent empty return is
            # what let this rot for weeks (feedback_silent_failure_reports_success).
            logger.warning(
                "[esm] %s page %s: fetched %s bytes but matched no known row selector "
                "(.views-row / article.node--type-*). Markup has changed again.",
                path, page, len(r.text),
            )
            break
        new = 0
        for row in rows:
            a = row.select_one(".event-title a") or row.select_one("h2 a, h3 a") or row.find("a", href=True)
            if not a or not a.get("href"):
                continue
            href = a["href"]
            link = norm_url(href if href.startswith("http") else _BASE + href)
            if link in seen:
                continue
            title = _title(row)
            if not title:
                continue
            seen.add(link)
            new += 1
            if date_mode == "event":
                doc_dt = _event_date(row)
            else:
                t = row.select_one("time[datetime]")
                doc_dt = _iso(t.get("datetime")) if t else None
            items.append(Item(body_code="esm", item_type=item_type, title=title,
                              public_url=link, document_date=doc_dt, creation_date=now,
                              source_kind="html", guid=link))
        if new == 0:
            break
    if fetch_bodies:
        _read_bodies(items)
    return items


def _read_bodies(items: list[Item]) -> None:
    for it in items:
        body_txt, body_html, kind = fetch_detail(it.public_url)
        it.body_txt, it.body_html = clean_esm(body_txt, body_html)
        if kind == "pdf":
            it.source_kind = "pdf"


def ingest_esm_news(*, fetch_bodies: bool = True, max_pages: int = 8) -> list[Item]:
    items = _scrape("news", "/newsroom", date_mode="time", fetch_bodies=False, max_pages=max_pages)
    kept = news_only({i.public_url: (i.title, i.document_date) for i in items})
    items = [i for i in items if i.public_url in kept]
    if fetch_bodies:
        _read_bodies(items)
    return items


# ESM splits its written output across several Drupal listings, all sharing the
# .views-row + <time datetime> pattern: the main publications list, ESM briefs
# and economics research & analysis.
_PUB_PATHS = ["/publications", "/ESM-briefs", "/our-work/research-and-analysis"]


def ingest_esm_publications(*, fetch_bodies: bool = True, max_pages: int = 8) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    for path in _PUB_PATHS:
        for it in _scrape("publication", path, date_mode="time",
                          fetch_bodies=fetch_bodies, max_pages=max_pages):
            if it.public_url in seen:
                continue
            seen.add(it.public_url)
            items.append(it)
    return items


def ingest_esm_events(*, fetch_bodies: bool = True, max_pages: int = 4) -> list[Item]:
    return _scrape("event", "/events", date_mode="event", fetch_bodies=fetch_bodies, max_pages=max_pages)


# --- ESM/EFSF financial-assistance programmes -------------------------------
# ESM's "programme database" overview/disbursements pages are a Power BI embedded
# report (analysis.windows.net) — its query protocol is disproportionately
# complex to mirror. But the programmes themselves are a small, fixed set with
# server-rendered country pages at /assistance/<country>; we catalogue those.
_ESM_PROGRAMMES = ["greece", "ireland", "portugal", "spain", "cyprus"]


def ingest_esm_programmes(*, fetch_bodies: bool = True, **_) -> list[Item]:
    now = datetime.now(timezone.utc)
    items: list[Item] = []
    for country in _ESM_PROGRAMMES:
        url = f"{_BASE}/assistance/{country}"
        r = http_get(url)
        if r is None:
            continue
        body_txt, body_html = clean_esm(*extract_html(r.text))
        title = f"{country.capitalize()} — ESM/EFSF financial-assistance programme"
        summary = clean((body_txt or "")[:300]) if body_txt else None
        items.append(Item(
            body_code="esm", item_type="programme", title=title, public_url=norm_url(url),
            summary=summary, body_txt=body_txt, body_html=body_html,
            document_date=None, creation_date=now, source_kind="html", guid=country))
    return items
