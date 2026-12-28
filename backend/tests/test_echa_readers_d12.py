"""D12 / B103: no ECHA reader passes a challenge. A walled run is degraded and stores nothing."""
import sys
from types import SimpleNamespace

import pytest

from scripts import sync_economy
from services.scrapers import agency_consultations as ac, echa_candidate_list as cl, echa_news as news
from services.scrapers import economy_common
from services.scrapers.economy_common import SourceBlocked

WALLS = [(403, "<title>Service Temporarily Unavailable (503)</title>"), (200, "<title>Azure WAF</title>")]
READERS = [news.ingest_echa_news, news.ingest_echa_topics, cl.ingest_echa_candidate_list, ac.ingest_echa_consultations]


def _web(monkeypatch, answer):
    asked = []

    def get(url, headers=None, timeout=None):
        asked.append((url, headers["User-Agent"]))
        status, body = answer(url)
        return SimpleNamespace(status_code=status, text=body)
    monkeypatch.setattr(ac.requests, "get", get)
    monkeypatch.setattr(ac.time, "sleep", lambda s: None)
    monkeypatch.setitem(sys.modules, "playwright", None)          # any browser use fails loudly
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    ac._last.clear()
    return asked


@pytest.mark.parametrize("wall", WALLS)
@pytest.mark.parametrize("reader", READERS)
def test_a_wall_is_blocked_after_one_request_under_our_name(monkeypatch, reader, wall):
    asked = _web(monkeypatch, lambda u: wall)
    with pytest.raises(SourceBlocked):
        reader()
    assert len(asked) == 1 and asked[0][1].startswith("BrubruBot/")


class _Db:
    def __init__(self, *a, **k):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(str(sql))
        return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None, rowcount=0)

    def cursor(self):
        return self

    def fetchall(self):
        return []

    def commit(self):
        pass

    rollback = close = commit


@pytest.mark.parametrize("itype", ["news", "topic", "svhc_substance", "consultation"])
def test_the_run_is_degraded_and_stores_nothing(monkeypatch, capsys, itype):
    _web(monkeypatch, lambda u: WALLS[1])
    db = _Db()
    monkeypatch.setattr(sync_economy, "ChunkedDb", lambda *a, **k: db)
    # Every debt list the run reports starts empty: other tests leave module-level lists filled.
    monkeypatch.setattr(sync_economy, "_BLOCKED", [])
    monkeypatch.setattr(sync_economy, "_FAILED", [])
    monkeypatch.setattr(sync_economy, "PARTIAL", [])
    monkeypatch.setattr(economy_common, "_PARTIAL", [])
    monkeypatch.setattr(sys, "argv", ["x", "--body", "echa", "--type", itype])
    sync_economy.main()
    out = capsys.readouterr().out
    [line] = [l for l in out.splitlines() if l.startswith("[SYNC_STATUS] degraded:")]
    assert "blocked by the site" in line and "total upserted: 0" in out
    assert not [q for q in db.sql if "INSERT" in q.upper() or "UPDATE" in q.upper()]


def test_news_keeps_the_listing_when_only_the_articles_are_walled(monkeypatch, capsys):
    listing = '<a href="/-/one">A first ECHA news item</a></dt><dd class="NewsDate">24/09/2026</dd>'
    _web(monkeypatch, lambda u: (200, listing) if u.endswith("/news") else WALLS[0])
    [item] = news.ingest_echa_news()
    assert item.title == "A first ECHA news item"
    assert "degraded: echa news: article texts not read" in capsys.readouterr().out
