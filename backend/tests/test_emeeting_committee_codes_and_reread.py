"""Every committee taking part (O277) and the weekly re-read (O280, O282), 16 Dec 2026.

A joint meeting is listed in the eMeeting archive of EACH committee taking part (408 joint agendas
under two committees, 25 under three), but the store kept one committee per agenda, so the
committee filter missed 336 agendas. And the twice-daily run re-reads only each committee's 12
newest agendas, while minutes and language versions arrive weeks later: 27 older agendas had
changed at eMeeting unseen. Every run now records the committees that list each agenda; the
Sunday run re-reads every agenda of the last 540 days inside a time budget.
"""
import asyncio
import datetime as dt
import importlib.util
import pathlib
from types import SimpleNamespace

import pytest

from services.scrapers.ep_emeeting_client import archive_listers, committee_codes

_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "sync_ep_emeeting.py"


@pytest.fixture(scope="module")
def sync():
    spec = importlib.util.spec_from_file_location("sync_eme_codes", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _stub(ref, day):
    return {"ojReference": ref, "date": day}


ARCHIVES = {
    "AFCO": [_stub("CJ70(2026)0928_1", "28.09.2026"), _stub("AFCO(2026)0915_1", "15.09.2026"),
             _stub("AFCO(2024)0115_1", "15.01.2024")],
    "SEDE": [_stub("SEDE(2026)1001_1", "01.10.2026"), _stub("CJ70(2026)0928_1", "28.09.2026")],
    "LIBE": [_stub("LIBE(2026)0318_3", "18.03.2026")],
    "EUDS": [_stub("LIBE(2026)0318_3", "18.03.2026")],
}
INDEX = [("AFCO", "Constitutional Affairs"), ("SEDE", "Security and Defence"), ("LIBE", "Civil Liberties"),
         ("EUDS", "European Democracy Shield")]


# --- who takes part ---------------------------------------------------------------------------

def test_each_agenda_lists_every_committee_whose_archive_lists_it():
    listers = archive_listers(ARCHIVES)
    assert listers["CJ70(2026)0928_1"] == {"AFCO", "SEDE"}
    assert listers["LIBE(2026)0318_3"] == {"LIBE", "EUDS"}       # not only CJ references
    assert listers["AFCO(2026)0915_1"] == {"AFCO"}


def test_an_unreadable_archive_lists_nothing():
    assert archive_listers({"AFCO": [], "SEDE": None}) == {}


def test_the_filing_committee_is_always_in_the_list_and_the_list_is_sorted():
    listers = archive_listers(ARCHIVES)
    assert committee_codes({"oj_reference": "CJ70(2026)0928_1", "committee_code": "SEDE"}, listers) == ["AFCO", "SEDE"]
    # Listed nowhere (8 held agendas eMeeting's archive no longer lists): its own committee.
    assert committee_codes({"oj_reference": "ITRE(2025)0101_1", "committee_code": "ITRE"}, listers) == ["ITRE"]


def test_a_partial_read_only_adds_to_what_is_stored():
    """A --committee run or a failed archive sees part of the lists: it never drops a committee."""
    partial = archive_listers({"AFCO": ARCHIVES["AFCO"]})
    row = {"oj_reference": "CJ70(2026)0928_1", "committee_code": "AFCO"}
    assert committee_codes(row, partial, held=["AFCO", "SEDE"]) == ["AFCO", "SEDE"]
    assert committee_codes(row, partial) == ["AFCO"]


class _Col:
    def __init__(self, name): self.name = name


class _Db:
    """Answers the committee-list refresh: one read of four columns, then one UPDATE per change."""

    def __init__(self, rows):
        self.rows, self.updates, self.commits = rows, [], 0
        self._filter = None

    def query(self, *cols):
        self._cols = cols
        return self

    def all(self):
        return [(r.id, r.oj_reference, r.committee_code, r.committee_codes) for r in self.rows]

    def filter(self, crit):
        self._filter = crit.right.value
        return self

    def update(self, values, synchronize_session=False):
        (col, value), = values.items()
        self.updates.append((self._filter, col.key, value))
        return 1

    def commit(self):
        self.commits += 1


def _row(ref, code, codes):
    return SimpleNamespace(id=ref + "-id", oj_reference=ref, committee_code=code, committee_codes=codes)


def test_refresh_brings_stored_lists_in_line_and_touches_only_what_differs(sync):
    listers = archive_listers(ARCHIVES)
    db = _Db([_row("CJ70(2026)0928_1", "AFCO", ["AFCO"]),            # gains SEDE
              _row("AFCO(2026)0915_1", "AFCO", ["AFCO"]),            # already right
              _row("LIBE(2026)0318_3", "LIBE", ["LIBE"]),            # gains EUDS
              _row("ITRE(2020)0101_1", "ITRE", ["ITRE", "CONT"])])   # no archive lists it: kept
    assert sync.refresh_committee_codes(db, listers, complete=True) == 2
    assert db.updates == [("CJ70(2026)0928_1-id", "committee_codes", ["AFCO", "SEDE"]),
                          ("LIBE(2026)0318_3-id", "committee_codes", ["EUDS", "LIBE"])]
    assert db.commits == 1


def test_whole_lists_replace_a_stale_committee_but_partial_ones_do_not(sync):
    stale = [_row("AFCO(2026)0915_1", "AFCO", ["AFCO", "JURI"])]
    db = _Db(stale)
    assert sync.refresh_committee_codes(db, archive_listers(ARCHIVES), complete=True) == 1
    assert db.updates[0][2] == ["AFCO"]
    db = _Db(stale)
    assert sync.refresh_committee_codes(db, archive_listers(ARCHIVES), complete=False) == 0


# --- the weekly re-read -----------------------------------------------------------------------

def test_the_reread_plan_takes_the_span_newest_first_each_agenda_once(sync):
    plan = sync.reread_plan(INDEX, ARCHIVES, seen={"SEDE(2026)1001_1"}, days=540, today=dt.date(2026, 12, 16))
    assert [(ref, code) for ref, code, _ in plan] == [
        ("CJ70(2026)0928_1", "AFCO"),      # a joint agenda once, under the first committee listing it
        ("AFCO(2026)0915_1", "AFCO"),
        ("LIBE(2026)0318_3", "LIBE"),
    ]                                       # SEDE 1 Oct already read this run; AFCO 2024 outside the span


def test_the_reread_plan_is_empty_without_archives(sync):
    assert sync.reread_plan(INDEX, {}, seen=set(), days=540) == []


def test_a_reread_stopped_by_its_budget_is_recorded_degraded(sync, monkeypatch):
    import services.sync.freshness as freshness
    rec = []
    monkeypatch.setattr(sync, "SessionLocal", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(freshness, "record_run", lambda db, **kw: rec.append(kw))
    out = {"committees": 26, "empty": [], "skipped": 0, "docs_new": 4,
           "reread_stopped": "time budget (1500s) reached after 700 of 900 agendas"}
    sync._record(out, dt.datetime.now(dt.timezone.utc))
    assert rec[0]["status"] == "degraded" and "700 of 900" in rec[0]["error"]


# --- the Sunday slot and the endpoint ----------------------------------------------------------

def _fires(utc):
    import scripts.cron_dispatch as cd
    return dict(cd.decide_tiers(utc))


def test_sunday_morning_rereads_other_runs_do_not():
    sunday_winter = dt.datetime(2026, 12, 20, 7, 0, tzinfo=dt.timezone.utc)     # 08:00 Brussels
    sunday_summer = dt.datetime(2027, 6, 20, 6, 0, tzinfo=dt.timezone.utc)      # 08:00 Brussels
    monday = dt.datetime(2026, 12, 21, 7, 0, tzinfo=dt.timezone.utc)
    sunday_afternoon = dt.datetime(2026, 12, 20, 13, 0, tzinfo=dt.timezone.utc)  # 14:00 Brussels
    assert _fires(sunday_winter)["ep_emeeting"] == "/api/cron/sync/ep-emeeting?reread_days=540"
    assert _fires(sunday_summer)["ep_emeeting"] == "/api/cron/sync/ep-emeeting?reread_days=540"
    assert _fires(monday)["ep_emeeting"] == "/api/cron/sync/ep-emeeting"
    assert _fires(sunday_afternoon)["ep_emeeting"] == "/api/cron/sync/ep-emeeting"


@pytest.mark.parametrize("days, args, timeout", [
    (0, ["--per-committee", "12"], 1800),
    (540, ["--per-committee", "12", "--reread-days", "540", "--max-seconds", "1500"], 3000),
])
def test_the_endpoint_passes_the_reread_to_the_script(monkeypatch, days, args, timeout):
    import api.cron as cron
    seen = {}

    async def fake_run(name, script, a, timeout):
        seen.update(name=name, script=script, args=a, timeout=timeout)
        return {"status": "success"}

    monkeypatch.setattr(cron, "_verify_cron_secret", lambda a: None)
    monkeypatch.setattr(cron, "_run_script_async", fake_run)
    asyncio.run(cron.cron_sync_ep_emeeting(authorization="x", reread_days=days))
    assert seen == {"name": "ep_emeeting", "script": "scripts/sync_ep_emeeting.py", "args": args, "timeout": timeout}
