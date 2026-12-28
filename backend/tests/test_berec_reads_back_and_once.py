"""BEREC: the news lists page back to 2019 (the reader read four pages), and one page was stored up to
three times under /index%2Ephp/ addresses (28 Dec 2026)."""
import pytest
from services.scrapers import economy_berec as berec

BASE = berec._BASE


def _card(href, day):
    return (f'<div class="news-teaser-article"><h3><a href="{href}">{href}</a></h3>'
            f'<span class="teaser-date">{day}</span></div>')


def _page(*cards):
    return type("R", (), {"text": "<main>" + "".join(cards) + "</main>"})()


@pytest.fixture
def site(monkeypatch):
    pages = {"": _page(_card("/index%2Ephp/en/news/latest-news/a", "18 December 2026")),
             "?page=1": _page(_card("/index%2ephp/en/news/latest-news/a", "18 December 2026"),
                              _card("/en/news/latest-news/b", "3 March 2019")),
             "?page=2": _page(_card("/en/news/latest-news/c", "2 May 2018")),
             "?page=3": _page(_card("/en/news/latest-news/d", "1 May 2018"))}
    asked = []

    def get(url):
        asked.append(url.partition("latest-news")[2])
        return pages.get(asked[-1])

    monkeypatch.setattr(berec, "NEWS_PAGES", [f"{BASE}/en/news/latest-news"])
    monkeypatch.setattr(berec, "http_get", get)
    monkeypatch.setattr(berec.time, "sleep", lambda s: None)
    monkeypatch.setattr(berec, "fetch_detail", lambda url: ("text", "<p/>", "html"))
    monkeypatch.setattr(berec, "stored_complete", lambda url: url.endswith("/a"))
    return asked


def test_the_news_run_pages_back_to_the_floor_and_keeps_one_address(site):
    items = berec.ingest_berec_news()
    assert [i.public_url for i in items] == [f"{BASE}/en/news/latest-news/a", f"{BASE}/en/news/latest-news/b"]
    assert site == ["", "?page=1", "?page=2"]
    assert [i.body_txt for i in items] == [None, "text"]


def test_a_run_reads_only_so_many_texts(site, monkeypatch):
    monkeypatch.setattr(berec, "stored_complete", lambda url: False)
    monkeypatch.setattr(berec, "_BODIES_A_RUN", 1)
    assert [i.body_txt for i in berec.ingest_berec_news()] == ["text", None]


def test_a_listing_that_does_not_answer_is_said_aloud(monkeypatch, capsys):
    monkeypatch.setattr(berec, "http_get", lambda url: None)
    assert berec.ingest_berec_news(fetch_bodies=False) == []
    assert "[SYNC_STATUS] degraded: BEREC listing" in capsys.readouterr().out
