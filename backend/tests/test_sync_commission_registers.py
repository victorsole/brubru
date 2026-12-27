"""The expert groups and comitology registers: one writer, full records in turn, a closed group or an
abolished committee is served as such, and only a record the register no longer serves is removed
(27 Dec 2026). These run the script's own run() with the register's answers and the database replaced."""
import hashlib
import pathlib
import sys
from datetime import date, datetime, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import sync_commission_registers as sync  # noqa: E402
from services.scrapers import commission_registers as reg  # noqa: E402

TODAY = date(2026, 12, 27)
CM = reg.Committees()
EG = reg.ExpertGroups()


class _Cursor:
    def __init__(self, conn): self.conn = conn
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def fetchone(self): return (1,)
    def fetchall(self): return self.conn.rows
    def execute(self, sql, params=None): self.conn.sql.append((sql, params))


class _Conn:
    def __init__(self, rows): self.rows, self.sql = rows, []
    def cursor(self): return _Cursor(self)
    def commit(self): pass
    def rollback(self): pass
    def close(self): pass


def _stored(i, register, key, summary, body="old", kind=None, title=None, removed=None):
    return (i, register.url(key), title or f"Committee {key}", summary, hashlib.md5(body.encode()).hexdigest(),
            None, removed, kind or register.list_kind)


def _committee(code, since=None):
    return {"committeeCode": code, "committeeTitle": f"Committee {code}", "dgCode": "HOME", "dgTitle": "Home",
            "abolishedSince": since, "status": CM._status(since)}


@pytest.fixture
def world(monkeypatch):
    sent = []
    monkeypatch.setattr(sync.rw, "execute_values", lambda cur, sql, rows, **k: sent.append((sql.split()[0], rows)))
    monkeypatch.setattr(reg.Committees, "floor", 3)

    def setup(listing, rows, records):
        conn = _Conn(rows)
        monkeypatch.setattr(sync.rw, "connect", lambda: conn)
        monkeypatch.setattr(reg.Committees, "listing", lambda self: listing)
        asked = []

        def record(self, key):
            asked.append(key)
            return records.get(key)
        monkeypatch.setattr(reg.Committees, "record", record)
        return conn, asked
    return setup, sent


def _marks(conn):
    return [p[0] for s, p in conn.sql if "removed_at = now()" in s]


def test_an_abolished_day_is_the_brussels_day_and_closed_is_a_status():
    assert CM._status("2020-12-30T23:00:00.000+00:00") == "Abolished since 2020-12-31"
    item = EG.from_record("7", {"id": 7, "codeGroup": "E007  ", "name": "A group", "leadDg": "DG X",
                                "type": "SUBGROUP", "status": "Closed"},
                          {"status": {"label": "Closed"}, "publicationDate": "01/12/2020", "mission": "To  advise."})
    assert item.summary == "E007 | DG X | Subgroup | Closed"
    assert "Status: Closed" in item.body_txt and "Mission: To advise." in item.body_txt
    assert item.document_date == datetime(2020, 12, 1, tzinfo=timezone.utc)


def test_records_are_asked_for_new_then_changed_status_then_never_read(world):
    listing = {c: _committee(c) for c in ("C1", "C2", "C3", "C4")}
    listing["C2"] = _committee("C2", "2026-04-02T22:00:00.000+00:00")
    held = {r[1]: {"summary": r[3], "source_kind": r[7]} for r in (
        _stored(2, CM, "C2", "C2 | Home | Active", kind=CM.detail_kind),
        _stored(3, CM, "C3", "C3 | Home | Active"),
        _stored(4, CM, "C4", "C4 | Home | Active", kind=CM.detail_kind))}
    assert sync.queue(CM, listing, held, TODAY, 3) == ["C1", "C2", "C3"]


def test_a_status_change_without_its_record_leaves_the_row_alone(world):
    setup, sent = world
    listing = {c: _committee(c) for c in ("C1", "C2", "C3")}
    listing["C3"] = _committee("C3", "2026-04-02T22:00:00.000+00:00")
    rows = [_stored(n, CM, f"C{n}", f"C{n} | Home | Active", kind=CM.detail_kind) for n in (1, 2, 3)]
    conn, asked = setup(listing, rows, {})
    assert sync.run("comitology", apply=True, budget=0, today=TODAY) == 0
    assert asked == [] and not sent and not _marks(conn)


def test_only_a_record_the_register_no_longer_serves_is_removed(world):
    setup, sent = world
    listing = {f"C{n}": _committee(f"C{n}") for n in range(1, 61)}
    rows = [_stored(n, CM, f"C{n}", f"C{n} | Home | Active", kind=CM.detail_kind) for n in range(1, 63)]
    conn, asked = setup(listing, rows, {"C62": {"abolishedSince": None}})       # 61 is gone, 62 still answers
    assert sync.run("comitology", apply=True, budget=0, today=TODAY) == 0
    assert asked == ["C61", "C62"] and _marks(conn) == [[61]]


def test_records_that_cannot_be_read_stop_the_run(world):
    setup, sent = world
    listing = {f"C{n}": _committee(f"C{n}") for n in range(1, 4)}
    conn, _ = setup(listing, [], {})
    assert sync.run("comitology", apply=True, today=TODAY) == 1
    assert not sent


def test_a_list_under_the_floor_writes_nothing(world):
    setup, sent = world
    conn, _ = setup({"C1": _committee("C1")}, [], {"C1": {}})
    assert sync.run("comitology", apply=True, today=TODAY) == 1
    assert not sent and not _marks(conn)


def test_dry_run_writes_nothing(world):
    setup, sent = world
    listing = {f"C{n}": _committee(f"C{n}") for n in range(1, 4)}
    conn, _ = setup(listing, [], {f"C{n}": {"abolishedSince": None} for n in range(1, 4)})
    assert sync.run("comitology", apply=False, today=TODAY) == 0
    assert not sent and not [s for s, _ in conn.sql if s.lstrip().startswith(("INSERT", "UPDATE"))]


def test_a_status_filter_that_no_longer_filters_is_an_error(monkeypatch):
    groups = [{"id": n} for n in range(3)]
    monkeypatch.setattr(reg, "_search", lambda *a: (groups, 3))
    with pytest.raises(ValueError):
        EG.listing()
