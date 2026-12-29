"""The daily readers take page 1, so news published before Brubru read a body was never loaded
(28 Dec 2026). The walk reads every page back to retention's floor, writes only what is missing,
writes nothing on a dry run, and stops a body at a wall."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from scripts import backfill_agency_news_history as h
from services.scrapers import economy_common as ec


def _page(*rows):
    return SimpleNamespace(text="".join(
        f'<article class="card"><a class="card-title" href="/content/{slug}">A story called {slug}</a>'
        f'<time datetime="{day}T10:00:00Z"></time></article>' for slug, day in rows))


def _era(pages):
    def get(url):
        if "press-releases" in url:
            return _page()
        n = int(url.split("page=")[1]) if "page=" in url else 0
        return pages[n] if n < len(pages) else _page()
    return get


class Db:
    rowcount = 1

    def __init__(self, held=()):
        self.sql, self.inserted, self.held, self.committed = [], [], list(held), False

    def cursor(self):
        self.closed = False
        return self

    def execute(self, sql, params=None):
        self.sql.append(sql)
        if sql.startswith("INSERT"):
            self.inserted.append(params)

    def fetchall(self):
        return [(u,) for u in self.held]

    db_bytes = 1

    def fetchone(self):
        return (self.db_bytes,)

    def commit(self):
        self.committed = True

    def rollback(self):
        pass

    closed = True

    def close(self):
        self.closed = True


BASE = "https://www.era.europa.eu/content/"
PAGES = [_page(("new", "2026-09-25"), ("held", "2026-09-01")),
         _page(("older", "2019-02-01")),
         _page(("ancient", "2018-12-31")),
         _page(("never-asked", "2019-05-05"))]


def test_it_walks_to_the_floor_and_takes_only_what_is_dated_on_or_after_it():
    asked = []
    get = _era(PAGES)
    found, unread = h.listed("era", get=lambda u: asked.append(u) or get(u))
    assert sorted(found) == [BASE + "held", BASE + "new", BASE + "older"] and unread == []
    assert not any("page=3" in u for u in asked)


def test_a_dry_run_reads_only():
    db = Db()
    assert h.main(["--body", "era"], conn=db, get=_era(PAGES)) == 0
    assert db.sql[0] == "SET TRANSACTION READ ONLY" and not db.inserted and not db.committed
    assert db.closed


def test_apply_writes_the_missing_items_with_their_text_and_date(monkeypatch):
    db = Db(held=[BASE + "held"])
    monkeypatch.setattr(ec, "fetch_detail", lambda url: (f"text of {url}", "<p>t</p>", "html"))
    assert h.main(["--body", "era", "--apply"], conn=db, get=_era(PAGES)) == 0
    assert [p[3] for p in db.inserted] == [BASE + "new", BASE + "older"]
    assert db.inserted[0][4] == f"text of {BASE}new" and db.inserted[0][6] == datetime(2026, 9, 25, 10, tzinfo=timezone.utc)
    assert db.committed


def test_a_wall_stops_that_body_and_is_named(capsys):
    def walled(url):
        raise ec.SourceBlocked(f"{url}: HTTP 429")

    db = Db()
    assert h.main(["--body", "era", "--body", "enisa", "--apply"], conn=db, get=walled) == 0
    out = capsys.readouterr().out
    assert "[SYNC_STATUS] degraded" in out and "era: blocked" in out and "enisa: blocked" in out
    assert not db.inserted


@pytest.mark.parametrize("status,headers,final", [
    (403, {}, "https://a/x"), (429, {}, "https://a/x"), (202, {}, "https://a/x"),
    (200, {"x-amzn-waf-action": "challenge"}, "https://a/x"), (200, {}, "https://a/challenge?return=x")])
def test_the_guard_reads_a_wall_as_a_wall(status, headers, final):
    resp = SimpleNamespace(status_code=status, headers=headers, url=final, text="")
    session = SimpleNamespace(get=lambda *a, **k: resp)
    with pytest.raises(ec.SourceBlocked):
        h.paced_get("https://a/x", session=session, sleep=lambda s: None)


def test_the_frontex_daily_reader_still_reads_its_cards(monkeypatch):
    from services.scrapers import economy_frontex as fx
    card = ('<article><h3><a href="/media-centre/news/news-release/a-patrol-story-AbC">A patrol story told</a></h3>'
            '<span class="date">2026-12-17</span></article>')
    monkeypatch.setattr(fx, "http_get", lambda url: SimpleNamespace(text=card))
    (item,) = fx.ingest_frontex_news(fetch_bodies=False)
    assert item.title == "A patrol story told" and item.document_date.day == 17
    assert item.public_url.endswith("a-patrol-story-AbC")


def test_an_item_page_that_was_not_read_is_not_written(monkeypatch, capsys):
    db = Db()
    monkeypatch.setattr(ec, "fetch_detail", lambda url: (None, None, "unreachable"))
    assert h.main(["--body", "era", "--apply"], conn=db, get=_era(PAGES)) == 0
    assert not db.inserted and "3 item page(s) not read" in capsys.readouterr().out


def test_a_full_database_writes_nothing(monkeypatch, capsys):
    db = Db()
    db.db_bytes = 24_300_000_000
    monkeypatch.setattr(ec, "fetch_detail", lambda url: ("t", "<p>t</p>", "html"))
    assert h.main(["--body", "era", "--apply"], conn=db, get=_era(PAGES)) == 0
    assert not db.inserted and "24.3 GB" in capsys.readouterr().out


def test_sizes_reads_the_pages_and_writes_nothing(monkeypatch, capsys):
    db = Db()
    monkeypatch.setattr(ec, "fetch_detail", lambda url: ("abcd", "<p>abcd</p>", "html"))
    assert h.main(["--body", "era", "--sizes"], conn=db, get=_era(PAGES)) == 0
    assert "pages read=3 not_read=0 with_text=3 under_500_chars=3 text_bytes=12 html_bytes=33" in capsys.readouterr().out
    assert not db.inserted and not db.committed


def test_a_run_gives_the_shared_fetcher_back():
    before = ec.http_get
    h.main(["--body", "era"], conn=Db(), get=_era(PAGES))
    assert ec.http_get is before


@pytest.mark.parametrize("args", [["--apply"], ["--sizes"], []])
def test_no_database_session_is_open_while_a_page_is_asked_for(monkeypatch, args):
    db = Db()
    pages = _era(PAGES)
    states = []
    monkeypatch.setattr(ec, "fetch_detail", lambda url: states.append(db.closed) or ("t", "<p>t</p>", "html"))
    h.main(["--body", "era", *args], conn=db, get=lambda u: states.append(db.closed) or pages(u))
    assert states and all(states) and db.closed


def test_an_error_part_way_still_gives_the_shared_fetcher_back(monkeypatch):
    before = ec.http_get

    def boom(url):
        raise RuntimeError("a page that could not be parsed")

    monkeypatch.setattr(ec, "fetch_detail", boom)
    with pytest.raises(RuntimeError):
        h.main(["--body", "era", "--apply"], conn=Db(), get=_era(PAGES))
    assert ec.http_get is before


def test_pages_that_repeat_the_front_page_do_not_end_the_list():
    """ENISA answers some page numbers with page 1's rows (28 Dec 2026)."""
    pages = [PAGES[0], PAGES[0], PAGES[0], PAGES[1]]
    found, _ = h.listed("era", get=_era(pages))
    assert BASE + "older" in found
