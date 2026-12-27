"""EIGE rows hold the item's text, not only "title / date" (800 of 1,255 did, 27 Dec 2026), and one
page is one row."""
from types import SimpleNamespace

from services.scrapers import eige_content as e

LISTING = ('<div class="teaser-title"> <a href="/newsroom/news/forum?language_content_entity=en">Forum</a></div>15 Dec 2026'
           '<div class="teaser-title"> <a href="/newsroom/news/forum">Forum</a></div>15 Dec 2026')
TEXT = "Hundreds of gender equality champions joined EIGE for its third biennial gathering in Brussels, to explore growth as an engine."
PAGE = (f'<main><div class="field--name-body"><p>EIGE boilerplate.</p></div><div class="field--name-body">'
        f"<p>{TEXT}</p><script>x()</script></div></main>")


def listing(monkeypatch, html=LISTING):
    class Session:
        headers = {}

        def get(self, url, params=None, timeout=None):
            return SimpleNamespace(status_code=200, text=html if params["page"] == 0 else "")

    monkeypatch.setattr(e.requests, "Session", Session)
    monkeypatch.setattr(e.time, "sleep", lambda _s: None)
    monkeypatch.setattr(e, "stored_complete", lambda url: False)
    asked = []
    monkeypatch.setattr(e, "http_get", lambda url: asked.append(url) or SimpleNamespace(text=PAGE))
    return asked


def test_the_text_is_read_from_the_page_and_the_language_query_is_not_a_second_row(monkeypatch):
    asked = listing(monkeypatch)
    [it] = e.ingest_eige_news()
    assert it.public_url == "https://eige.europa.eu/newsroom/news/forum" == asked[0]
    assert it.body_txt == TEXT and it.source_kind == "html" and "<script>" not in it.body_html


def test_a_row_stored_with_its_text_is_not_read_again(monkeypatch):
    asked = listing(monkeypatch)
    monkeypatch.setattr(e, "stored_complete", lambda url: True)
    [it] = e.ingest_eige_news()
    assert asked == [] and it.source_kind == "eige_drupal"


def test_the_run_reads_at_most_its_budget(monkeypatch):
    many = "".join(f'<div class="teaser-title"> <a href="/newsroom/news/{i}">T{i}</a></div>15 Dec 2026' for i in range(30))
    asked = listing(monkeypatch, many)
    monkeypatch.setattr(e, "PAGES_PER_RUN", 25)
    e.ingest_eige_news()
    assert len(asked) == 25 and asked[:20] == [f"{e._BASE}/newsroom/news/{i}" for i in range(20)]


def test_the_twin_repair_writes_only_with_apply():
    from scripts import repair_eige_query_twins as r

    class Db:
        updates = []

        def cursor(self):
            return self

        def execute(self, sql, params=None):
            if sql.startswith("UPDATE"):
                self.updates.append(params)

        def fetchall(self):
            return [(11, 7)]

        def commit(self):
            pass

        def rollback(self):
            pass

    db = Db()
    assert r.main([], conn=db) == 0 and db.updates == []
    assert r.main(["--apply"], conn=db) == 0 and db.updates == [(7, 11)]


def test_past_events_are_read_although_their_addresses_are_not_under_past(monkeypatch):
    pages = {"/newsroom/events": '<div class="teaser-title"> <a href="/newsroom/events/next">N</a></div>15 Dec 2026',
             "/newsroom/events/past": '<div class="teaser-title"> <a href="/newsroom/events/done">D</a></div>1 Dec 2026'
                                      '<div class="teaser-title"> <a href="/newsroom/news/other">O</a></div>1 Dec 2026'}

    class Session:
        headers = {}

        def get(self, url, params=None, timeout=None):
            return SimpleNamespace(status_code=200, text=pages[url.split("europa.eu")[1]] if params["page"] == 0 else "")

    monkeypatch.setattr(e.requests, "Session", Session)
    monkeypatch.setattr(e.time, "sleep", lambda _s: None)
    got = e.ingest_eige_events(fetch_bodies=False)
    assert [i.public_url.split("europa.eu")[1] for i in got] == ["/newsroom/events/next", "/newsroom/events/done"]
