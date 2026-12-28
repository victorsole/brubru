"""O319: the comitology walk wrote back the pre-2019 papers the retention purge had deleted."""
import pytest

from scripts import backfill_eu_comitology as job
from services.retention import expired_comitology


def _doc(ref, created, start=None, end=None):
    return {"documentReference": ref, "creationDate": created, "meetingStartDate": start, "meetingEndDate": end}


ROWS = [_doc("old", "2015-03-01T10:00:00+01:00"),
        _doc("old-meeting-late", "2018-12-20T10:00:00Z", "2019-02-01", None),
        _doc("new", "2024-01-01T00:00:00Z"),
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
    assert db.written == ["old-meeting-late", "new", "undated"]
    assert "1 older than the retention floor left out" in capsys.readouterr().out


@pytest.mark.parametrize("args,expired", [
    (("2018-12-31",), True), (("2019-01-01",), False), (("2018-01-01", None, "2019-01-01"), False),
    (("2018-01-01", "2019-05-05", None), False), ((None, "2015-01-01", None), False)])
def test_the_rule_matches_the_purge(args, expired):
    assert expired_comitology(*args) is expired
