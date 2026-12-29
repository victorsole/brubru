"""EISMEA's "EIC events" list: only the events on eic.ec.europa.eu, past ones too, dated from the date
block (ranges included), a refused or empty list never a quiet success."""
from services.scrapers import economy_common as ec
from services.scrapers import economy_eismea as eismea
from services.retention import expired_item


def _card(href, day, month_title, year="2026"):
    return (f'<article class="ecl-content-item"><time class="ecl-date-block">'
            f'<span class="ecl-date-block__day">{day}</span><abbr class="ecl-date-block__month" title="{month_title}">x</abbr>'
            f'<span class="ecl-date-block__year">{year}</span></time>'
            f'<div class="ecl-content-block__title"><a href="{href}">Event {href[-6:]}</a></div></article>')


PAGE = (_card("https://eic.ec.europa.eu/events/range_en", "06-09", "January", "2027")
        + _card("https://eic.ec.europa.eu/events/cross_en", "30-02", "November-December")
        + _card("https://eic.ec.europa.eu/events/newyear_en", "28-03", "December-January", "2027")
        + _card("https://eismea.ec.europa.eu/events/own_en", "05", "May"))


class _R:
    status_code, headers, content = 200, {}, b""

    def __init__(self, text):
        self.text = text


def _site(monkeypatch, first_page):
    asked = []

    def get(url, **kw):
        asked.append(url)
        return _R("" if "page=" in url else first_page)

    monkeypatch.setattr(ec.requests, "get", get)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)
    monkeypatch.setattr(eismea.time, "sleep", lambda s: None)
    return asked


def test_the_events_on_the_eic_site_with_their_first_day(monkeypatch):
    asked = _site(monkeypatch, PAGE)
    items = eismea.ingest_eismea_eic_events(fetch_bodies=False)
    got = {i.public_url.rsplit("/", 1)[1]: i.document_date and str(i.document_date.date()) for i in items}
    assert got == {"range_en": "2027-01-06", "cross_en": "2026-11-30", "newyear_en": None}
    assert {i.item_type for i in items} == {"eic_event"}
    assert "eismea-eic-events_en?" in asked[0] and "status%3Apast" in asked[0]


def test_bodies_are_read_from_the_event_pages(monkeypatch):
    _site(monkeypatch, PAGE)
    monkeypatch.setattr(eismea, "fetch_detail", lambda url: (f"text of {url[-8:]}", "<p>x</p>", "html"))
    assert all(i.body_txt for i in eismea.ingest_eismea_eic_events())


def test_an_empty_list_is_reported(monkeypatch):
    ec.take_partial_reads()
    _site(monkeypatch, "<main></main>")
    assert eismea.ingest_eismea_eic_events() == []
    assert "no event" in ec.take_partial_reads()[0]


def test_retention_the_route_and_the_feed_of_all_events_know_the_type():
    from pathlib import Path

    from main import app
    from scripts.sync_economy import INGESTORS

    assert expired_item("eic_event", __import__("datetime").date(2018, 1, 5))
    assert ("eismea", "eic_event") in INGESTORS
    assert {"/api/v2/eismea/eic-events", "/api/v2/eismea/eic-events/{item_id}"} <= {r.path for r in app.routes}
    events = (Path(__file__).resolve().parents[1] / "api/v2/events/__init__.py").read_text()
    assert events.count("item_type IN ('event', 'eic_event')") == 2
