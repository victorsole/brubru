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


from services.scrapers import economy_cjeu as cjeu
from services.scrapers import economy_eca as eca


@pytest.mark.parametrize("sentence, title, day", [
    ("The Final will take place on 7 October at the Court.", "Contest Final 2026", (2026, 10, 7)),
    ("It will take place from 30 November to 3 December at the Court.", "Grand Final 2026", (2026, 11, 30)),
    ("The Kick-Off Event will take place on 25 September 2026 at the Court.", "Kick-off", (2026, 9, 25)),
    ("On Thursday 4 June 2026, the Court of Justice of the European Union hosted its conference.", "Press 2026", (2026, 6, 4)),
    ("On 17 October 2026, the Court of Justice of the European Union will hold its Open Day.", "Open Day", (2026, 10, 17)),
    ("To mark it, a symposium was held on 25 September 2019 at the Court.", "30 years", (2019, 9, 25)),
    ("CJEU Innovation Days Conference 22 - 23 May 2023 hosted by the Court", "Innovation Days", (2023, 5, 22)),
    ("On 1 May 2004, ten new Member States joined the European Union.", "A moment for Europe 2024", None),
    ("The Final will take place on 7 October at the Court.", "Contest Final", None),
    ("On 13 May 2013, at the seat of the Court of Justice in Luxembourg, a day of reflection took place.", "Van Gend", None)])
def test_a_court_event_takes_the_day_its_sentence_says_it_is_held(sentence, title, day):
    got = cjeu._event_day(sentence, title)
    assert got == (datetime(*day, tzinfo=UTC) if day else None)


def test_the_court_list_reader_uses_the_descriptions(monkeypatch):
    html = ('<ul><li class="curia-itemlist-item"><div class="curia-itemlist-item-title"><a href="jcms/p1_1/en/x">'
            '<h3>Contest Final 2026</h3></a></div><div class="curia-itemlist-item-description">The Final will take '
            'place on 7 October at the Court.</div></li></ul>')
    monkeypatch.setattr(cjeu, "http_get", lambda url: type("R", (), {"text": html})())
    assert cjeu.ingest_cjeu_events(fetch_bodies=False)[0].document_date == datetime(2026, 10, 7, tzinfo=UTC)


@pytest.mark.parametrize("body, day", [
    ("A conference 30 juin 2025 , 9 :00 - 16:15 (CET)", (2025, 6, 30)),
    ("A conference Tuesday 15 October 2024, 9:30 - 17:30", (2024, 10, 15)),
    ("A conference Thursday 23 March 2023, 2:30 p.m.", (2023, 3, 23)),
    ("A conference Wednesday 29 June 2022 from 14:00 to 15:30", (2022, 6, 29)),
    ("Jobs. On Thursday 27 October 2022 , the Court hosts it.", (2022, 10, 27)),
    ("The Courts meet in Lisbon on 21 and 22 June 2021 for a joint conference.", (2021, 6, 22 - 1)),
    ("29 September 2021 On the road to cyber-mature organisations", (2021, 9, 29)),
    ("Countdown 17 June 2019 in Luxembourg at the Court", (2019, 6, 17)),
    ("The report of 14 June 2024 and the awards of June 2021 are discussed.", None),
    ("A conference 14 June 2018, 10:00", None), ("A conference 31 June 2024, 10:00", None), (None, None)])
def test_an_auditors_conference_takes_the_day_the_page_says_it_is_held(body, day):
    assert eca._event_day("A conference", None, body) == (datetime(*day, tzinfo=UTC) if day else None)


_PAGE = ('<div id="DeltaPlaceHolderMain"><h1>A conference</h1><p>30 June 2025, 9:00</p>'
         '<div class="ms-rtestate-field"><p>' + "The security situation has changed. " * 8 + '</p></div></div>'
         '<nav>Menu 1 May 2024, 10:00</nav>')
_PAGE = _PAGE.replace("<h1>", "<script>var e='9 May 2024, 10:00';</script><h1>")


def test_a_conference_page_gives_its_own_text_and_the_day_printed_above_it(monkeypatch):
    monkeypatch.setattr(eca, "http_get", lambda url: type("R", (), {"text": _PAGE})())
    txt, html, page = eca.event_page("https://x/y")
    assert txt.startswith("The security situation") and "Menu" not in txt + page
    assert eca._event_day("A conference", page, txt) == datetime(2025, 6, 30, tzinfo=UTC)
    monkeypatch.setattr(eca, "http_get", lambda url: None)
    assert eca.event_page("https://x/y") == (None, None, None)
