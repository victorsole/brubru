"""O319: the comitology walk wrote back the pre-2019 papers the retention purge had deleted.
B169 (29 Dec 2026): the walk stores from 2024 only; the purge still cuts at the 2019 floor."""
import pytest

from scripts import backfill_eu_comitology as job
from services.retention import COMITOLOGY_FROM, RULES, expired_comitology


def _doc(ref, created, start=None, end=None):
    return {"documentReference": ref, "creationDate": created, "meetingStartDate": start, "meetingEndDate": end}


ROWS = [_doc("old", "2015-03-01T10:00:00+01:00"),
        _doc("old-meeting-late", "2018-12-20T10:00:00Z", "2019-02-01", None),
        _doc("new", "2024-01-01T00:00:00Z"),
        _doc("2023", "2023-12-31T10:00:00Z"),
        _doc("2023-for-a-2024-meeting", "2023-12-20T10:00:00Z", "2024-01-15", None),
        _doc("undated", None)]


class _Db:
    def __init__(self):
        self.written = []

    def execute(self, sql, params=None):
        if "INSERT INTO eu_comitology_documents" in sql:
            self.written.append(params["document_reference"])

    def fetchone(self):
        return None

    def commit(self): pass
    def rollback(self): pass
    def close(self): pass


def test_main_writes_no_document_the_purge_deletes(monkeypatch, capsys):
    db = _Db()
    monkeypatch.setattr(job, "ChunkedDb", lambda: db)
    monkeypatch.setattr(job, "post_json", lambda url, body: {"totalElements": 4, "content": ROWS, "last": True})
    monkeypatch.setattr("sys.argv", ["x", "--apply", "--skip-committees", "--limit", "100", "--max-seconds", "720"])
    job.main()
    assert db.written == ["new", "2023-for-a-2024-meeting", "undated"]
    assert "3 dated before 2024-01-01 left out" in capsys.readouterr().out


@pytest.mark.parametrize("args,expired", [
    (("2018-12-31",), True), (("2019-01-01",), False), (("2018-01-01", None, "2019-01-01"), False),
    (("2018-01-01", "2019-05-05", None), False), ((None, "2015-01-01", None), False)])
def test_the_rule_matches_the_purge(args, expired):
    assert expired_comitology(*args) is expired


def test_the_cut_off_is_2024():
    assert COMITOLOGY_FROM == "2024-01-01" and not expired_comitology("2024-01-01", floor=COMITOLOGY_FROM)
    assert expired_comitology("2023-12-31", floor=COMITOLOGY_FROM)


@pytest.mark.parametrize("created, start, end, goes", [
    ("2015-01-01", None, None, True), ("2019-01-01", None, None, True), ("2023-12-31", None, None, True),
    ("2018-12-01", "2020-01-01", None, True), ("2023-12-01", "2024-01-15", None, False),
    ("2023-12-01", "2023-12-30", "2024-01-02", False), ("2024-01-01", None, None, False),
    (None, None, None, False)])
def test_the_purge_rule_run_by_a_database(created, start, end, goes):
    import sqlite3

    where = next(r.where for r in RULES if r.table == "eu_comitology_documents").replace("DATE '", "'")
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE d (creation_date, meeting_start_date, meeting_end_date)")
    db.execute("INSERT INTO d VALUES (?, ?, ?)", (created, start, end))
    assert db.execute(f"SELECT count(*) FROM d WHERE {where}").fetchone()[0] == int(goes)
