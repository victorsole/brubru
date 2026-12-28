"""28 Dec 2026 (owner decision): /funding/tenders takes every TED notice, not only open calls with
14 days or more to bid. Notices outside that old scope keep their parsed fields, not their XML."""
import asyncio
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import fetch_tenders as ft  # noqa: E402
from services.tenders import status  # noqa: E402

PUBLISHED = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _fetcher(monkeypatch, parsed, **kw):
    f = ft.TenderFetcher.__new__(ft.TenderFetcher)
    f.all_notices, f.dry_run, f.min_deadline_days, f.only_new = True, False, 14, False
    f.parser = SimpleNamespace(parse_to_tender_dict=lambda xml, pub: parsed)
    f.scorer = SimpleNamespace(get_sme_analysis=lambda data: {})
    for k, v in kw.items():
        setattr(f, k, v)
    return f


def _parsed(**over):
    base = dict(title="T", form_type="competition", procedure_type="open",
                submission_deadline=PUBLISHED + timedelta(days=30))
    return {**base, **over}


@pytest.mark.parametrize("over,kept", [
    ({}, True),
    ({"procedure_type": "restricted"}, False),
    ({"submission_deadline": PUBLISHED + timedelta(days=13)}, False),
    ({"form_type": "result", "submission_deadline": None}, False),
    ({"form_type": None, "procedure_type": None, "submission_deadline": None}, True),   # unread: asked again later
])
def test_only_the_old_scope_keeps_its_xml(monkeypatch, over, kept):
    f = _fetcher(monkeypatch, _parsed(**over))
    row = f._create_tender({"publication-number": "1-2026", "PD": "2026-12-01+01:00"}, "<x/>")
    assert (row.xml_content == "<x/>") is kept and row.status == "unknown"


def test_a_value_longer_than_its_column_does_not_lose_the_notice(monkeypatch):
    f = _fetcher(monkeypatch, _parsed(official_name="B" * 900, documents_url="https://x/" + "a" * 900))
    row = f._create_tender({"publication-number": "1-2026", "PD": "2026-12-01+01:00"}, "<x/>")
    assert len(row.official_name) == 500 and row.documents_url is None


class _Query:
    def __init__(self, db, cols):
        self.db, self.cols = db, cols

    def options(self, *a):
        self.db.deferred = True
        return self

    def filter(self, *a):
        return self

    def all(self):
        return self.db.stored if len(self.cols) > 1 else []


class _Db:
    def __init__(self, stored=()):
        self.stored, self.deferred, self.added, self.log = list(stored), False, [], []

    def query(self, *cols):
        return _Query(self, cols)

    def add(self, row):
        self.added.append(row)

    def flush(self):
        self.log.append("flush")

    def commit(self):
        self.log.append("commit")

    def rollback(self):
        self.log.append("rollback")


def test_a_stored_notice_without_xml_by_choice_is_not_downloaded_again(monkeypatch):
    stored = [  # publication_number, has_xml, form_type, procedure, deadline, publication_date
        ("1-2026", False, "result", "open", None, PUBLISHED),                      # no XML by choice
        ("2-2026", False, None, None, None, PUBLISHED),                            # a failed download
        ("3-2026", False, "competition", "open", PUBLISHED + timedelta(30), PUBLISHED),  # in scope, XML missing
    ]
    f = _fetcher(monkeypatch, _parsed(), db=_Db(stored))
    asked = []

    async def batch(pubs, client):
        asked.extend(pubs)
        return {}

    async def nothing(*a, **k):
        return None

    f._fetch_xml_batch, f._process_notice = batch, nothing
    notices = [{"publication-number": p} for p in ("4-2026", "3-2026", "2-2026", "1-2026")]
    asyncio.run(f._process_chunk(notices, client=None))
    assert sorted(asked) == ["2-2026", "3-2026", "4-2026"]
    assert f.db.deferred   # the stored XML is not read just to see whether it is there


def test_each_chunk_is_committed_with_its_statuses_and_one_failure_loses_only_its_chunk(monkeypatch):
    monkeypatch.setattr(ft, "CHUNK", 2)
    refreshed = []
    monkeypatch.setattr(ft, "refresh_for", lambda db, pubs: refreshed.append(pubs))
    f = _fetcher(monkeypatch, _parsed(), db=_Db(), stats={"errors": 0, "error_details": []})
    seen = []

    async def chunk(notices, client):
        seen.append([n["publication-number"] for n in notices])
        if len(seen) == 2:
            raise RuntimeError("value too long")

    f._process_chunk = chunk
    asyncio.run(f._process_day([{"publication-number": str(i)} for i in (5, 3, 1, 4, 2)], client=None))
    assert seen == [["1", "2"], ["3", "4"], ["5"]]
    assert refreshed == [["1", "2"], ["5"]] and f.stats["errors"] == 1
    assert f.db.log == ["flush", "commit", "rollback", "flush", "commit"]


