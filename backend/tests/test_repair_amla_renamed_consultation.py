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
            rowcount = 0

            def execute(self, sql, params=None):
                conn.sql.append(sql)
                self.rowcount = 1 if "UPDATE" in sql else -1

            def fetchall(self):
                return conn.rows

        return _Cur()

    def commit(self):
        self.committed = True

    def rollback(self):
        pass


ROWS = [(i, f"https://www.amla.europa.eu/{i}_en") for old, new, _ in job.PAIRS for i in (old, new)]
URL = dict(ROWS)
TARGET = {URL[old]: URL[new] for old, new, _ in job.PAIRS}


def _head(status=301, where=lambda url: TARGET[url].replace("https://www.amla.europa.eu", "")):
    """AMLA answers with a path, not an absolute address."""
    return lambda url, **k: SimpleNamespace(status_code=status,
                                            headers={"location": where(url)} if status == 301 else {})


@pytest.mark.parametrize("rows,head,args,code,writes", [
    (ROWS, _head(), ["--apply"], 0, True),
    (ROWS, _head(), [], 0, False),
    (ROWS, _head(200), ["--apply"], 1, False),
    (ROWS, _head(where=lambda url: "/other_en"), ["--apply"], 1, False),
    (ROWS[:1], _head(), ["--apply"], 1, False),
])
def test_it_writes_only_on_proven_renames(rows, head, args, code, writes):
    conn = _Conn(rows)
    assert job.main(args, conn=conn, head=head) == code
    assert conn.committed is writes
    assert sum("UPDATE" in s for s in conn.sql) == (len(job.PAIRS) if writes else 0)
    if writes:
        assert all("updated_at = NOW()" in s for s in conn.sql if "UPDATE" in s)
    if not args:
        assert conn.sql[0] == "SET TRANSACTION READ ONLY"


def test_it_reports_the_rows_it_changed(capsys):
    assert job.main(["--apply"], conn=_Conn(ROWS), head=_head()) == 0
    assert f"{len(job.PAIRS)} row(s) changed" in capsys.readouterr().out
