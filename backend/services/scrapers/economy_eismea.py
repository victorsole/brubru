"""
EISMEA — European Innovation Council and SMEs Executive Agency
(api_ec.md L3838-3878). /api/v2/eismea.

EISMEA runs on the EU ECL stack (eismea.ec.europa.eu), server-rendered and
reachable with plain requests. Source map (verified 25 Jun 2026):
  - news         : /news_en                              — ECL .ecl-content-item.
  - events       : /events_en                            — same ECL layout (sparse).
  - publications : /documents_en                         — ECL .ecl-file document
                   library (work programmes, annual reports, accounts); PDFs.
  - call         : /funding-opportunities/calls-proposals_en — open calls for
                   proposals, ECL .ecl-content-item cards.
  - topic        : curated about / programme / funding landing pages.

(The /funding-opportunities/calls-tenders_en page lists no current tenders, so no
tenders resource is exposed.)

EISMEA manages the European Innovation Council, European Innovation Ecosystems, the
Single Market Programme and the Interregional Innovation Investments (I3)
instrument. Reads from economy_items (body row seeded by migration 160); 5
mandatory datapoints. Scope: read:economy. No LLM is used.
"""
from __future__ import annotations

import time
from urllib.parse import urlsplit

from services.scrapers.economy_common import (
    ECL_EVENT_MAX_PAGES, ecl_events_url, fetch_detail, note_partial_read,
    Item, scrape_ecl_listing, scrape_ecl_file_listing, snapshot_topics,
)

_BASE = "https://eismea.ec.europa.eu"

NEWS_PAGES = [f"{_BASE}/news_en"]
EVENT_PAGES = [ecl_events_url(f"{_BASE}/events_en")]
PUB_PAGES = [f"{_BASE}/documents_en"]
CALL_PAGES = [f"{_BASE}/funding-opportunities/calls-proposals_en"]
EIC_EVENT_PAGES = [ecl_events_url(f"{_BASE}/eismea-eic-events_en")]
_EIC_HOST = "eic.ec.europa.eu"

_TOPIC_PATHS = [
    "/about-eismea_en",
    "/programmes_en",
    "/programmes/european-innovation-council_en",
    "/programmes/european-innovation-ecosystems_en",
    "/programmes/single-market-programme_en",
    "/programmes/interregional-innovation-investments-i3-instrument_en",
    "/funding-opportunities_en",
    "/easme-documents_en",
]


def ingest_eismea_news(**kw) -> list[Item]:
    return scrape_ecl_listing("eismea", "news", NEWS_PAGES, _BASE, **kw)


def ingest_eismea_events(**kw) -> list[Item]:
    return scrape_ecl_listing("eismea", "event", EVENT_PAGES, _BASE,
                              max_pages=ECL_EVENT_MAX_PAGES, **kw)


def ingest_eismea_eic_events(*, fetch_bodies: bool = True, **_) -> list[Item]:
    """EIC events hosted on the European Innovation Council's site, as EISMEA's "EIC events" list
    names them. The list also repeats events on EISMEA's own site; those are its events feed."""
    listed = scrape_ecl_listing("eismea", "eic_event", EIC_EVENT_PAGES, _BASE,
                                max_pages=ECL_EVENT_MAX_PAGES, fetch_bodies=False)
    items = [it for it in listed if urlsplit(it.public_url).netloc == _EIC_HOST]
    if not items:
        note_partial_read("the EIC events list gave no event on eic.ec.europa.eu")
    if fetch_bodies:
        for it in items:
            it.body_txt, it.body_html, kind = fetch_detail(it.public_url)
            if kind != "known":
                time.sleep(1.0)
    return items


def ingest_eismea_publications(**kw) -> list[Item]:
    return scrape_ecl_file_listing("eismea", "publication", PUB_PAGES, _BASE, **kw)


def ingest_eismea_calls(**kw) -> list[Item]:
    return scrape_ecl_listing("eismea", "call", CALL_PAGES, _BASE, **kw)


def ingest_eismea_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return snapshot_topics("eismea", _BASE, _TOPIC_PATHS, fetch_bodies=fetch_bodies)
