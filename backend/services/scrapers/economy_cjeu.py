"""
CJEU — Court of Justice of the European Union (api_ecj.md). /api/v2/cjeu.

The CJEU's public site is curia.europa.eu, a Jalios JCMS, plus InfoCuria for the
case-law. Source map (verified 25 Jun 2026):
  - press_release : /site/jcms/d2_5158/en/press-releases — li.curia-itemlist-item
                    rows (PR number, a <time datetime="DD/MM/YYYY"> and a title link
                    to the cp...en.pdf). Relative PDF links resolve against the page
                    <base href="https://curia.europa.eu/site/">. Current year (~92).
                    Bodies extracted from the PDFs.
  - case_law      : InfoCuria's case-law is the EU case-law corpus (sector-6 CELEX).
                    InfoCuria itself is a stateful JSF search that cannot be scraped
                    by GET, so the same corpus is read machine-readably from the
                    Publications Office Cellar SPARQL endpoint (which backs InfoCuria
                    and EUR-Lex): every judgment, Advocate General opinion and order
                    of the current year, with its CELEX, ECLI, date and title. The
                    public link is the EUR-Lex CELEX page.
  - event         : /site/jcms/d2_5160/en/events — li.curia-itemlist-item rows.
  - topic         : about + documents-and-research JCMS landing pages.

Reads from economy_items (body row seeded by migration 167); 5 mandatory
datapoints. Scope: read:economy. No LLM is used.
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta, timezone

from bs4 import BeautifulSoup

from services.scrapers.economy_common import (
    Item, clean, norm_url, http_get, fetch_detail, snapshot_topics,
)
from services.retention import FLOOR
from services.sync import cellar_union as cu

_BASE = "https://curia.europa.eu"
_SITE = "https://curia.europa.eu/site/"  # the page <base href> for relative links
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")

PRESS_PAGE = f"{_BASE}/site/jcms/d2_5158/en/press-releases"
EVENTS_PAGE = f"{_BASE}/site/jcms/d2_5160/en/events"

_EURLEX_CELEX = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{celex}"

_TOPIC_PATHS = [
    "/site/jcms/d2_5088/en/about-the-cjeu",
    "/site/jcms/d2_5100/en/history",
    "/site/jcms/d2_5093/en/the-court-of-justice",
    "/site/jcms/d2_5094/en/the-general-court",
    "/site/jcms/d2_5101/en/court-departments",
    "/site/jcms/d2_5103/en/the-court-in-numbers",
    "/site/jcms/d2_5099/en/impact-of-the-court-s-work-case-law-explained",
    "/site/jcms/d2_5105/en/can-i-bring-my-case-to-the-court",
    "/site/jcms/d2_5108/en/how-the-procedure-works",
    "/site/jcms/d2_5110/en/procedural-texts",
    "/site/jcms/d2_5115/en/e-curia",
    "/site/jcms/d2_5119/en/case-law-database",
    "/site/jcms/d2_5129/en/yearly-selection-of-leading-judgments",
    "/site/jcms/d2_5120/en/european-court-reports",
    "/site/jcms/d2_5126/en/case-law-digest",
    "/site/jcms/d2_5127/en/fact-sheets",
    "/site/jcms/d2_5128/en/monthly-case-law-digest",
    "/site/jcms/d2_5134/en/library",
    "/site/jcms/d2_5135/en/judicial-network-of-the-eu",
    "/site/jcms/d2_5136/en/national-case-law",
    "/site/jcms/d2_5137/en/research-notes",
    "/site/jcms/d2_5138/en/legal-monitoring",
    "/site/jcms/d2_5140/en/annual-report",
    "/site/jcms/d2_5141/en/other-publications-and-reports",
]

RECONCILE_FROM = date(2026, 1, 1)    # the first year held
RECENT_MONTHS = 24                   # read in full, twice, by every weekly reconcile
# With one older quarter that is 27 months. Timed 27 Dec 2026 at about 111 s a month for both
# passes, so about 3000 s of the 3600 s cron slot; a year's 36 months (about 4000 s) do not fit.
# A killed run writes nothing, so no month is started after this; the rest are named in the run row
# and read first next time.
RECONCILE_DEADLINE_SECONDS = 3000
UNREAD_MARK = "CJEU case law reconcile unread months: "

_DMY = re.compile(r"(\d{2})/(\d{2})/(\d{4})")


def _ddmmyyyy(s: str) -> datetime | None:
    m = _DMY.search(s or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=timezone.utc)
    except ValueError:
        return None


_MONTHS = {m: i for i, m in enumerate(("January", "February", "March", "April", "May", "June", "July",
                                      "August", "September", "October", "November", "December"), 1)}
_DAY = r"(\d{1,2}) (" + "|".join(_MONTHS) + r")(?: (20\d\d))?"
# The events list has no date field. Only a sentence that says when the event is held is read:
# these pages also open with dates of history ("On 1 May 2004, ten new Member States joined").
_HELD = (
    re.compile(r"will take place (?:on|from) " + _DAY + r"(?: to \d{1,2} \w+)?"),
    re.compile(r"^On (?:\w+day )?" + _DAY + r", (?:the Court of Justice of the European Union (?:will hold|hosted)"
               r"|at the seat of the Court[^,]*, a day of reflection took place)"),
    re.compile(r"was held on " + _DAY),
    re.compile(r"Conference (\d{1,2}) ?- ?\d{1,2} (" + "|".join(_MONTHS) + r") (20\d\d) hosted"),
)


def _event_day(description: str, title: str) -> datetime | None:
    """The first day of the event, from the sentence that says so. A sentence without a year takes
    the one the title ends with ("... Final 2026"). Before retention's floor: not given."""
    text = " ".join((description or "").split())
    for pattern in _HELD:
        m = pattern.search(text)
        if not m:
            continue
        year = m[3] or next(iter(re.findall(r"(20\d\d)$", title.strip())), None)
        if not year:
            return None
        try:
            day = datetime(int(year), _MONTHS[m[2]], int(m[1]), tzinfo=timezone.utc)
        except ValueError:
            return None
        return day if day.date().isoformat() >= FLOOR else None
    return None


