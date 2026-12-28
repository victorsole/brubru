"""D12: FRA and Cedefop readers never run, wait out or retry a challenge. A walled run is degraded."""
import sys
from types import SimpleNamespace

import pytest

from scripts import backfill_event_dates, sync_economy
from services.scrapers import agency_consultations as ac, cedefop_content as c, fra_databases as fra
from services.scrapers.economy_common import SourceBlocked
from services.scrapers.eu_agency_listing import walk_listing

FRA_CHECK = "<html><head><title>FRA - Verification Required</title></head></html>"
PAD = "<!--" + "x" * c.STUB_CHARS + "-->"


def _web(monkeypatch, answer):
    asked = []

    def get(url, headers=None, timeout=None):
        asked.append((url, headers["User-Agent"]))
        status, body, final = answer(url)
        return SimpleNamespace(status_code=status, text=body, url=final or url)
    monkeypatch.setattr(ac.requests, "get", get)          # the one requests module both readers use
    monkeypatch.setattr(ac.time, "sleep", lambda s: None)
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    ac._last.clear()
    return asked


FRA = [fra.ingest_fra_case_law, fra.ingest_fra_topics, fra.ingest_fra_charterpedia]
CEDEFOP = [c.ingest_cedefop_news, c.ingest_cedefop_events, c.ingest_cedefop_publications, c.ingest_cedefop_topics]
WALLS = [(200, FRA_CHECK, None), (200, PAD, "https://x.europa.eu/challenge?return=%2Fen"), (403, "", None)]


@pytest.mark.parametrize("wall", WALLS)
@pytest.mark.parametrize("reader", FRA + CEDEFOP)
def test_a_challenge_is_blocked_after_one_request(monkeypatch, reader, wall):
    asked = _web(monkeypatch, lambda u: wall)
    with pytest.raises(SourceBlocked):
        reader()
    assert len(asked) == 1 and asked[0][1].startswith("BrubruBot/")


def test_the_short_stub_is_a_challenge_too(monkeypatch):
    asked = _web(monkeypatch, lambda u: (200, "<html>stub</html>", None))
    with pytest.raises(SourceBlocked):
        c.ingest_cedefop_news()
    assert len(asked) == 1


class _Db:
    def __init__(self):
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


@pytest.mark.parametrize("body,itype", [("fra", "case_law"), ("fra", "topic"), ("cedefop", "news")])
def test_the_sync_run_is_degraded_and_stores_nothing(monkeypatch, capsys, body, itype):
    _web(monkeypatch, lambda u: WALLS[0])
    db = _Db()
    monkeypatch.setattr(sync_economy, "ChunkedDb", lambda *a, **k: db)
    monkeypatch.setattr(sync_economy, "_BLOCKED", [])
    monkeypatch.setattr(sys, "argv", ["x", "--body", body, "--type", itype])
    sync_economy.main()
    out = capsys.readouterr().out
    assert "[SYNC_STATUS] degraded: blocked by the site" in out and "total upserted: 0" in out
    assert not [q for q in db.sql if "INSERT" in q.upper() or "UPDATE" in q.upper()]


def test_a_walk_keeps_the_pages_before_the_check_and_says_so(monkeypatch, capsys):
    page = '<a href="/en/x/one">A first listed item title</a>'
    asked = _web(monkeypatch, lambda u: (200, page, None) if u.endswith("page=0") else (200, FRA_CHECK, None))
    [item] = walk_listing("https://fra.europa.eu", "/en/x", "fra", "case_law", "/en/x/", "k")
    assert len(asked) == 2 and "degraded: fra case_law: page 1" in capsys.readouterr().out


def test_the_nightly_cedefop_job_stops_reading_item_pages_at_a_challenge(monkeypatch, capsys):
    items = [c.Item(body_code="cedefop", item_type="news", title="T", public_url=f"{c._BASE}/en/news/{n}")
             for n in ("a", "b")]
    asked = _web(monkeypatch, lambda u: (200, "stub", None))
    monkeypatch.setattr(c, "stored_complete", lambda u: False)
    monkeypatch.setattr(c, "_fetch_listing", lambda *a: items)
    assert len(c.ingest_cedefop_news()) == 2 and len(asked) == 1
    assert "[SYNC_STATUS] degraded: cedefop: item pages" in capsys.readouterr().out


def test_the_event_date_backfill_stops_at_a_challenge(monkeypatch, capsys):
    asked = _web(monkeypatch, lambda u: (200, "stub", None))

    class Db(_Db):
        def fetchall(self):
            return [(1, "u1"), (2, "u2")]
    db = Db()
    monkeypatch.setattr(backfill_event_dates.psycopg2, "connect", lambda dsn: db)
    monkeypatch.setenv("DATABASE_URL", "x")
    monkeypatch.setattr(sys, "argv", ["x", "--body", "cedefop"])
    backfill_event_dates.main()
    assert len(asked) == 1 and not [q for q in db.sql if "UPDATE" in q]
    assert "[SYNC_STATUS] degraded: stopped at a challenge" in capsys.readouterr().out
