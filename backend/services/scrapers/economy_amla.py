"""
AMLA — Anti-Money Laundering Authority (api_econ.md L673-691).
/api/v2/eu-financial-institutions/amla.

AMLA runs on the EU ECL stack (amla.europa.eu). Source map (verified):
  - news         : /news-media/news-articles_en, the paginated ECL list of every article (the RSS
                   feed used until 28 Dec 2026 holds the newest 30 only) -> detail HTML.
  - publications : /resources/document-library_en — ECL .ecl-file cards
                   (title + date + /document/download/<uuid> PDF), ?page=N paginated.
  - events       : /policy/public-hearings_en — ECL .ecl-content-item cards with
                   an .ecl-date-block; plus speaking engagements where present.

No LLM is used.
"""
from __future__ import annotations

from services.scrapers.economy_common import (
    Item, scrape_ecl_listing, scrape_ecl_file_listing,
)

_BASE = "https://www.amla.europa.eu"

AMLA_NEWS_PAGES = [f"{_BASE}/news-media/news-articles_en"]
_NEWS_PAGES_CEILING = 60        # ten a page; 11 pages on 28 Dec 2026
AMLA_PUB_PAGES = [f"{_BASE}/resources/document-library_en"]
AMLA_EVENT_PAGES = [
    f"{_BASE}/policy/public-hearings_en",
    f"{_BASE}/news-media/speaking-engagements_en",
]


def ingest_amla_news(*, fetch_bodies: bool = True, **_) -> list[Item]:
    items = scrape_ecl_listing("amla", "news", AMLA_NEWS_PAGES, _BASE, fetch_bodies=fetch_bodies,
                               max_pages=_NEWS_PAGES_CEILING)
    if not items:
        raise RuntimeError("amla/news: the news list gave no article")
    return items


def ingest_amla_publications(**kw) -> list[Item]:
    return scrape_ecl_file_listing("amla", "publication", AMLA_PUB_PAGES, _BASE, **kw)


def ingest_amla_events(**kw) -> list[Item]:
    return scrape_ecl_listing("amla", "event", AMLA_EVENT_PAGES, _BASE, **kw)
