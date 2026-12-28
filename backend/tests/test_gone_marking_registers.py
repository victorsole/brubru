"""EMA plans and procedures and the EBA register: what the source dropped is marked (A3 round 3)."""
from datetime import datetime, timezone

import pytest

from scripts import sync_gone_marking_registers as job
from services.scrapers.economy_common import Item, SourceBlocked

_DAY = datetime(2020, 1, 2, tzinfo=timezone.utc)


def _item(n):
    return Item(body_code="ema", item_type="paediatric_plan", title=f"T{n}", public_url=f"u{n}",
                document_date=_DAY, creation_date=_DAY, source_kind="dataset", guid=f"u{n}")


class _Conn:
    def __init__(self):
        self.readonly = False

    def set_session(self, readonly):
        self.readonly = readonly


def _setup(monkeypatch, listed, held, reader=None):
    conn, written = _Conn(), []
    rows = {f"u{n}": {"id": n, "public_url": f"u{n}", "title": f"T{n}", "summary": None, "body_md5": "",
                      "document_date": _DAY, "removed_at": None, "source_kind": "dataset"} for n in range(held)}
    monkeypatch.setitem(job.REGISTERS, "ema_paediatric_plan",
                        ("ema", "paediatric_plan", reader or (lambda: [_item(n) for n in range(listed)]), 50))
    monkeypatch.setattr(job.rw, "connect", lambda: conn)
    monkeypatch.setattr(job.rw, "read_held", lambda *a: (rows, True))
    monkeypatch.setattr(job.rw, "backup", lambda *a: None)
    monkeypatch.setattr(job.rw, "write", lambda c, b, t, result, mark: written.append((len(result["missing"]), mark)))
    return conn, written


def _run(*args):
    return job.main(["--type", "ema_paediatric_plan", *args])


def test_a_dry_run_writes_nothing_and_opens_read_only(monkeypatch):
    conn, written = _setup(monkeypatch, 99, 100)
    assert _run() == 0 and written == [] and conn.readonly is True


@pytest.mark.parametrize("listed, args, expected", [
    (96, [], (4, True)),                                # under 5%: marked
    (90, [], (10, False)),                              # over: written, nothing marked
    (90, ["--confirm-removed", "10"], (10, True)),      # the exact number, confirmed
])
def test_what_is_marked(monkeypatch, capsys, listed, args, expected):
    conn, written = _setup(monkeypatch, listed, 100)
    assert _run("--apply", *args) == 0 and written == [expected] and conn.readonly is False
    assert ("[SYNC_STATUS] degraded:" in capsys.readouterr().out) is (expected == (10, False))


@pytest.mark.parametrize("args", [["--confirm-removed", "9"], ["--confirm-removed", "11"]])
def test_another_number_writes_nothing(monkeypatch, args):
    _, written = _setup(monkeypatch, 90, 100)
    assert _run("--apply", *args) == 1 and written == []


def test_a_short_list_writes_nothing(monkeypatch):
    _, written = _setup(monkeypatch, 40, 100)
    assert _run("--apply", "--confirm-removed", "60") == 1 and written == []


@pytest.mark.parametrize("error, code, line", [(SourceBlocked("x"), 0, "[SYNC_STATUS] degraded:"),
                                               (RuntimeError("x"), 1, "[ERROR]")])
def test_an_unread_source_writes_nothing(monkeypatch, capsys, error, code, line):
    def reader():
        raise error

    _, written = _setup(monkeypatch, 0, 100, reader=reader)
    assert _run("--apply") == code and written == []
    assert line in capsys.readouterr().out
