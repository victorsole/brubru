"""TRIS feed: frontier enumeration, detail parsing and run recording (23 Sep 2026).

The feed counted down from a hard-coded id and re-read the same 46
notifications for six and a half months, recording nothing. A client found a
Spanish textile decree (page 27983) that we never saw. The parser also read
every comment and detailed opinion as absent.
"""
from __future__ import annotations

import asyncio
import importlib.util
import pathlib

import pytest

from services.scrapers.dg_grow.tris_scraper import TRISScraper
from services.scrapers.dg_grow.tris_scrapy import Walk, retry_after_seconds

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "tris_notification_27983.html"


@pytest.fixture(scope="module")
def parsed():
    s = TRISScraper()
    return s._parse_notification_detail(s._parse_html(FIXTURE.read_text(encoding="utf-8")), 27983)


def test_reference_country_and_title(parsed):
    assert parsed["reference"] == "2026/0266/ES"
    assert parsed["country"] == "ES"
    assert parsed["title"].startswith("Draft Royal Decree regulating textile and footwear products")


def test_extended_standstill_is_the_effective_end(parsed):
    assert parsed["standstill_end_date"].startswith("2026-09-28")
    assert parsed["standstill_original_end_date"].startswith("2026-08-28")
    assert parsed["standstill_extended"] is True


def test_comments_and_detailed_opinion_are_read(parsed):
    assert parsed["comments_by"] == ["European Commission"] and parsed["has_comments"] is True
    assert parsed["detailed_opinions"] == ["European Commission"] and parsed["has_detailed_opinion"] is True


def test_message_sections_are_captured(parsed):
    assert "Directive (EU) 2025/1892" in parsed["main_content"]
    assert parsed["product_description"].startswith("It applies to textile")
    assert "Law 7/2022" in parsed["grounds"]


def test_a_passed_standstill_is_never_called_adopted():
    s = TRISScraper()
    html = FIXTURE.read_text(encoding="utf-8").replace("28/08/2026 (28/09/2026)", "28/08/2020")
    d = s._parse_notification_detail(s._parse_html(html), 27983)
    assert d["status"] == "standstill_ended"


# --- enumeration -----------------------------------------------------------

def _walk(existing, **kw):
    w, asked = Walk(**kw), []
    while (nid := w.next_id()) is not None:
        asked.append(nid)
        w.record(nid, nid in existing)
    return w, asked


def test_counts_up_from_the_frontier_past_gaps():
    w, asked = _walk({101, 102, 105, 130}, frontier=100, recheck=0, miss_limit=25)
    assert w.frontier == 130 and w.new == 4 and asked[-1] == 155


def test_stops_after_miss_limit_and_keeps_frontier_when_nothing_new():
    w, asked = _walk(set(), frontier=500, recheck=0, miss_limit=5)
    assert asked == [501, 502, 503, 504, 505] and w.frontier == 500


def test_rechecks_below_the_frontier():
    _, asked = _walk({98, 99, 100}, frontier=100, recheck=3, miss_limit=2)
    assert asked == [101, 102, 100, 99, 98]


def test_max_new_caps_one_run():
    w, asked = _walk(set(range(1, 1000)), frontier=0, recheck=0, max_new=10)
    assert len(asked) == 10 and w.frontier == 10


def test_retry_after_is_honoured_else_the_backoff_step():
    assert retry_after_seconds("90", 0) == 90
    assert retry_after_seconds(None, 1) == 120
    assert retry_after_seconds("not a date", 9) == 240


# --- run recording -----------------------------------------------------------

@pytest.fixture()
def record(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "sync_dg_grow", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "sync_dg_grow.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import services.sync.freshness as freshness
    rec, age = [], {"days": 1}
    monkeypatch.setattr(freshness, "record_run", lambda db, **kw: rec.append(kw))

    class _DB:
        def rollback(self):
            pass

        def execute(self, *a, **k):
            class R:
                def scalar(self_inner):
                    return age["days"]
            return R()

    def go(stats, newest_age=1):
        age["days"] = newest_age
        mod._record_tris(_DB(), stats, None)
        return rec[-1]

    return go


def test_fresh_run_is_success(record):
    r = record({"synced": 60, "new": 12, "errors": 0, "frontier_before": 27740, "frontier_after": 27990})
    assert r["status"] == "success" and r["items_added"] == 12 and r["source_key"] == "tris"


def test_nothing_fetched_is_failed(record):
    assert record({"synced": 0, "new": 0, "errors": 0})["status"] == "failed"


def test_stale_newest_notification_is_degraded(record):
    r = record({"synced": 40, "new": 0, "errors": 0, "frontier_before": 5, "frontier_after": 5}, newest_age=12)
    assert r["status"] == "degraded" and "12 days old" in r["error"]


def test_throttled_run_is_degraded(record):
    r = record({"synced": 30, "new": 30, "errors": 0, "throttled": True, "frontier_after": 27843})
    assert r["status"] == "degraded" and "rate limited" in r["error"]


def test_crash_is_failed(record):
    assert record({"error": "ConnectionError: TRIS down"})["status"] == "failed"


def test_sync_writes_in_batches_and_survives_a_failed_batch(monkeypatch):
    import services.scrapers.dg_grow.dg_grow_sync_service as svc_mod
    import core.database as cdb

    class _S:
        def __init__(self):
            self.n = 0

        def execute(self, *a, **k):
            class R:
                def scalar(self_inner):
                    return 100
            return R()

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    sessions = []

    def factory():
        s = _S()
        sessions.append(s)
        return s

    monkeypatch.setattr(cdb, "SessionLocal", factory)
    service = svc_mod.DGGrowSyncService.__new__(svc_mod.DGGrowSyncService)
    service.db = _S()
    written = []

    def write(db, notif, stats):
        if notif["notification_number"] == 115:
            raise RuntimeError("dead connection")
        written.append(notif["notification_number"])
        stats["new"] += 1

    service._write_tris = write

    class _Tris:
        async def get_recent_notifications(self, days, frontier, on_item, **kw):
            for i in range(101, 126):
                on_item({"notification_number": i})
            self.last_frontier = 125

    service.tris = _Tris()
    stats = asyncio.run(service.sync_tris())
    assert len(sessions) == 3                      # batches of 10, 10, 5
    assert 101 in written and 125 in written       # batches around the failure landed
    assert stats["errors"] == 10                   # only the failed batch is lost


def test_a_403_run_is_degraded(record):
    r = record({"synced": 0, "new": 0, "errors": 0, "blocked": True, "frontier_after": 9})
    assert r["status"] == "degraded" and "403" in r["error"]
