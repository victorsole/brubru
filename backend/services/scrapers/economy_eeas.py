"""
EEAS — European External Action Service (api_eeas.md). /api/v2/eeas.

The EEAS Drupal site (eeas.europa.eu) sits behind a JS / bot wall: a plain
requests.get returns a 202 challenge page with no content, so EVERY fetch here
goes through Playwright headless Chromium (project rule: use Playwright when
hitting walls). The filter-page listings lazy-load their cards on scroll and
carry the date as DD.MM.YYYY / "DD Month YYYY" text (press, publications,
tenders) or a <time datetime> (events); a content card is an <a> in <main>
pointing at an /eeas/ or /delegations/ slug with a date nearby — requiring a
date cleanly excludes the navigation chrome.

Source map (verified 24 Jun 2026):
  - news        : /filter-page/press-material_en?f[0]=press_site:EEAS
                  (press releases, statements, speeches/remarks, op-eds)
  - publication : /filter-page/publications_en   (documents, research, reports)
  - event       : /filter-page/events_en         (agendas)
  - tender      : /eeas/tenders_en?f[0]=tender_status:ongoing  (calls + grants)
  - topic       : curated thematic / geographic reference pages (snapshots)

People are NOT ingested here: the 352 EEAS officials live in the EU Who-is-Who
(publications.europa.eu SPARQL) and are served by /api/v2/who-is-who/officials.

Resources read from economy_items (body row in migration 144). 5 mandatory
datapoints. Scope: read:economy. Playwright-only, so the refresh runs locally,
not on the Railway cron (Chromium is not installed there) — same constraint as
FRA / EUIPO / EASA. No LLM is used anywhere.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone

from services.scrapers import eeas_ted
from services.scrapers.challenge_guard import goto_or_stop, refuse_challenges
from services.funding.agency_status import _first_date, from_source
from services.scrapers.economy_common import (Item, SourceBlocked, clean, extract_html, is_outage_page,
                                             note_partial_read, note_refused)

_BASE = "https://www.eeas.europa.eu"
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")

# Lazy-loading listings: (path, scroll passes).
_LISTINGS = {
    "news":        "/filter-page/press-material_en?f%5B0%5D=press_site%3AEEAS",
    "publication": "/filter-page/publications_en",
    "event":       "/filter-page/events_en",
    "tender":      "/eeas/tenders_en?f%5B0%5D=tender_status%3Aongoing",
}

# Curated static reference pages from api_eeas.md (the # EEAS section + research).
# These are pages, not feeds, so they are snapshotted as item_type='topic'.
_TOPIC_PATHS = [
    "/eeas/about-european-external-action-service_en",
    "/eeas/creation-european-external-action-service_en",
    "/eeas/structure-and-organisation_en",
    "/eeas/high-representative-vice-president_en",
    "/eeas/eu-special-representatives_en",
    "/eeas/consular-protection-eu-citizens_en",
    "/eeas/missions-and-operations_en",
    "/eeas/africa-and-eu_en",
    "/eeas/central-asia_en",
    "/eeas/eastern-europe_en",
    "/eeas/latin-america-and-caribbean_en",
    "/eeas/middle-east-and-north-africa-mena_en",
    "/eeas/north-america-canada-and-united-states_en",
    "/eeas/western-balkans_en",
    "/eeas/western-europe_en",
    "/eeas/eastern-partnership_en",
    "/eeas/european-neighbourhood-policy_en",
    "/eeas/eu-peace-security-and-defence_en",
    "/eeas/crisis-response_en",
    "/eeas/green-transition-diplomacy_en",
    "/eeas/multilateral-relations_en",
    "/eeas/migration-mobility-forced-displacement_en",
    "/eeas/humanitarian-emergency-response_en",
    "/eeas/international-cooperation-partnerships_en",
    "/eeas/public-diplomacy_en",
    "/eeas/global-gateway_en",
    "/eeas/digital-diplomacy_en",
    "/eeas/economic-relations-trade-and-sustainability_en",
    "/eeas/european-union-sanctions_en",
    "/eeas/annual-reports_en",
]

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}

# JS that pulls every dated content card out of the rendered listing.
_EXTRACT_JS = r"""() => {
  const re = /\/(eeas|delegations)\//i;
  const seen = new Set(); const out = [];
  for (const a of document.querySelectorAll('main a[href]')) {
    const href = a.getAttribute('href') || '';
    if (!re.test(href)) continue;
    const title = a.textContent.trim();
    if (title.length < 12) continue;
    let card = a, ds = null;
    for (let i = 0; i < 5 && card; i++) {
      card = card.parentElement; if (!card) break;
      const tm = card.querySelector('time[datetime]');
      if (tm) { ds = tm.getAttribute('datetime'); break; }
      const m = card.textContent.match(/\d{1,2}\.\d{1,2}\.\d{4}|\d{1,2}\s+[A-Z][a-z]+\s+\d{4}/);
      if (m) { ds = m[0]; break; }
    }
    if (!ds) continue;
    if (seen.has(href)) continue; seen.add(href);
    out.push({href, title, date: ds});
  }
  return out;
}"""


def _abs(href: str) -> str:
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return _BASE + href
    return href


def _parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    # ISO with optional time/zone
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        y, mo, d = map(int, m.groups())
        try:
            return datetime(y, mo, d, tzinfo=timezone.utc)
        except ValueError:
            return None
    # DD.MM.YYYY
    m = re.match(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s)
    if m:
        d, mo, y = map(int, m.groups())
        try:
            return datetime(y, mo, d, tzinfo=timezone.utc)
        except ValueError:
            return None
    # DD Month YYYY
    m = re.match(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", s)
    if m:
        d = int(m.group(1)); mo = _MONTHS.get(m.group(2).lower()); y = int(m.group(3))
        if mo:
            try:
                return datetime(y, mo, d, tzinfo=timezone.utc)
            except ValueError:
                return None
    return None


# The date line under a tender's title ("20.10.2026") is the EEAS's own. The rest of the text holds later
# dates, an estimated launch or a deadline, and the general date reader took those: all 26 tenders holding
# both disagreed on 2 Nov 2026, always later (8870225, dated by its "estimated launch" a day ahead, headed
# /funding/opportunities). A delegation sometimes prints the deadline on that line (9077975), so a date
# ahead, or the deadline itself, is no date.
_DATE_LINE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$", re.M)


def tender_page_date(body_txt: str | None, deadline, today) -> datetime | None:
    m = _DATE_LINE.search((body_txt or "")[:800])
    day = _parse_date(m.group(0)) if m else None
    if day is None or day.date() > today:
        return None
    if deadline is not None and day.date() == deadline.date():
        return None
    return day


# A delegation words its deadline its own way, in its own language: "Date limite pour la manifestation
# d'interet : 15/10/2026", "express their interest no later than 27 November 2026", "by 7 August 2026". Only a date
# after words that ask to send something counts: a page also prints launch, award and building-delivery dates.
_LABEL = re.compile(r"\b(?:deadline|closing date|time[- ]limit|date limite|d[ée]lai d.envoi|fecha l[ií]mite|data limite|"
                    r"plazo de presentaci[oó]n|plazo para presentar)\b", re.I)
_BY = re.compile(r"\b(?:no later than|not later than|on or before|before|by)\b", re.I)
_ASKS = re.compile(r"\b(?:interest|submi\w+|send|sent|receiv\w+|applications?|e-?mail)\b", re.I)
_OTHER_DATE = re.compile(r"\b(?:occupation|available for|completion|completed|launch|indicative|indicativa|lancement)\b", re.I)
_CONDITION = re.compile(r"\b(?:once|after|when|if)\s+(?:the\s+)?$", re.I)
_CLOSED_WORDS = re.compile(r"\b(?:is|are|has been|now)\s+closed\b|\bhas (?:passed|expired)\b", re.I)
_ARCHIVED = "THIS CONTENT HAS BEEN ARCHIVED"
_FOREIGN_MONTHS = {
    name: english for english, names in zip(_MONTHS, zip(
        "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split(),
        "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()))
    for name in names}


def _plain_dates(s: str) -> str:
    """French and Spanish months and two-digit years, rewritten as the date reader knows them."""
    s = re.sub(r"\b(\d{1,2})(?:er)?(?:\s+de)?\s+(" + "|".join(_FOREIGN_MONTHS) + r")(?:\s+de)?\s+(\d{4})\b",
               lambda m: f"{m.group(1)} {_FOREIGN_MONTHS[m.group(2).lower()]} {m.group(3)}", s, flags=re.I)
    return re.sub(r"\b(\d{1,2}/\d{1,2}/)(\d{2})\b", r"\g<1>20\2", s)
# The page's own date for launching the procedure.
_LAUNCH = re.compile(r"(?:date (?:indicative|pr[ée]vue) de lancement|fecha (?:indicativa|prevista) de lanzamiento|"
                     r"(?:indicative|estimated|expected|envisaged|planned) (?:date (?:of|for) (?:the )?launch|"
                     r"launch(?:ing)? date))", re.I)
_REFERENCE = re.compile(r"\bEEAS-PN-\d{4}-\d{6}\b")


def _reference(title: str | None, body_txt: str | None) -> str | None:
    """The notice's own reference: the first one in its title, else in its text."""
    m = _REFERENCE.search(title or "") or _REFERENCE.search(body_txt or "")
    return m.group(0) if m else None


