"""DG COMP's case files are read whole, written only where they differ, and never half-trusted
(27 Dec 2026). These run the script's own run() on a small file, with a connection that records
what would be sent."""
import hashlib
import json
import pathlib
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import sync_competition_cases as sync  # noqa: E402
from services.scrapers.commission_competition_cases import case_item, iter_cases  # noqa: E402

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
URL = "https://digital-markets-act-cases.ec.europa.eu/cases/"


def _record(title, day="2026-11-05"):
    return {"metadata": {"caseTitle": [title], "caseLastDecisionDate": [day] if day else [],
                         "caseMemberState": ['{"code":"CountryITA","label":"Italy"}'],
                         "caseExpenditures": ['{"amount":"5","year":2025,"currency":"EUR"}'],
                         "casePressReleases": ['{"items":[{}]}']},
            "decisions": [{"metadata": {"decisionAdoptionDate": ["2026-11-05"],
                                        "decisionTypes": ['{"code":"x","label":"Opening"}']},
                           "decisionAttachments": [{"metadata": {"attachmentLink": ["https://ec.europa.eu/a.pdf"]}}]}],
            "caseAttachments": []}


def _file(tmp_path, cases):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases, indent=2), encoding="utf-8")
    return str(path)


class _Cursor:
    def __init__(self, conn): self.conn, self.rows = conn, []
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def fetchone(self): return (1,) if self.conn.has_column else None
    def fetchall(self): return self.conn.rows
    def execute(self, sql, params=None): self.conn.sql.append((sql, params))


class _Conn:
    def __init__(self, rows, has_column=True): self.rows, self.has_column, self.sql, self.commits = rows, has_column, [], 0
    def cursor(self): return _Cursor(self)
    def commit(self): self.commits += 1
    def rollback(self): pass


def _stored(i, number, record, when=None, removed=None):
    it = case_item(number, record, "dma_case", NOW)
    return (i, URL + number, it.title, it.summary, hashlib.md5(it.body_txt.encode()).hexdigest(),
            when or it.document_date, removed)


@pytest.fixture
def world(monkeypatch):
    """41 cases in the file (the DMA floor is 40) and a recorder for execute_values."""
    cases = {f"DMA.{n}": _record(f"Case {n}") for n in range(100, 141)}
    sent = []
    monkeypatch.setattr(sync.rw, "execute_values", lambda cur, sql, rows, **k: sent.append((sql.split()[0], rows)))
    def connect(conn):
        monkeypatch.setattr(sync.rw, "connect", lambda: conn)
        return conn
    return cases, sent, connect


def _writes(conn):
    return [(s, p) for s, p in conn.sql if s.lstrip().split()[0] in ("UPDATE", "INSERT", "DELETE")]


def test_the_item_says_what_the_record_says_and_dates_are_the_stated_day():
    it = case_item("DMA.100", _record("A  case\r\n title"), "dma_case", NOW)
    assert it.title == "DMA.100 - A case title"
    assert it.document_date == datetime(2026, 11, 5, tzinfo=timezone.utc)
    for line in ("Member State: Italy", "Expenditure: 2025: 5 EUR", "Last decision: 2026-11-05",
                 "2026-11-05 | Opening | https://ec.europa.eu/a.pdf"):
        assert line in it.body_txt
    assert "Press releases" not in it.body_txt          # an empty items list is nothing


def test_a_file_that_ends_early_is_an_error_not_a_short_register(tmp_path):
    path = _file(tmp_path, {"DMA.1": _record("x"), "DMA.2": _record("y")})
    text = pathlib.Path(path).read_text()
    pathlib.Path(path).write_text(text[: text.rindex('"DMA.2"') + 60])
    with pytest.raises(ValueError):
        list(iter_cases(path))


def test_dry_run_writes_nothing(tmp_path, world):
    cases, sent, connect = world
    conn = connect(_Conn([], has_column=False))
    assert sync.run("dma_case", apply=False, source_file=_file(tmp_path, cases)) == 0
    assert not sent and not _writes(conn) and conn.commits == 0


def test_apply_writes_only_what_differs_and_repairs_a_date_a_day_early(tmp_path, world):
    cases, sent, connect = world
    old_form = datetime(2026, 11, 4, 23, 0, tzinfo=timezone.utc)        # 5 November, Brussels midnight
    rows = [_stored(n, f"DMA.{n}", cases[f"DMA.{n}"], when=old_form) for n in range(100, 141)]
    rows[0] = rows[0][:2] + ("DMA.100 - An older title",) + rows[0][3:]
    day = datetime(2026, 11, 5, tzinfo=timezone.utc)
    rows[2:] = [r[:5] + (day,) + r[6:] for r in rows[2:]]                # already right
    conn = connect(_Conn(rows))
    assert sync.run("dma_case", apply=True, source_file=_file(tmp_path, cases)) == 0
    assert [(verb, len(r)) for verb, r in sent] == [("UPDATE", 2)]      # one title, one early date
    assert {row[0]: row[5] for row in sent[0][1]} == {100: day, 101: day}
    assert not [s for s, _ in _writes(conn) if "removed_at" in s]


