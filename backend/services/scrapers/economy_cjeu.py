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
# The older year of the week is not started past this: the cron slot is 3600 s. Timed 27 Dec 2026
# at about 110 s a month for both passes, so 24 months take about 2700 s.
OLDER_YEAR_BUDGET_SECONDS = 3000

_DMY = re.compile(r"(\d{2})/(\d{2})/(\d{4})")


def _ddmmyyyy(s: str) -> datetime | None:
    m = _DMY.search(s or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=timezone.utc)
    except ValueError:
        return None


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
    for url, title, doc_dt, summary, is_pdf in _parse_itemlist(r.text, "event"):
        if url in seen:
            continue
        seen.add(url)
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


def older_year(today: date) -> tuple[int, list[tuple[date, date]]] | None:
    """The one year from before the recent months that this week's reconcile reads, with its
    months outside them. The years take turns week by week; None while there is none."""
    oldest_recent = _months(today, full_year=True)[0][0]
    years = [y for y in range(RECONCILE_FROM.year, oldest_recent.year + 1) if date(y, 1, 1) < oldest_recent]
    if not years:
        return None
    year = years[(today.toordinal() // 7) % len(years)]
    return year, [_month(date(year, m, 1)) for m in range(1, 13) if date(year, m, 1) < oldest_recent]


def read_case_law(today: date, *, full_year: bool = False, ask=cu.post_query,
                  months: list[tuple[date, date]] | None = None, deadline: float | None = None,
                  unread: list[date] | None = None) -> dict[str, dict]:
    """celex -> {date, ecli, title}, every month the union of repeated runs.

    Cellar answers one query with different row counts (27 Dec 2026), and a title or ECLI can
    be missing from one answer and present in the next, so the fields are merged across runs.
    """
    found: dict[str, dict] = {}
    for first, last in _months(today, full_year) if months is None else months:
        if deadline is not None and time.monotonic() > deadline:
            unread.append(first)
            continue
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


def ingest_cjeu_case_law(*, fetch_bodies: bool = True, today: date | None = None,
                         ask=cu.post_query, full_year: bool = False,
                         coverage: list[str] | None = None, **_) -> list[Item]:
    """Current-year CJEU case-law (sector-6 CELEX) via the Cellar SPARQL endpoint
    that backs InfoCuria/EUR-Lex. Catalogue-style: structured metadata + the
    EUR-Lex link, no per-document text fetch (the full judgments are large and
    EUR-Lex WAFs unauthenticated clients).

    The frequent run reads the previous and current month. `full_year` (weekly) reads the last
    RECENT_MONTHS months twice, then one older year once (the years take turns), and catches what
    Cellar adds late or left out. No ceiling on
    either (until 27 Dec 2026 only the newest 4,000 were read, and 2026 has over 4,500). An empty
    read raises: nothing stored must not look like success.
    """
    now = datetime.now(timezone.utc)
    today = today or now.date()
    months = _months(today, full_year)
    scope = f"{months[0][0]:%Y-%m} to {months[-1][0]:%Y-%m}" if full_year else "the last two months"
    began = time.monotonic()
    found = cu.read_passes(lambda: read_case_law(today, full_year=full_year, ask=ask),
                           2 if full_year else 1)
    older = older_year(today) if full_year else None
    if older:
        year, older_months = older
        unread: list[date] = []
        rows = read_case_law(today, ask=ask, months=older_months, unread=unread,
                             deadline=began + OLDER_YEAR_BUDGET_SECONDS)
        for celex, row in rows.items():
            found.setdefault(celex, row)
        scope += f", plus older year {year}"
        if unread:
            print(f"[SYNC_STATUS] degraded: CJEU case law reconcile ran out of time: {len(unread)} month(s) "
                  f"of {year} from {unread[0]:%Y-%m} were not read", flush=True)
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
