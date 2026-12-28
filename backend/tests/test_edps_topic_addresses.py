"""EDPS moved its pages: the reader asks the new addresses, and the repair script moves the stored
rows to the same ones, keeping their ids (28 Dec 2026)."""
from scripts import fix_edps_rows_r3 as fix
from services.scrapers.economy_edps import _BASE, _TOPIC_PATHS


def test_the_reader_and_the_repair_agree_on_every_moved_page():
    asked = {_BASE + p for p in _TOPIC_PATHS}
    assert len(asked) == len(_TOPIC_PATHS) == 15
    for old, new in fix.MOVED.values():
        assert new in asked and old not in asked
    assert not asked & set(fix.GONE.values())


class _DB:
    def __init__(self, rows):
        self.rows, self.writes, self.committed = rows, [], False

    def execute(self, statement, params=None):
        sql = str(statement)
        value = None
        if sql.startswith("SELECT title") or sql.startswith("SELECT public_url"):
            value = self.rows.get(params["i"])
        elif sql.startswith("SELECT 1 FROM economy_items WHERE body_code = 'edps' AND public_url"):
            value = 1 if params["u"] in self.rows.values() else None
        elif sql.startswith("SELECT 1 FROM economy_items WHERE id"):
            assert "removed_at IS NULL" in sql       # a page already marked is not marked again
            value = 1 if self.rows.get(params["i"]) == params["u"] else None
        elif sql.startswith("UPDATE"):
            self.writes.append((sql, params))
        return type("R", (), {"scalar": lambda _: value})()

    def commit(self):
        self.committed = True

    def close(self):
        pass


def _rows():
    rows = {i: old for i, (_, old, _new) in fix.FIXES.items()}
    rows.update(fix.GONE)
    return rows


def test_nothing_is_written_without_apply(monkeypatch, capsys):
    db = _DB(_rows())
    monkeypatch.setattr(fix, "SessionLocal", lambda: db)
    assert fix.main([]) == 0 and not db.writes and not db.committed
    assert "18 row(s) would change" in capsys.readouterr().out


def test_apply_keeps_the_ids_and_marks_only_the_dead_pages_removed(monkeypatch):
    db = _DB(_rows())
    monkeypatch.setattr(fix, "SessionLocal", lambda: db)
    assert fix.main(["--apply"]) == 0 and db.committed
    removed = {p["i"] for sql, p in db.writes if "removed_at = now()" in sql}
    assert removed == set(fix.GONE) and len(db.writes) == 18
    moved = [(sql, p) for sql, p in db.writes if "guid" in sql]
    assert len(moved) == 15 and all("updated_at = now()" in sql for sql, _ in db.writes)


def test_a_row_already_repaired_or_a_taken_address_is_left(monkeypatch):
    first = next(iter(fix.MOVED))
    rows = {first: fix.MOVED[first][0], 1: fix.MOVED[first][1]}
    db = _DB(rows)
    monkeypatch.setattr(fix, "SessionLocal", lambda: db)
    assert fix.main(["--apply"]) == 1 and not db.writes
