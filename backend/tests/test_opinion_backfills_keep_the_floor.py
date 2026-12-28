"""The EESC and CoR backfills never write an opinion the retention rules would delete (28 Dec 2026):
each night they re-inserted thousands of pre-2019 rows, with new ids, that the daily purge had removed."""
import importlib
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from services import retention  # noqa: E402

BODIES = {"eesc": "AE", "cor": "AR"}
DATES = ["2026-03-01", "2019-01-01", "2018-12-31", "2004-05-06", "1001-01-01", ""]


def _universe(code):
    return [{"celex": f"52000{code}{n:04d}", "work_uri": "u", "title": "Opinion", "date": d, "resource_type_uri": ""}
            for n, d in enumerate(DATES)]


class _Cursor:
    def __init__(self):
        self.written, self.rowcount, self.held = [], 1, []

    def execute(self, sql, params=None):
        if params:
            self.written.append(params)

    def fetchall(self):
        return [(celex,) for celex in self.held]

    def close(self):
        pass


class _Conn:
    def __init__(self):
        self.cur, self.readonly = _Cursor(), False

    def cursor(self):
        return self.cur

    def set_session(self, readonly):
        self.readonly = readonly

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@pytest.fixture(params=list(BODIES))
def script(request, monkeypatch):
    mod = importlib.import_module(f"scripts.backfill_eu_{request.param}")
    conn = _Conn()
    monkeypatch.setattr(mod, "fetch_universe", lambda: _universe(BODIES[request.param]))
    monkeypatch.setattr(mod, "fetch_eurovoc_map", lambda: {})
    monkeypatch.setattr(mod, "fetch_langs_map", lambda: {})
    monkeypatch.setattr(mod, "_open_db", lambda: conn)
    return mod, conn, request.param


def test_only_opinions_dated_from_the_floor_are_written(script, monkeypatch):
    mod, conn, _ = script
    monkeypatch.setattr(sys, "argv", ["x", "--apply"])
    mod.main()
    assert [p["document_date"] for p in conn.cur.written] == ["2026-03-01", "2019-01-01"]


def test_the_dry_run_counts_the_older_opinions_on_cellars_whole_list(script, monkeypatch, capsys):
    mod, conn, body = script
    conn.cur.held = [_universe(BODIES[body])[3]["celex"]]      # one of the two older ones is still held
    monkeypatch.setattr(sys, "argv", ["x"])
    mod.main()
    out = capsys.readouterr().out
    assert "would write 2 opinions dated 2019-01-01 or later (2 new), held 1" in out
    assert "left out 2 dated before 2019-01-01 (1 of them not held) and 2 undated" in out
    assert conn.readonly and not conn.cur.written


def test_the_floor_is_the_retention_rules_own(script):
    mod, _, body = script
    assert (mod.FLOOR, mod.EARLIEST) == (retention.FLOOR, retention.EARLIEST)
    source = pathlib.Path(mod.__file__).read_text()
    assert "2019-01-01" not in source and "1950-01-01" not in source
    rule = next(r for r in retention.RULES if r.table == f"eu_{body}_opinions")
    assert f"< DATE '{mod.FLOOR}'" in rule.where


def test_nothing_on_or_after_the_floor_is_an_error_not_a_quiet_run(script, monkeypatch):
    mod, conn, _ = script
    monkeypatch.setattr(mod, "fetch_universe", lambda: [{"celex": "x", "date": "2001-01-01"}])
    monkeypatch.setattr(sys, "argv", ["x", "--apply"])
    with pytest.raises(SystemExit) as stop:
        mod.main()
    assert stop.value.code == 1 and not conn.cur.written
