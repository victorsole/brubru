"""EUISS and EDA events carried no date: the EUISS page and the EDA address name it (28 Dec 2026)."""
from datetime import datetime, timezone

import pytest

from services.scrapers import economy_eda as eda
from services.scrapers import economy_euiss as euiss

UTC = timezone.utc
CARD = ('<div class="eda-card"><h3 class="eda-card-title"><a href="{}">A defence conference</a></h3></div>')


@pytest.mark.parametrize("url, day", [
    ("https://eda.europa.eu/news-and-events/events/2027/04/19/default-calendar/x", datetime(2027, 4, 19, tzinfo=UTC)),
    ("https://eda.europa.eu/news-and-events/events/2027/02/30/default-calendar/x", None),
    ("https://eda.europa.eu/news-and-events/news/2027/04/19/x", None)])
def test_an_eda_event_takes_the_day_in_its_address(url, day):
    assert eda._parse_cards(CARD.format(url))[0][2] == day


@pytest.mark.parametrize("listed, expected", [(None, 26), (datetime(2026, 11, 2, tzinfo=UTC), 2)])
def test_a_euiss_item_takes_its_pages_date_when_the_card_has_none(monkeypatch, listed, expected):
    monkeypatch.setattr(euiss, "http_get", lambda url: type("R", (), {"text": ""})())
    monkeypatch.setattr(euiss, "_parse_teasers", lambda html: [("https://www.iss.europa.eu/e", "A workshop on security", listed)])
    monkeypatch.setattr(euiss, "fetch_detail_dated",
                        lambda url: ("text", "<p>text</p>", "html", datetime(2026, 11, 26, tzinfo=UTC), "time_datetime"))
    item = euiss.ingest_euiss_events()[0]
    assert item.document_date.day == expected and item.body_txt == "text"