def _delegation(url: str | None) -> str | None:
    m = re.search(r"/delegations/([^/]+)/", url or "")
    return m.group(1) if m else None


def closed_notices(pages) -> set:
    """(delegation, reference) of the archived pages, from (title, body, url). The EEAS publishes one notice
    on more than one page of a delegation, and only one may carry the banner."""
    return {(place, ref) for title, body, url in pages
            if (body or "")[:200].upper().find(_ARCHIVED) >= 0
            and (place := _delegation(url)) and (ref := _reference(title, body))}


def closed_by_twin(title, body_txt, url, closed: set, deadline: datetime | None, today) -> bool:
    """An archived page closes another of the same delegation and reference, unless that page states a
    deadline still to come. Another delegation's page never does: a reference has been used by two
    (EEAS-PN-2026-000566, archived by the WTO mission and live at the UN mission, Geneva)."""
    if deadline is not None and deadline.date() >= today:
        return False
    return (_delegation(url), _reference(title, body_txt)) in closed


def eeas_deadline(body_txt: str | None, published: datetime | None = None) -> tuple[datetime | None, bool]:
    """(the deadline a tender page states, whether it says it is closed). None when it states none; a date
    before the page's own publication, or more than 400 days after it, is a slip on the page, not a deadline."""
    s = _plain_dates(re.sub(r"\s+", " ", body_txt or ""))
    closed = s[:200].upper().find(_ARCHIVED) >= 0
    found = []      # (where, deadline)
    for m in _LABEL.finditer(s):
        if _CONDITION.search(s[max(0, m.start() - 30):m.start()]):
            continue
        window = s[m.end():m.end() + 150]
        if _CLOSED_WORDS.search(window[:80]):
            closed = True
            continue
        hit = _first_date(window)
        if hit and not _OTHER_DATE.search(window[:hit[0]]):
            found.append((m.start(), hit[1]))
    for m in _BY.finditer(s):
        if not _ASKS.search(s[max(0, m.start() - 200):m.start()]) or \
                _OTHER_DATE.search(s[max(0, m.start() - 100):m.start()]):
            continue
        hit = _first_date(s[m.end():m.end() + 60])
        if hit and hit[0] < 45:
            found.append((m.start(), hit[1]))
    launch = None
    for m in _LAUNCH.finditer(s):
        hit = _first_date(s[m.end():m.end() + 80])
        if hit:
            launch = hit[1].date()
            break
    # Interest cannot be asked for after the launch: such a date gives way to an earlier one. Alone, it stands
    # (it is the date the EEAS shows on the page as the notice's deadline).
    if launch and any(day.date() <= launch for _, day in found):
        found = [(at, day) for at, day in found if day.date() <= launch]
    for _, day in sorted(found):
        if published is None or 0 <= (day.date() - published.date()).days <= 400:
            return day, closed
    return None, closed


