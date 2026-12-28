"""EDA's pages sit inside one ASP.NET <form>: topics were stored with no text (28 Dec 2026)."""
import pytest

from services.scrapers import economy_common as ec
from services.scrapers import economy_eda as eda

PARA = "The Agency supports Member States in improving their defence capabilities through cooperation. "
PAGE = (f"<html><head><title>Capability Development</title></head><body><nav>Menu</nav><form id='aspnetForm'>"
        f"<div id='Main'><h1>Capability Development</h1><p>{PARA * 5}</p></div></form></body></html>")


class _R:
    status_code, text, headers = 200, PAGE, {"content-type": "text/html; charset=utf-8"}


@pytest.fixture
def web(monkeypatch):
    monkeypatch.setattr(eda, "http_get", lambda url: _R())
    monkeypatch.setattr(ec, "http_get", lambda url: _R())
    monkeypatch.setattr(eda.time, "sleep", lambda s: None)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)
    monkeypatch.setattr(eda, "_TOPIC_PATHS", ["/what-we-do"])


def test_a_topic_page_keeps_its_text(web):
    item = eda.ingest_eda_topics()[0]
    assert "defence capabilities through cooperation" in item.body_txt and "Menu" not in item.body_txt
    assert eda.ingest_eda_topics(fetch_bodies=False)[0].body_txt is None


@pytest.mark.parametrize("kind, filled", [("html", True), ("known", False), ("pdf", False)])
def test_a_listed_item_is_read_again_only_when_its_page_gave_no_text(web, monkeypatch, kind, filled):
    monkeypatch.setattr(eda, "_parse_cards", lambda html, url: [("https://eda.europa.eu/n", "A news title", None)])
    monkeypatch.setattr(eda, "fetch_detail", lambda url: (None, None, kind))
    assert bool(eda.ingest_eda_news()[0].body_txt) is filled


def test_a_file_that_is_not_a_page_is_not_parsed(web, monkeypatch):
    monkeypatch.setattr(_R, "headers", {"content-type": "application/zip"})
    assert eda._page_text("https://eda.europa.eu/x") == (None, None)
