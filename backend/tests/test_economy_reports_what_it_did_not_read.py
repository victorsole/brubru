"""An economy run says what it did not read.

Until 27 Dec 2026 an exception in one resource printed a line and the run was recorded `success`:
the EEA's tender list had not been read since 5 December (a moved EEA page took the portal's
notices with it), and Funding & Tenders reads had failed for days."""
import importlib
import sys
from datetime import datetime, timezone
from pathlib import Path


BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from services.scrapers import economy_common as ec  # noqa: E402

se = importlib.import_module("sync_economy")


class _Db:
    def __init__(self, held=0, **kw):
        self.held, self.cur = held, self

    def execute(self, *a, **k):
        pass

    def fetchall(self):
        return [(f"u{i}",) for i in range(self.held)]

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def _main(monkeypatch, capsys, argv, ingestors, held=0):
    monkeypatch.setattr(se, "_FAILED", [])
    monkeypatch.setattr(se, "_BLOCKED", [])
    ec.take_partial_reads()
    monkeypatch.setattr(se, "ChunkedDb", lambda **kw: _Db(held=held))
    for key, fn in ingestors.items():
        monkeypatch.setitem(se.INGESTORS, key, fn)
    monkeypatch.setattr(se, "_refuse_undated_new_news", lambda by_url: None)
    monkeypatch.setattr(se, "_repoint_by_reference", lambda db, items: None)
    monkeypatch.setattr(se, "_drop_references_held_elsewhere", lambda db, items: None)
    monkeypatch.setattr(sys, "argv", argv)
    try:
        se.main()
    except SystemExit as stop:
        assert not stop.code
    return capsys.readouterr().out


def _boom(fetch_bodies=True, **_):
    raise RuntimeError("SEDIA page 1 for eea could not be read")


def test_a_resource_that_raises_makes_the_run_degraded(monkeypatch, capsys):
    out = _main(monkeypatch, capsys, ["x", "--body", "eea", "--type", "tender", "--no-bodies"],
                {("eea", "tender"): _boom})
    assert "[SYNC_STATUS] degraded: not read in full (eea/tender: RuntimeError: SEDIA page 1" in out


def test_a_tender_list_that_lists_nothing_while_rows_are_held_is_degraded(monkeypatch, capsys):
    out = _main(monkeypatch, capsys, ["x", "--body", "euaa", "--type", "eoi_call", "--no-bodies"],
                {("euaa", "eoi_call"): lambda fetch_bodies=True, **_: []}, held=3)
    assert "[SYNC_STATUS] degraded: not read in full (euaa/eoi_call: listed nothing, 3 item(s) held)" in out


def test_an_empty_list_with_nothing_held_is_not_a_fault(monkeypatch, capsys):
    out = _main(monkeypatch, capsys, ["x", "--body", "euaa", "--type", "eoi_call", "--no-bodies"],
                {("euaa", "eoi_call"): lambda fetch_bodies=True, **_: []}, held=0)
    assert "[SYNC_STATUS]" not in out


def test_what_retention_deleted_is_not_written_again(monkeypatch, capsys):
    written = []
    monkeypatch.setattr(se, "execute_values", lambda cur, sql, chunk, **kw: written.extend(chunk) or chunk)

    def listing(fetch_bodies=True, **_):
        def item(url, day, deadline=None):
            return ec.Item(body_code="eea", item_type="tender", title=url, public_url=url, summary="",
                           body_txt="x", body_html="<p>x</p>", document_date=day, creation_date=day,
                           source_kind="t", guid=url, extras={"deadline": deadline})
        old = datetime(2016, 5, 1, tzinfo=timezone.utc)
        return [item("u9", old, old), item("u0", old, old), item("new", datetime(2026, 1, 1, tzinfo=timezone.utc)),
                item("standing", old, datetime(2030, 1, 1, tzinfo=timezone.utc))]
    out = _main(monkeypatch, capsys, ["x", "--body", "eea", "--type", "tender", "--no-bodies"],
                {("eea", "tender"): listing}, held=1)   # "u0" is still held
    assert sorted(r[4] for r in written if len(r) > 4) == ["new", "standing", "u0"]
    assert "1 item(s) from before 2019 not written again" in out
