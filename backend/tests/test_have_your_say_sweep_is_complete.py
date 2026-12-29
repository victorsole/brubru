"""The Have Your Say sweep is unsorted: it sweeps twice when ids repeat, fails when too many are
missing, leaves out what retention deletes, and writes nothing unless told (27 Dec 2026)."""
import pathlib
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import sync_have_your_say as hys  # noqa: E402


def _hit(n, end="2026/06/01 23:59:59"):
    return {"id": float(n), "shortTitle": f"Initiative {n}",
            "currentStatuses": [{"isCurrent": True, "frontEndStage": "PLANNING_WORKFLOW",
                                 "receivingFeedbackStatus": "CLOSED", "feedbackEndDate": end}]}


def _pages(monkeypatch, sweeps, total):
    calls = []

    def fetch(page, size, attempts=4):
        calls.append(page)
        return {"totalPages": 1, "totalElements": total, "content": sweeps[min(len(calls), len(sweeps)) - 1]}
    monkeypatch.setattr(hys, "_fetch_page", fetch)
    return calls


def test_a_repeating_sweep_is_swept_again_and_united(monkeypatch):
    calls = _pages(monkeypatch, [[_hit(1), _hit(2), _hit(2)], [_hit(1), _hit(3), _hit(3)]], 3)
    assert len(hys.fetch_all(delay=0)) == 3 and len(calls) == 2 and hys.SWEEP_COMPLETE


class _Result(list):
    def fetchall(self): return self
    def scalar(self): return 0


class _DB:
    def __init__(self): self.sql = []
    def execute(self, statement, params=None):
        self.sql.append(str(statement))
        return _Result([])
    def commit(self): pass
    def rollback(self): pass
    def close(self): pass


def _run(monkeypatch, capsys):
    db = _DB()
    monkeypatch.setattr(hys, "SessionLocal", lambda: db)
    monkeypatch.setattr(sys, "argv", ["sync_have_your_say.py"])
    return hys.main(), capsys.readouterr().out, db


def test_the_default_is_a_dry_run_that_leaves_out_what_retention_deletes(monkeypatch, capsys):
    _pages(monkeypatch, [[_hit(1), _hit(2, "2017/03/01 23:59:59")]], 2)
    code, out, db = _run(monkeypatch, capsys)
    assert code == 0 and "not inserted: 1 new initiative(s) closed before 2019" in out
    assert not [s for s in db.sql if s.lstrip().upper().startswith(("INSERT", "UPDATE"))]


def test_too_many_missing_ids_fail_the_run(monkeypatch, capsys):
    _pages(monkeypatch, [[_hit(1), _hit(1)]], 2)
    code, out, _ = _run(monkeypatch, capsys)
    assert code == 1 and "INCOMPLETE" in out


def test_what_retention_deletes_is_not_inserted_and_a_stored_row_is_still_updated(monkeypatch):
    asked = []
    monkeypatch.setattr(hys, "publication_days", lambda iid: asked.append(iid) or (date(2018, 5, 1), date(2018, 7, 1)))
    row = lambda i, end=None, start=None, status="closed": {
        "initiative_id": i, "status": status, "end_date": end, "start_date": start}
    rows = [row("1", end=date(2017, 3, 1)), row("2"), row("3", end=date(2017, 3, 1)), row("4", end=date(2025, 1, 1)),
            row("5", status="open"), row("6", end=date(2019, 1, 1))]
    keep, expired, unread = hys.drop_expired(rows, existing={"3"}, pause=0)
    assert [r["initiative_id"] for r in keep] == ["3", "4", "5", "6"] and (expired, unread) == (2, 0)
    assert asked == ["2"]


def test_the_agency_sweep_does_not_insert_an_expired_one():
    from scripts import sync_agency_consultations as agency
    added = []

    class _Q:
        def filter(self, *a): return self
        def first(self): return None

    db = type("D", (), {"query": lambda self, *a: _Q(), "add": lambda self, row: added.append(row)})()
    r = {"id": 5, "body_code": "eba", "title": "A consultation", "summary": "", "public_url": "u", "body_txt": "",
         "document_date": datetime(2017, 4, 1, tzinfo=timezone.utc)}
    assert agency._upsert(db, r) == "skipped" and not added
    r["document_date"] = datetime(2027, 4, 1, tzinfo=timezone.utc)
    assert agency._upsert(db, r) == "added" and len(added) == 1


def test_the_record_reads_stop_after_a_run_of_expired_ones_newest_first(monkeypatch):
    asked = []
    monkeypatch.setattr(hys, "EXPIRED_IN_A_ROW", 3)
    monkeypatch.setattr(hys, "publication_days", lambda iid: asked.append(iid) or
                        ((date(2025, 1, 1), date(2025, 2, 1)) if int(iid) > 90 else (date(2017, 1, 1), date(2017, 2, 1))))
    rows = [{"initiative_id": str(i), "status": "closed", "end_date": None, "start_date": None} for i in range(1, 101)]
    keep, expired, unread = hys.drop_expired(rows, existing=set(), pause=0)
    assert [int(r["initiative_id"]) for r in keep] == list(range(100, 90, -1))
    assert len(asked) == 13 and expired == 3 and unread == 87
