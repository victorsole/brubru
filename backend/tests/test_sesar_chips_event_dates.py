"""SESAR and Chips JU events carry the date their own page states (27 Dec 2026: 50 stored events
had none). The scraper is run with the site replaced by pages of the shape read that day."""
import datetime as dt
from types import SimpleNamespace

import pytest

from services.scrapers import economy_chips as chips
from services.scrapers import economy_sesar as sesar

UTC = dt.timezone.utc
SESAR_LIST = '<main><a href="/node/5584">DIALOG Final Event: The Future of Teaming</a></main>'
SESAR_PAGE = ('<div class="date-details"><div class="date">2 February 2027<span></span><br>09:00</div></div>'
              '<p>Register by 22 January 2027.</p>')
CHIPS_LIST = '<a href="/EventsDetails?id=01bc">ECS Brokerage 2027 in Brussels</a>'
CHIPS_PAGE = ('<strong>EVENT DURATION:</strong>\n<div>\n  17/02/2027\n -\n 18/02/2027</div>'
              '<!-- Generated at 12/27/2026 -->')


def _site(pages):
    def get(url):
        for key, html in pages.items():
            if url.endswith(key):
                return SimpleNamespace(text=html, content=html.encode(), url=url, headers={})
        return None
    return get


@pytest.mark.parametrize("module,ingest,pages,day", [
    (sesar, "ingest_sesar_events", {"/events": SESAR_LIST, "/node/5584": SESAR_PAGE}, dt.datetime(2027, 2, 2, tzinfo=UTC)),
    (chips, "ingest_chips_events", {"/Events/": CHIPS_LIST, "?id=01bc": CHIPS_PAGE}, dt.datetime(2027, 2, 17, tzinfo=UTC)),
])
def test_an_event_is_dated_by_the_first_day_its_page_states(monkeypatch, module, ingest, pages, day):
    if module is chips:
        pages = {chips.EVENTS_PAGE.rsplit(".eu", 1)[1]: CHIPS_LIST, "?id=01bc": CHIPS_PAGE}
    monkeypatch.setattr(module, "http_get", _site(pages))
    items = getattr(module, ingest)(fetch_bodies=False)
    assert [i.document_date for i in items] == [day]


@pytest.mark.parametrize("module", [sesar, chips])
def test_a_page_without_the_date_block_stays_undated(module):
    assert module.event_day("<p>Published 3 March 2026. Generated at 12/27/2026</p>") is None
