"""The ECL event feeds read past and upcoming events, every page, not only the upcoming default (B149).

Runs each body's real event ingester against a fake site that, like the real one, lists only the
upcoming event unless the status filter asks for the past ones."""
import pytest

from services.scrapers import economy_common as ec
from services.scrapers import (economy_cinea, economy_eacea, economy_eismea, economy_hadea, economy_ju,
                               economy_rea)

INGESTERS = {
    "cinea": economy_cinea.ingest_cinea_events, "eacea": economy_eacea.ingest_eacea_events,
    "hadea": economy_hadea.ingest_hadea_events, "eismea": economy_eismea.ingest_eismea_events,
    "rea": economy_rea.ingest_rea_events,
    "hydrogen": lambda **kw: economy_ju.ingest_ecl("hydrogen", "event", **kw),
    "edctp3": lambda **kw: economy_ju.ingest_ecl("edctp3", "event", **kw),
    "eurohpc": lambda **kw: economy_ju.ingest_ecl("eurohpc", "event", **kw),
}


def _card(n, date):
    return (f'<div class="ecl-content-item"><div class="ecl-content-block__title"><a href="/events/e{n}_en">'
            f'Event number {n}</a></div><ul><li class="ecl-content-block__primary-meta-item">{date}</li></ul>'
            f'<time datetime="{date}">{date}</time></div>')


class _Page:
    status_code, headers, content = 200, {}, b""

    def __init__(self, text):
        self.text = text


@pytest.fixture
def site(monkeypatch):
    asked = []

    def get(url, **kw):
        asked.append(url)
        page = int(url.split("page=")[1]) if "page=" in url else 0
        if "oe_event_status%3Apast" not in url:
            return _Page(_card(0, "2027-01-20") if page == 0 else "")
        cards = {0: _card(0, "2027-01-20") + _card(1, "2026-03-10"), 1: _card(2, "2025-02-11")}
        return _Page(cards.get(page, ""))

    ec.reset_refusals()
    monkeypatch.setattr(ec.requests, "get", get)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)
    return asked


@pytest.mark.parametrize("body", sorted(INGESTERS))
def test_past_events_on_later_pages_are_read(site, body):
    items = INGESTERS[body](fetch_bodies=False)
    assert [i.public_url.rsplit("/", 1)[1] for i in items] == ["e0_en", "e1_en", "e2_en"]
    assert {i.item_type for i in items} == {"event"}
