"""27 EU-OSHA news pages redirect to the listing (29 Dec 2026). Only those ids are marked, and only
when the number confirmed is the number to mark."""
from scripts import mark_gone_eu_osha_news as m


class Db:
    def __init__(self, marked=()):
        self.marked, self.writes, self.sql, self.committed = set(marked), [], [], False

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.sql.append(sql)
        if sql.startswith("UPDATE"):
            self.writes.append(params["i"])
        held = sql.startswith("SELECT") and params["i"] not in self.marked
        return type("R", (), {"scalar": lambda s: 1 if held else None})()

    def commit(self):
        self.committed = True

    def close(self):
        pass


def _run(db, *args):
    return m.main(list(args), session=lambda: db)


def test_the_list_is_27_distinct_rows():
    assert len(m.GONE) == 27 == len({i for i, _ in m.GONE}) == len({s for _, s in m.GONE})


def test_the_dry_run_reads_only():
    db = Db()
    assert _run(db) == 0
    assert db.sql[0] == "SET TRANSACTION READ ONLY" and not db.writes and not db.committed


def test_apply_marks_exactly_the_confirmed_rows():
    db = Db(marked=[m.GONE[0][0]])
    assert _run(db, "--apply", "--confirm-removed", "26") == 0
    assert db.writes == [i for i, _ in m.GONE[1:]] and db.committed


def test_a_wrong_or_missing_number_writes_nothing():
    for args in (["--apply"], ["--apply", "--confirm-removed", "70"]):
        db = Db()
        assert _run(db, *args) == 1
        assert not db.writes and not db.committed