@pytest.mark.parametrize("form", ["result", "cont-modif", "dir-awa-pre", "completion", "bri"])
def test_a_notice_nobody_can_answer_is_closed_and_is_no_opportunity(form):
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.create_function("now", 0, lambda: "2026-12-28")
    db.execute("CREATE TABLE tenders (form_type TEXT, submission_deadline TEXT, status TEXT)")
    db.execute("INSERT INTO tenders VALUES (?, NULL, 'unknown')", (form,))
    assert db.execute(f"SELECT {status.STATUS_SQL} FROM tenders").fetchone()[0] == "closed"
    assert form in status.NOT_OPPORTUNITIES


@pytest.mark.parametrize("form,listed", [(None, True), ("competition", True), ("planning", True),
                                         ("result", False), ("dir-awa-pre", False)])
def test_the_opportunity_lists_leave_out_what_nobody_can_bid_on(form, listed):
    from sqlalchemy import create_engine, func, select, text
    from api.tenderator import _TED_OPPORTUNITY
    from api.v2.funding.opportunities import _TED_INVITES
    engine = create_engine("sqlite://")
    with engine.connect() as c:
        c.execute(text("CREATE TABLE tenders (form_type TEXT)"))
        c.execute(text("INSERT INTO tenders VALUES (:f)"), {"f": form})
        for condition in (_TED_OPPORTUNITY, _TED_INVITES):
            found = c.execute(select(func.count()).where(condition)).scalar()
            assert bool(found) is listed


def test_the_backfill_counts_what_is_missing_and_estimates_its_size():
    from scripts import backfill_ted_all_notices as job
    days = [date(2026, 11, 3), date(2026, 11, 2), date(2026, 11, 1)]
    totals = dict(zip(days, (3000, 2000, 0)))
    todo, count, mb = job.plan(days, totals, {days[0]: 1000, days[1]: 2100}, 6000.0)
    assert todo == [days[0]] and count == 2000 and mb == 12.0


def _run_backfill(monkeypatch, argv, row_bytes=6000.0):
    from scripts import backfill_ted_all_notices as job
    made = []

    class Db:
        def execute(self, sql, params=None):
            sql = str(sql)
            return SimpleNamespace(scalar=lambda: row_bytes if "indexes_size" in sql else "20 GB",
                                   fetchall=lambda: [])

        def close(self):
            pass

    class Fetcher:
        def __init__(self, **kw):
            made.append(kw)

        async def fetch_tenders(self, dates):
            made[-1]["dates"] = dates
            return {"errors": 0, "new": 1}

    async def totals(days, pause=0.5):
        return {d: 1000 for d in days}

    monkeypatch.setattr(job, "SessionLocal", Db)
    monkeypatch.setattr(job, "TenderFetcher", Fetcher)
    monkeypatch.setattr(job, "ted_totals", totals)
    return job.main(["--from-date", "2026-11-01", "--to-date", "2026-11-02", "--pause", "0", *argv]), made


def test_the_backfill_writes_nothing_unless_asked_and_refuses_above_its_size_limit(monkeypatch):
    assert _run_backfill(monkeypatch, []) == (0, [])
    assert _run_backfill(monkeypatch, ["--apply", "--max-mb", "5"]) == (1, [])
    code, made = _run_backfill(monkeypatch, ["--apply"])
    assert code == 0 and [m["dates"] for m in made] == [[date(2026, 11, 2)], [date(2026, 11, 1)]]
    assert all(m["all_notices"] and m["only_new"] for m in made)


def test_a_backfill_leaves_a_stored_notice_untouched(monkeypatch):
    f = _fetcher(monkeypatch, _parsed(), only_new=True, stats={"skipped": 0, "parsed": 0, "updated": 0})
    row = SimpleNamespace(xml_content=None)
    asyncio.run(f._process_notice({"publication-number": "1-2026"}, None, xml_cache={}, existing={"1-2026": row}))
    assert f.stats == {"skipped": 1, "parsed": 0, "updated": 0} and vars(row) == {"xml_content": None}
