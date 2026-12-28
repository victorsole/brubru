"""The AMLA repair writes only when both rows are there and the old address still redirects to the new."""
from types import SimpleNamespace

import pytest

from scripts import repair_amla_renamed_consultation as job

NEW = "https://www.amla.europa.eu/new_en"


class _Conn:
    def __init__(self, rows):
        self.rows, self.sql, self.committed = rows, [], False

    def cursor(self):
        conn = self

        class _Cur:
            def execute(self, sql, params=None):
                conn.sql.append(sql)

            def fetchall(self):
                return conn.rows

        return _Cur()

    def commit(self):
        self.committed = True

    def rollback(self):
        pass


ROWS = [(job.OLD_ID, "https://www.amla.europa.eu/old_en"), (job.NEW_ID, NEW)]


def _head(status, location):
    return lambda *a, **k: SimpleNamespace(status_code=status, headers={"location": location})


@pytest.mark.parametrize("rows,status,location,args,code,writes", [
    (ROWS, 301, NEW, ["--apply"], 0, True),
    (ROWS, 301, NEW, [], 0, False),
    (ROWS, 200, None, ["--apply"], 1, False),
    (ROWS, 301, "https://www.amla.europa.eu/other_en", ["--apply"], 1, False),
    (ROWS[:1], 301, NEW, ["--apply"], 1, False),
])
def test_it_writes_only_on_a_proven_rename(rows, status, location, args, code, writes):
    conn = _Conn(rows)
    assert job.main(args, conn=conn, head=_head(status, location)) == code
    assert conn.committed is writes and any("UPDATE" in s for s in conn.sql) is writes
    if writes:
        assert any("updated_at = NOW()" in s for s in conn.sql)
    if not args:
        assert conn.sql[0] == "SET TRANSACTION READ ONLY"
