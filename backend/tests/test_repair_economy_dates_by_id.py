"""A type too large to count in one query (esma/financial_instrument) is read and repaired by id ranges."""
import datetime as dt

import psycopg2

from scripts import repair_economy_document_dates as r

UTC = dt.timezone.utc


class Conn:
    """ids 1..120,000; rows 7 and 110,000 are day-early."""

    def __init__(self):
        self.updated, self.result, self.ranges = [], [], []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def set_session(self, **kw):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass

    def execute(self, sql, params=None):
        self.result = []
        if sql.startswith("SELECT count(*)") or sql.startswith("SELECT id, document_date FROM"):
            raise psycopg2.errors.QueryCanceled("statement timeout")
        if sql.startswith("SELECT min(id)"):
            self.result = [(1, 120_000)]
        elif "WHERE id >= %s" in sql:
            lo, hi = params[0], params[1]
            self.ranges.append((lo, hi))
            held = {3: False, 7: True, 110_000: True}
            self.result = [(i, dt.datetime(2026, 11, 4, 23, tzinfo=UTC), dt.date(2026, 11, 5), s)
                           for i, s in held.items() if lo <= i < hi]
        elif sql.startswith("UPDATE"):
            self.updated += params[0]
            self.rowcount = len(params[0])

    def fetchone(self):
        return self.result[0]

    def fetchall(self):
        return self.result


def run(monkeypatch, *args):
    conn = Conn()
    monkeypatch.setenv("DATABASE_URL", "postgresql://x/y")
    monkeypatch.setattr(r.psycopg2, "connect", lambda *_a, **_k: conn)
    code = r.main(["--body", "esma", "--type", "financial_instrument", *args])
    return code, conn


def test_the_dry_run_counts_every_range_and_writes_nothing(monkeypatch, capsys):
    code, conn = run(monkeypatch)
    assert code == 0 and conn.updated == []
    assert conn.ranges == [(1, 50_001), (50_001, 100_001), (100_001, 150_001)]
    assert "esma/financial_instrument: 2 of 3" in capsys.readouterr().out


def test_apply_repairs_exactly_the_rows_found_without_the_whole_type_query(monkeypatch):
    code, conn = run(monkeypatch, "--apply")
    assert code == 0 and conn.updated == [7, 110_000]
