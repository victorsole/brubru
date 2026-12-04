"""A listing card that nests one "not the publication date" element inside another must not fail the source.

1 Dec 2026: the EDPS press-release listing changed, a card nested two such elements, and `_card_text_date`
removed the outer one, then read the class of the inner one, which the removal had emptied: AttributeError,
the whole EDPS source failed, and `news_bespoke` exited 1 on every run (four red cron runs a day).
"""
from __future__ import annotations

import pathlib
import sys
from datetime import date

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from bs4 import BeautifulSoup  # noqa: E402

from services.scrapers.economy_common import _NON_PUBLICATION_DATE_CLASSES  # noqa: E402
from services.scrapers.bespoke_news_scraper import _card_text_date, parse_bespoke  # noqa: E402

BAD = sorted(_NON_PUBLICATION_DATE_CLASSES)[0]
CARD = f"""
<div class="views-row">
  <a href="/press-publications/press-news/press-releases/2026/a-new-opinion-on-data_en"><img alt=""></a>
  <span class="plain">12 November 2026</span>
  <div class="{BAD}-outer"><p class="{BAD}-inner"><span class="{BAD}-leaf">apply by 30 December 2026</span></p></div>
</div>"""


def test_the_cards_one_publication_date_is_read_and_the_other_dates_are_left_out():
    card = BeautifulSoup(CARD, "html.parser").div
    assert _card_text_date(card) == date(2026, 11, 12)
    assert f"{BAD}-inner" in str(card)                         # the page's own card is not altered


def test_the_listing_parses_instead_of_failing_the_source():
    cfg = {"institution": "EDPS", "url": "https://www.edps.europa.eu/press-publications/press-news/press-releases_en",
           "link_re": r"^/press-publications/press-news/press-releases/\d{4}/[a-z0-9-]{8,}",
           "date_re": r"/press-releases/(\d{4})/", "type": "press"}
    other = CARD.replace("a-new-opinion-on-data", "another-release-entirely").replace("12 November", "13 November")
    items = parse_bespoke(f"<html><body><main>{CARD}{other}</main></body></html>", cfg)
    assert sorted(str(i["news_date"])[:10] for i in items) == ["2026-11-12", "2026-11-13"]
