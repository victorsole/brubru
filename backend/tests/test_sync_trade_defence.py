"""The TRON writer: main() against a fake case list and a fake table."""
import requests

import scripts.sync_trade_defence as job
from services.scrapers import commission_trade_defence as td


class _Resp:
    def __init__(self, rows, status=200):
        self.rows, self.status = rows, status

    def raise_for_status(self):
        if self.status != 200:
            raise requests.HTTPError(str(self.status))

    def json(self):
        return self.rows


def _case(n, status="In force"):
    return {"caseInitId": n, "shortName": f"Product {n}", "caseCategory": "AD", "measureStatus": status}


class _Conn:
    def close(self):
        pass


def _run(monkeypatch, rows, held_ids, status=200, argv=("--apply",)):
    written = {}
    monkeypatch.setattr(td.requests, "post", lambda *a, **k: _Resp(rows, status))
    monkeypatch.setattr(job, "FLOOR", 90)
    held = {td._CASE + str(i): {"id": i, "public_url": td._CASE + str(i), "title": f"Product {i}",
                                "summary": "old", "body_md5": "x", "document_date": None,
                                "removed_at": None, "source_kind": "tron"} for i in held_ids}
    monkeypatch.setattr(job.rw, "connect", lambda: _Conn())
    monkeypatch.setattr(job.stable_order, "keep_stored_order", lambda *a: None)
    monkeypatch.setattr(job.rw, "read_held", lambda *a: (held, True))
    monkeypatch.setattr(job.rw, "backup", lambda rows, t: written.setdefault("backup", rows))
    monkeypatch.setattr(job.rw, "write", lambda conn, b, t, result, mark: written.update(result=result, mark=mark))
    return job.main(list(argv)), written


def test_new_cases_and_changed_statuses_are_written_and_a_dropped_one_marked(monkeypatch):
    rows = [_case(n, "Expired") for n in range(100)]
    rc, w = _run(monkeypatch, rows, held_ids=list(range(99)) + [500])
    assert rc == 0 and len(w["result"]["new"]) == 1 and len(w["result"]["changed"]) == 99
    assert [r["id"] for r in w["backup"]] == [500]


def test_an_unread_or_short_list_writes_nothing(monkeypatch):
    for rows, status in (([], 500), ([_case(1)], 200)):
        rc, w = _run(monkeypatch, rows, held_ids=range(99), status=status)
        assert rc == 1 and not w


def test_dry_run_writes_nothing(monkeypatch):
    rc, w = _run(monkeypatch, [_case(n) for n in range(100)], held_ids=range(99), argv=())
    assert rc == 0 and not w


def test_a_case_is_named_by_its_own_number_whatever_order_tron_gives(monkeypatch):
    rels = [{"caseId": 9, "caseNumber": "AD611"}, {"caseId": 1, "caseNumber": "R727"}]
    for order in (rels, rels[::-1]):
        monkeypatch.setattr(td.requests, "post", lambda *a, **k: _Resp([{**_case(1), "relatedCases": order}]))
        item = td.ingest_trade_defence()[0]
        assert item.title == "R727 - Product 1"
        assert "Case reference: AD611, R727" in item.body_txt
