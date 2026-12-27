"""F4E's news posts are served: the press-releases PDF archive stopped on 5 March 2025."""
import datetime as dt
from types import SimpleNamespace

import pytest

from services.scrapers import economy_f4e as f

POST = {"date": "2026-12-17T09:29:37", "link": "https://fusionforenergy.europa.eu/news/x/",
        "title": {"rendered": "F4E delivers &#8211; two machines"},
        "content": {"rendered": '<p>Presents for <a href="#">I</a><a href="#">T</a><a href="#">ER</a>.</p>'
                                "<ul><li>One</li></ul><script>x()</script>"}}


def site(pages, monkeypatch, total=None):
    asked = []

    def get(url):
        asked.append(url)
        n = int(url.rsplit("page=", 1)[1])
        if n > len(pages):
            return None
        return SimpleNamespace(json=lambda: pages[n - 1], headers={"x-wp-totalpages": str(total or len(pages))})

    monkeypatch.setattr(f, "http_get", get)
    monkeypatch.setattr(f.time, "sleep", lambda _s: None)
    return asked


def test_a_post_becomes_a_news_item_with_its_day_and_unbroken_words(monkeypatch):
    site([[POST]], monkeypatch)
    [it] = f.ingest_f4e_news()
    assert (it.body_code, it.item_type, it.public_url) == ("f4e", "news", POST["link"])
    assert it.title == "F4E delivers \u2013 two machines"
    assert it.document_date == dt.datetime(2026, 12, 17, tzinfo=dt.timezone.utc)
    assert it.body_txt == "Presents for ITER.\nOne"
    assert "<script>" not in it.body_html


def test_every_page_is_read(monkeypatch):
    full = [dict(POST, link=f"https://x/{i}") for i in range(100)]
    asked = site([full, [POST]], monkeypatch)
    assert len(f.ingest_f4e_news()) == 101 and len(asked) == 2


@pytest.mark.parametrize("pages,total", [([], 3), ([[POST]], 3)])
def test_a_page_that_does_not_answer_fails_the_read(monkeypatch, pages, total):
    site(pages, monkeypatch, total=total)
    with pytest.raises(RuntimeError):
        f.ingest_f4e_news()


def test_the_job_and_the_route_exist():
    from scripts.sync_economy import INGESTORS
    from api.v2.f4e import router

    assert INGESTORS[("f4e", "news")] is f.ingest_f4e_news
    assert "/f4e/news" in {r.path for r in router.routes}