def _event_days(html: str) -> dict:
    """{title: day} from the descriptions on the events list."""
    out = {}
    for li in BeautifulSoup(html, "html.parser").select("li.curia-itemlist-item"):
        title, text = li.select_one("h3"), li.select_one(".curia-itemlist-item-description")
        if title and text:
            name = clean(title.get_text(" ", strip=True))
            out[name] = _event_day(text.get_text(" ", strip=True), name)
    return out


def _parse_itemlist(html: str, item_type: str):
    """li.curia-itemlist-item rows -> (url, title, doc_dt, summary, is_pdf)."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for li in soup.select("li.curia-itemlist-item"):
        a = li.select_one(".curia-itemlist-item-title a[href], a[href]")
        if not a or not a.get("href"):
            continue
        href = a["href"]
        if href.startswith("http"):
            url = href
        elif href.startswith("/"):
            url = _BASE + href
        else:
            url = _SITE + href  # relative -> resolve against the page <base href>
        title = clean(a.get_text(" ", strip=True))
        if not title or len(title) < 6:
            continue
        nd = li.select_one(".curia-itemlist-item-numdate")
        t = li.select_one("time[datetime]")
        doc_dt = _ddmmyyyy(t["datetime"]) if t and t.get("datetime") else None
        summary = clean(nd.get_text(" ", strip=True)[:200]) if nd else None
        out.append((norm_url(url), title, doc_dt, summary, ".pdf" in url.lower()))
    return out


def ingest_cjeu_press_releases(*, fetch_bodies: bool = True, **_) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    r = http_get(PRESS_PAGE)
    if r is None:
        return items
    for url, title, doc_dt, summary, is_pdf in _parse_itemlist(r.text, "press_release"):
        if url in seen:
            continue
        seen.add(url)
        items.append(Item(body_code="cjeu", item_type="press_release", title=title[:300],
                          public_url=url, summary=summary, document_date=doc_dt,
                          creation_date=now, source_kind="pdf" if is_pdf else "html", guid=url))
    if fetch_bodies:
        for it in items:
            body_txt, body_html, kind = fetch_detail(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind in ("pdf", "html"):
                it.source_kind = kind
    return items


def ingest_cjeu_events(*, fetch_bodies: bool = True, **_) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    r = http_get(EVENTS_PAGE)
    if r is None:
        return items
    days = _event_days(r.text)
    for url, title, doc_dt, summary, is_pdf in _parse_itemlist(r.text, "event"):
        if url in seen:
            continue
        seen.add(url)
        doc_dt = doc_dt or days.get(title)
        items.append(Item(body_code="cjeu", item_type="event", title=title[:300],
                          public_url=url, summary=summary, document_date=doc_dt,
                          creation_date=now, source_kind="html", guid=url))
    if fetch_bodies:
        for it in items:
            if it.public_url.lower().endswith(".pdf") or "/jcms/" in it.public_url:
                body_txt, body_html, kind = fetch_detail(it.public_url)
                it.body_txt, it.body_html = body_txt, body_html
    return items


_CASE_LAW_QUERY = """SELECT DISTINCT ?celex ?date ?ecli ?title WHERE {{
  ?work cdm:resource_legal_id_celex ?celex .
  ?work cdm:work_date_document ?date .
  OPTIONAL {{ ?work cdm:case-law_ecli ?ecli . }}
  OPTIONAL {{
    ?expr cdm:expression_belongs_to_work ?work ;
          cdm:expression_uses_language <http://publications.europa.eu/resource/authority/language/ENG> ;
          cdm:expression_title ?title .
  }}
  FILTER(STRSTARTS(STR(?celex), "6"))
  FILTER(?date >= "{first}"^^xsd:date && ?date <= "{last}"^^xsd:date)
}}"""


def _month(first: date) -> tuple[date, date]:
    return first, date(first.year + (first.month == 12), first.month % 12 + 1, 1) - timedelta(days=1)


def _months(today: date, full_year: bool = False) -> list[tuple[date, date]]:
    """The previous and current month; with `full_year`, the last RECENT_MONTHS months held."""
    count = RECENT_MONTHS if full_year else 2
    last = today.year * 12 + today.month - 1
    firsts = [date(n // 12, n % 12 + 1, 1) for n in range(last - count + 1, last + 1)]
    return [_month(f) for f in firsts if not full_year or f >= RECONCILE_FROM]


def older_quarter(today: date) -> tuple[str, list[tuple[date, date]]] | None:
    """The one quarter from before the recent months that this week's reconcile also reads, with
    its months outside them. The quarters take turns week by week; None while there is none."""
    oldest_recent = _months(today, full_year=True)[0][0]
    starts = [date(y, m, 1) for y in range(RECONCILE_FROM.year, oldest_recent.year + 1) for m in (1, 4, 7, 10)]
    starts = [f for f in starts if RECONCILE_FROM <= f < oldest_recent]
    if not starts:
        return None
    first = starts[(today.toordinal() // 7) % len(starts)]
    months = [date(first.year, first.month + i, 1) for i in range(3)]
    return (f"{first.year} Q{(first.month + 2) // 3}",
            [_month(m) for m in months if m < oldest_recent])


def read_case_law(today: date, *, full_year: bool = False, ask=cu.post_query,
                  months: list[tuple[date, date]] | None = None) -> dict[str, dict]:
    """celex -> {date, ecli, title}, every month the union of repeated runs.

    Cellar answers one query with different row counts (27 Dec 2026), and a title or ECLI can
    be missing from one answer and present in the next, so the fields are merged across runs.
    """
    found: dict[str, dict] = {}
    for first, last in _months(today, full_year) if months is None else months:
        query = cu.PREFIXES + _CASE_LAW_QUERY.format(first=first.isoformat(), last=last.isoformat())
        try:
            rows = cu.union_select(query, ("celex", "date", "ecli", "title"), ask=ask)
        except cu.UnstableAnswer as exc:
            print(f"[WARN] cjeu case law {first:%Y-%m}: {exc}; using the rows seen", flush=True)
            rows = exc.rows
        for r in rows:
            entry = found.setdefault(r["celex"], {"date": "", "ecli": "", "title": ""})
            for key in ("date", "ecli", "title"):
                value = r.get(key, "")
                # the smallest non-empty value: the same answer whichever run came first
                if value and (not entry[key] or value < entry[key]):
                    entry[key] = value
    return found


def read_reconcile(today: date, months: list[tuple[date, date]], *, ask=cu.post_query,
                   deadline: float | None = None) -> tuple[dict[str, dict], list[date]]:
    """(celex -> row, the months not started). Each month is read twice before the next, so a run
    out of time still has whole months, not one pass over all of them."""
    found: dict[str, dict] = {}
    unread: list[date] = []
    for month in months:
        if deadline is not None and time.monotonic() > deadline:
            unread.append(month[0])
            continue
        rows = cu.read_passes(lambda: read_case_law(today, ask=ask, months=[month]), 2)
        for celex, row in rows.items():
            found.setdefault(celex, row)
    return found, unread


def ingest_cjeu_case_law(*, fetch_bodies: bool = True, today: date | None = None,
                         ask=cu.post_query, full_year: bool = False,
                         coverage: list[str] | None = None, first_months: list[str] | None = None,
                         **_) -> list[Item]:
    """Current-year CJEU case-law (sector-6 CELEX) via the Cellar SPARQL endpoint
    that backs InfoCuria/EUR-Lex. Catalogue-style: structured metadata + the
    EUR-Lex link, no per-document text fetch (the full judgments are large and
    EUR-Lex WAFs unauthenticated clients).

    The frequent run reads the previous and current month. `full_year` (weekly) reads the last
    RECENT_MONTHS months and one older quarter (the quarters take turns), all twice, and catches
    what Cellar adds late or left out. No ceiling on
    either (until 27 Dec 2026 only the newest 4,000 were read, and 2026 has over 4,500). An empty
    read raises: nothing stored must not look like success.
    """
    now = datetime.now(timezone.utc)
    today = today or now.date()
    months = _months(today, full_year)
    scope = f"{months[0][0]:%Y-%m} to {months[-1][0]:%Y-%m}" if full_year else "the last two months"
    older = older_quarter(today) if full_year else None
    if older:
        label, older_months = older
        months = older_months + months
        scope += f", plus older quarter {label} ({older_months[0][0]:%Y-%m} to {older_months[-1][0]:%Y-%m})"
    unread: list[date] = []
    if full_year:
        # what last week's run did not reach comes first, also when this week's span has moved on
        carried = [_month(date(int(m[:4]), int(m[5:7]), 1)) for m in first_months or []]
        months = carried + [m for m in months if m not in carried]
        found, unread = read_reconcile(today, months, ask=ask,
                                       deadline=time.monotonic() + RECONCILE_DEADLINE_SECONDS)
    else:
        found = read_case_law(today, ask=ask, months=months)
    if unread:
        print(f"[SYNC_STATUS] degraded: {UNREAD_MARK}{', '.join(f'{m:%Y-%m}' for m in unread)}", flush=True)
        scope += f", {len(unread)} month(s) not reached"
    if not found:
        raise RuntimeError(f"Cellar returned no case-law at all for {scope}")
    print(f"[INFO] cjeu case law: {len(found)} documents read for {scope}", flush=True)
    if coverage is not None:
        coverage.append(scope)
    items: list[Item] = []
    for celex, row in sorted(found.items()):
        title = clean(row["title"]) or f"Case-law document {celex}"
        doc_dt = None
        try:
            # a date with no time is that day at 00:00 UTC, never shifted by a time zone
            doc_dt = datetime.strptime(row["date"][:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
        url = _EURLEX_CELEX.format(celex=celex)
        body = (f"{title}\nECLI: {row['ecli']}\nCELEX: {celex}\nDate: {row['date'][:10]}\n"
                f"EUR-Lex: {url}")
        items.append(Item(body_code="cjeu", item_type="case_law", title=title[:300],
                          public_url=url, summary=(row["ecli"] or celex)[:200], document_date=doc_dt,
                          creation_date=now, source_kind="cellar_sparql", guid=celex,
                          body_txt=body, body_html=f"<pre>{body}</pre>"))
    return items


def ingest_cjeu_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return snapshot_topics("cjeu", _BASE, _TOPIC_PATHS, fetch_bodies=fetch_bodies)