async def _render(page, url: str, *, scrolls: int = 0, settle_ms: int = 2500) -> str | None:
    try:
        await goto_or_stop(page, url, wait_until="networkidle", timeout=55000)
        await page.wait_for_timeout(settle_ms)
        for _ in range(scrolls):
            await page.mouse.wheel(0, 5000)
            await page.wait_for_timeout(1100)
        return await page.content()
    except Exception:
        return None


async def _scrape_listing(item_type: str, path: str, *, fetch_bodies: bool,
                          scrolls: int, body_cap: int) -> list[Item]:
    from playwright.async_api import async_playwright
    now = datetime.now(timezone.utc)
    items: list[Item] = []
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        ctx = await b.new_context(user_agent=_UA)
        await refuse_challenges(ctx)
        page = await ctx.new_page()
        if await _render(page, _BASE + path, scrolls=scrolls) is None:
            await b.close()
            return []
        rows = await page.evaluate(_EXTRACT_JS)
        seen: set[str] = set()
        for r in rows:
            url = _abs(r["href"])
            if url in seen:
                continue
            seen.add(url)
            # A tender card's date is its deadline ("Deadline to express your interest:
            # 28th October 2026"): 35 of 165 tenders were dated in the future on 20 Oct
            # 2026. A tender is dated from its own page, or not at all.
            card_date = None if item_type == "tender" else _parse_date(r.get("date"))
            items.append(Item(
                body_code="eeas", item_type=item_type, title=clean(r["title"])[:300],
                public_url=url, document_date=card_date,
                creation_date=now, source_kind="html", guid=url))
        if fetch_bodies:
            for it in items[:body_cap]:
                html = await _render(page, it.public_url, settle_ms=800)
                if html:
                    it.body_txt, it.body_html = extract_html(html)
                    if is_outage_page(it.body_txt):     # nothing on this page is the item's (O72)
                        it.body_txt = it.body_html = None
                        continue
                    if item_type == "tender":
                        # The page's own labelled deadline ("Deadline for submission of tenders:
                        # 27/11/2026"); until 26 Oct 2026 no EEAS tender had a deadline or status.
                        published = tender_page_date(it.body_txt, None, now.date())
                        deadline, says_closed = eeas_deadline(it.body_txt, published)
                        it.document_date = tender_page_date(it.body_txt, deadline, now.date())
                        it.extras = {"tender_reference": None, "deadline": deadline,
                                     "status": from_source("closed" if says_closed else None,
                                                           deadline, now.date())}
        await b.close()
    closed = closed_notices((it.title, it.body_txt, it.public_url) for it in items)
    for it in items:
        if it.item_type == "tender" and it.extras and closed_by_twin(
                it.title, it.body_txt, it.public_url, closed, it.extras["deadline"], now.date()):
            it.extras["status"] = "closed"
    return items