def test_a_case_that_left_the_file_is_marked_and_one_that_returns_is_unmarked(tmp_path, world):
    cases, sent, connect = world
    rows = [_stored(n, f"DMA.{n}", cases[f"DMA.{n}"]) for n in range(100, 141)]
    rows[1] = rows[1][:6] + (NOW,)                                        # was removed, is back
    rows.append(_stored(999, "DMA.999", _record("gone")))
    conn = connect(_Conn(rows))
    assert sync.run("dma_case", apply=True, source_file=_file(tmp_path, cases)) == 0
    marks = {s.split("SET ")[1][:18]: p[0] for s, p in _writes(conn) if "removed_at" in s}
    assert marks == {"removed_at = NULL ": [101], "removed_at = now()": [999]}


def test_over_five_per_cent_missing_marks_nothing_and_fails(tmp_path, world):
    cases, sent, connect = world
    rows = [_stored(n, f"DMA.{n}", _record(f"Case {n}")) for n in range(100, 145)]   # 4 of 45 gone
    conn = connect(_Conn(rows))
    assert sync.run("dma_case", apply=True, source_file=_file(tmp_path, cases)) == 1
    assert not [s for s, _ in _writes(conn) if "removed_at = now()" in s]


def test_a_file_under_the_floor_writes_nothing(tmp_path, world):
    cases, sent, connect = world
    conn = connect(_Conn([]))
    assert sync.run("dma_case", apply=True, source_file=_file(tmp_path, dict(list(cases.items())[:39]))) == 1
    assert not sent and not _writes(conn)


def test_apply_refuses_before_the_migration(tmp_path, world):
    cases, sent, connect = world
    conn = connect(_Conn([], has_column=False))
    assert sync.run("dma_case", apply=True, source_file=_file(tmp_path, cases)) == 1
    assert not sent and not _writes(conn)


def _state_aid(monkeypatch, cases):
    """41 state-aid cases in the file and one stored case that is not (the floor lowered to 40)."""
    monkeypatch.setitem(sync.REGISTERS["state_aid_case"], "floor", 40)
    rows = []
    for n, (number, record) in enumerate(cases.items()):
        it = case_item(number, record, "state_aid_case", NOW)
        rows.append((n, it.public_url, it.title, it.summary, hashlib.md5(it.body_txt.encode()).hexdigest(),
                     it.document_date, None))
    gone = case_item("SA.999", _record("gone"), "state_aid_case", NOW)
    rows.append((999, gone.public_url, gone.title, gone.summary, "x", gone.document_date, None))
    return rows


@pytest.mark.parametrize("mark,marked", [(None, False), (False, False), (True, True)])
def test_state_aid_marks_only_when_told_to(tmp_path, world, monkeypatch, mark, marked):
    _, _, connect = world
    cases = {f"SA.{n}": _record(f"Case {n}") for n in range(100, 141)}
    conn = connect(_Conn(_state_aid(monkeypatch, cases)))
    assert sync.run("state_aid_case", apply=True, source_file=_file(tmp_path, cases), mark=mark) == 0
    assert bool([s for s, _ in _writes(conn) if "removed_at = now()" in s]) is marked


def test_no_room_for_the_file_fails_before_anything_is_written(world, monkeypatch, capsys):
    _, sent, connect = world
    conn = connect(_Conn([]))

    class _Response:
        headers = {"Content-Length": "1000"}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self): pass
        def iter_content(self, size): raise AssertionError("nothing may be written to a full disk")

    monkeypatch.setattr(sync.requests, "get", lambda *a, **k: _Response())
    monkeypatch.setattr(sync.shutil, "disk_usage", lambda folder: type("U", (), {"free": 1999})())
    assert sync.run("state_aid_case", apply=True) == 1
    assert "1,999 bytes free" in capsys.readouterr().out and not sent and not conn.sql


def test_a_row_another_job_writes_is_never_marked_removed():
    from services.sync import register_writer
    row = lambda i, kind: {"id": i, "public_url": f"u{i}", "removed_at": None, "source_kind": kind}
    held = {r["public_url"]: r for r in (row(1, "ep_od_dci"), row(2, "ep_dpi_pdf"), row(3, "html"), row(4, None))}
    assert [r["id"] for r in register_writer.plan([], held)["missing"]] == [3, 4]
