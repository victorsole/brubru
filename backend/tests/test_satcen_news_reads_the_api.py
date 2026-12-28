"""SatCen news comes from the site's JSON API, with its dates (28 Dec 2026): the pages print none,
so every new item was refused as undated from 8 July."""
import pytest

from services.scrapers import economy_common as ec
from services.scrapers import economy_satcen as satcen
from services.retention import FLOOR

NEWS = "news-page-id"


def _article(slug, day, parent=NEWS, published=True):
    return {"permalink": slug, "name": f"Title of {slug}", "date": f"{day}T11:00:00Z", "parent": parent,
            "published": published}


ROWS = [_article("SatCen Signs CISE", "2026-06-30"), _article("new-visit", "2026-11-27"),
        _article("older-event", "2018-12-31"), _article("first-of-floor", FLOOR),
        _article("draft", "2026-12-01", published=False), _article("other-page", "2026-12-02", parent="x")]


class _Response:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def json(self):
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(str(self.status_code))


@pytest.fixture
def api(monkeypatch):
    calls = []

    def get(url, headers=None, timeout=None):
        path = url.split("/api/")[1]
        calls.append(path)
        assert headers["User-Agent"].startswith("Brubru/")
        if path == "ArticlePerma/news":
            return _Response({"id": NEWS})
        if path.startswith("FullArticleForType"):
            return _Response(ROWS)
        return _Response({"text": "<p>On a day, SatCen did a thing.</p><p>Second line.</p>"})

    monkeypatch.setattr(satcen.requests, "get", get)
    monkeypatch.setattr(satcen.time, "sleep", lambda s: None)
    ec.clear_scope()
    ec._KNOWN.clear()
    yield calls
    ec.clear_scope()
    ec._KNOWN.clear()


def test_the_news_are_the_published_articles_of_the_news_page_since_the_floor(api):
    items = satcen.ingest_satcen_news()
    assert [i.title for i in items] == ["Title of new-visit", "Title of SatCen Signs CISE", "Title of first-of-floor"]
    assert [i.document_date.date().isoformat() for i in items] == ["2026-11-27", "2026-06-30", FLOOR]
    assert items[1].public_url == "https://www.satcen.europa.eu/News/SatCen%20Signs%20CISE"
    assert items[0].body_txt == "On a day, SatCen did a thing.\nSecond line."
    assert items[0].body_html.startswith("<p>")


def test_a_run_reads_no_more_than_its_share_of_texts_newest_first(api, monkeypatch, capsys):
    monkeypatch.setattr(satcen, "_BODIES_A_RUN", 1)
    items = satcen.ingest_satcen_news()
    assert [bool(i.body_txt) for i in items] == [True, False, False]
    assert sum(1 for c in api if c.startswith("ArticlePerma/") and c != "ArticlePerma/news") == 1
    assert "2 left for later runs" in capsys.readouterr().out


def test_a_text_already_held_is_not_read_again(api):
    url = "https://www.satcen.europa.eu/News/first-of-floor"
    ec.set_scope("satcen", "news", lambda: [(url, "Title", ec._iso_dt("2019-01-01T00:00:00Z"), 900, url)])
    satcen.ingest_satcen_news()
    assert "ArticlePerma/first-of-floor" not in api and "ArticlePerma/new-visit" in api


def test_no_body_read_when_none_is_asked(api):
    assert all(i.body_txt is None for i in satcen.ingest_satcen_news(fetch_bodies=False)) and len(api) == 2


@pytest.mark.parametrize("status, error", [(403, ec.SourceBlocked), (429, ec.SourceBlocked), (500, RuntimeError)])
def test_a_refusal_is_reported(api, monkeypatch, status, error):
    monkeypatch.setattr(satcen.requests, "get", lambda *a, **k: _Response({}, status))
    with pytest.raises(error):
        satcen.ingest_satcen_news()


def test_an_empty_news_page_is_an_error(api, monkeypatch):
    monkeypatch.setattr(satcen, "_api", lambda path: {"id": NEWS} if path == "ArticlePerma/news" else [])
    with pytest.raises(RuntimeError):
        satcen.ingest_satcen_news()