async def _scrape_topics(*, fetch_bodies: bool) -> list[Item]:
    from playwright.async_api import async_playwright
    now = datetime.now(timezone.utc)
    items: list[Item] = []
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        ctx = await b.new_context(user_agent=_UA)
        await refuse_challenges(ctx)
        page = await ctx.new_page()
        for path in _TOPIC_PATHS:
            url = _BASE + path
            html = await _render(page, url, settle_ms=1500)
            if not html:
                continue
            meta = await page.evaluate(r"""() => {
              const h1 = document.querySelector('main h1, h1');
              const m = (document.querySelector('main')||document.body).textContent
                          .match(/\d{1,2}\.\d{1,2}\.\d{4}/);
              return {title: h1 ? h1.textContent.trim() : document.title, date: m ? m[0] : null};
            }""")
            body_txt, body_html = (extract_html(html) if fetch_bodies else (None, None))
            # The outage page's heading was stored as two topics' title (O72).
            if is_outage_page(html):
                continue
            title = clean(meta.get("title") or path.rsplit("/", 1)[-1])[:300]
            items.append(Item(
                body_code="eeas", item_type="topic", title=title, public_url=url,
                document_date=_parse_date(meta.get("date")), creation_date=now,
                source_kind="html", guid=url, body_txt=body_txt, body_html=body_html))
        await b.close()
    return items


def _run(coro):
    return asyncio.run(coro)


def ingest_eeas_news(*, fetch_bodies: bool = True) -> list[Item]:
    return _run(_scrape_listing("news", _LISTINGS["news"],
                                fetch_bodies=fetch_bodies, scrolls=10, body_cap=80))


def ingest_eeas_publications(*, fetch_bodies: bool = True) -> list[Item]:
    return _run(_scrape_listing("publication", _LISTINGS["publication"],
                                fetch_bodies=fetch_bodies, scrolls=10, body_cap=80))


def ingest_eeas_events(*, fetch_bodies: bool = True) -> list[Item]:
    return _run(_scrape_listing("event", _LISTINGS["event"],
                                fetch_bodies=fetch_bodies, scrolls=8, body_cap=80))


def ingest_eeas_tenders(*, fetch_bodies: bool = True) -> list[Item]:
    from services.scrapers.agency_procurement import with_portal_notices
    items = with_portal_notices("eeas", lambda: _run(_scrape_listing(
        "tender", _LISTINGS["tender"], fetch_bodies=fetch_bodies, scrolls=8, body_cap=60)))
    try:
        eeas_ted.label_open_notices(items)
    except SourceBlocked as exc:
        note_refused(f"EEAS: TED refused, open notices listed without their joint buyers; no portal history "
                              f"and no TED notices this run ({exc})")
        return items
    except Exception as exc:  # noqa: BLE001 -- the notices are still listed
        note_partial_read(f"EEAS: open notices listed without their joint buyers ({type(exc).__name__}: {exc})"[:300])
    try:
        items = items + eeas_ted.portal_history(items)
    except SourceBlocked as exc:      # TED refused: nothing more is asked of it in this run
        note_refused(f"EEAS: TED refused, no portal history and no TED notices this run ({exc})")
        return items
    except Exception as exc:  # noqa: BLE001 -- the EEAS's own rows are still written
        note_partial_read(f"EEAS: its closed portal procedures could not be read ({type(exc).__name__}: {exc})"[:300])
    try:
        return items + eeas_ted.ted_tenders(items)[0]
    except SourceBlocked as exc:
        note_refused(f"EEAS: TED refused, no TED notices this run ({exc})")
        return items
    except Exception as exc:  # noqa: BLE001 -- the EEAS's own rows are still written
        note_partial_read(f"EEAS: its TED notices could not be read ({type(exc).__name__}: {exc})"[:300])
        return items


def ingest_eeas_topics(*, fetch_bodies: bool = True) -> list[Item]:
    return _run(_scrape_topics(fetch_bodies=fetch_bodies))
