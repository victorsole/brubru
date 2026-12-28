"""BEREC: the news lists page back to 2019 (the reader read four pages), and one page was stored up to
three times under /index%2Ephp/ addresses (28 Dec 2026)."""
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from scripts import fix_berec_index_php as fix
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


def _table(rows):
    engine = create_engine("sqlite://", poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _: c.create_function("now", 0, lambda: "2026-12-29"))
    with engine.begin() as c:
        c.execute(text("CREATE TABLE economy_items (id INTEGER PRIMARY KEY, body_code TEXT, item_type TEXT, "
                       "public_url TEXT, guid TEXT, removed_at TEXT, superseded_by INTEGER, updated_at TEXT, "
                       "UNIQUE (body_code, item_type, public_url))"))
        for i, path in rows:
            c.execute(text("INSERT INTO economy_items (id, body_code, item_type, public_url) "
                           "VALUES (:i, 'berec', 'news', :u)"), {"i": i, "u": BASE + path})
    return sessionmaker(bind=engine)


ROWS = [(1, "/index%2Ephp/en/x"), (2, "/index%2ephp/en/x"), (3, "/en/x"),
        (4, "/index%2Ephp/en/y"), (5, "/index.php/en/y"), (6, "/en/z")]


def _state(Session):
    return {r[0]: (r[1].removeprefix(BASE), r[2]) for r in
            Session().execute(text("SELECT id, public_url, superseded_by FROM economy_items"))}


def test_each_page_keeps_one_row_and_every_id(monkeypatch, capsys):
    Session = _table(ROWS)
    monkeypatch.setattr(fix, "SessionLocal", Session)
    assert fix.main(["--apply"]) == 0
    assert _state(Session) == {1: ("/index%2Ephp/en/x", 3), 2: ("/index%2ephp/en/x", 3), 3: ("/en/x", None),
                               4: ("/en/y", None), 5: ("/index.php/en/y", 4), 6: ("/en/z", None)}
    capsys.readouterr()
    assert fix.main(["--apply"]) == 0
    assert "0 row(s) moved to the plain address, 0 copies" in capsys.readouterr().out


def test_a_replaced_row_at_the_plain_address_is_refused(monkeypatch, capsys):
    Session = _table(ROWS[:3])
    db = Session()
    db.execute(text("UPDATE economy_items SET removed_at = 'x' WHERE id = 3"))
    db.commit()
    monkeypatch.setattr(fix, "SessionLocal", Session)
    assert fix.main(["--apply"]) == 1 and _state(Session)[1][1] is None
    assert "[ERROR]" in capsys.readouterr().out


def test_without_apply_nothing_is_written(monkeypatch, capsys):
    Session = _table(ROWS)

    class ReadOnly:
        def __init__(self):
            self.db = Session()

        def execute(self, statement, params=None):
            sql = str(statement)
            if sql.startswith("SET TRANSACTION"):
                return None
            assert sql.startswith("SELECT"), sql
            return self.db.execute(statement, params or {})

        def close(self):
            self.db.close()

    monkeypatch.setattr(fix, "SessionLocal", ReadOnly)
    assert fix.main([]) == 0
    assert "1 row(s) moved to the plain address, 3 copies pointed at it: would change" in capsys.readouterr().out
