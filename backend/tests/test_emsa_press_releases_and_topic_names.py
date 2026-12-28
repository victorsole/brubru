"""EMSA: press releases are a list of their own and were never read; two topic pages were stored under
another article's title (28 Dec 2026)."""
import pytest

from services.scrapers import economy_emsa as emsa


def _card(number, day, section="press-releases"):
    return (f'<li class="fc_bloglist_item"><span class="fc_item_title"><a href="/newsroom/{section}/item/{number}-x.html">'
            f'Release number {number}</a></span><div class="value field_created">{day}</div></li>')


def _page(*cards):
    return type("R", (), {"text": "<ul>" + "".join(cards) + "</ul>"})()


@pytest.fixture
def site(monkeypatch):
    pages = {0: _page(_card(1, "06.06.2025"), _card(2, "10.03.2023")),
             5: _page(_card(3, "04.02.2019"), _card(4, "26.09.2018")),
             10: _page(_card(5, "02.06.2017"))}
    asked = []

    def get(url):
        asked.append(url)
        if "latest-news" in url:
            return _page(_card(9, "22.12.2026", "latest-news"))
        return pages.get(int(url.split("start=")[1]))

    monkeypatch.setattr(emsa, "http_get", get)
    monkeypatch.setattr(emsa.time, "sleep", lambda s: None)
    monkeypatch.setattr(emsa, "fetch_detail", lambda url: ("text of " + url, "<p>x</p>", "html"))
    monkeypatch.setattr(emsa, "stored_complete", lambda url: url.endswith("/1-x.html"))
    return asked


def test_the_news_run_reads_the_press_releases_back_to_the_floor(site):
    items = emsa.ingest_emsa_news()
    assert [i.title[-1] for i in items] == ["9", "1", "2", "3"]          # 2018 and earlier left out
    assert [u.split("start=")[1] for u in site if "press" in u] == ["0", "5", "10"]
    bodies = {i.title[-1]: i.body_txt for i in items}
    assert bodies["1"] is None and bodies["2"].endswith("/2-x.html")     # a held text is not read again


def test_a_run_reads_only_so_many_press_texts(site, monkeypatch):
    monkeypatch.setattr(emsa, "_BODIES_A_RUN", 1)
    assert [i.title[-1] for i in emsa.ingest_emsa_news() if i.body_txt] == ["9", "2"]


def test_a_press_page_that_does_not_answer_is_said_aloud(monkeypatch, capsys):
    monkeypatch.setattr(emsa, "http_get", lambda url: None)
    assert emsa._press_releases(fetch_bodies=False) == []
    assert "[SYNC_STATUS] degraded: EMSA press releases" in capsys.readouterr().out


@pytest.mark.parametrize("page, title", [
    ('<title>Maritime Security - EMSA - European Maritime Safety Agency</title><h2 class="cattitle">Maritime Security</h2>'
     '<h2 class="contentheading">A news card</h2>', "Maritime Security"),
    ('<title>Places of Refuge - EMSA - European Maritime Safety Agency</title><h2 class="contentheading">A news card</h2>'
     '<div class="page-header">A banner</div>', "Places of Refuge"),
    ('<title>Capacity Building -  EMSA Academy - EMSA - European Maritime Safety Agency</title>',
     "Capacity Building - EMSA Academy"),
    ("<p>nothing</p>", "Some Page")])
def test_a_topic_takes_the_pages_own_name(monkeypatch, page, title):
    monkeypatch.setattr(emsa, "_TOPIC_PATHS", ["/we-do/some-page.html"])
    monkeypatch.setattr(emsa, "http_get", lambda url: type("R", (), {"text": page})())
    assert emsa.ingest_emsa_topics(fetch_bodies=False)[0].title == title
