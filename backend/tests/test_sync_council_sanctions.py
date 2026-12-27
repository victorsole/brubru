"""One writer for the sanctions regimes: Brussels days, the extra source fields, a count floor and a
removal mark (27 Dec 2026). run() itself, with the Map's answer and the database replaced."""
import hashlib
import pathlib
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import sync_council_sanctions as sync  # noqa: E402
from services.scrapers import council_sanctions as src  # noqa: E402

UTC = timezone.utc


def _regime(n):
    return {"id": n, "specification": f"Restrictive measures {n}", "amendment": 1726178400, "programme": ["AFG"],
            "adopted_by": {"data": {"title": "UN"}}, "country": {"data": {"title": "Afghanistan"}},
            "guidances": {"data": [{"title": "UN committee", "url": "https://un.org/x"}]}}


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


def _row(i, n):
    it = src.ingest_council_sanctions([_regime(n)])[0]
    return (i, it.public_url, it.title, it.summary, hashlib.md5(it.body_txt.encode()).hexdigest(),
            datetime(2024, 9, 12, 22, tzinfo=UTC), None, "sanctions_map")


@pytest.fixture
def world(monkeypatch):
    sent = []
    monkeypatch.setattr(sync.rw, "execute_values", lambda cur, sql, rows, **k: sent.append((sql.split()[0], rows)))

    def setup(regimes, rows):
        conn = _Conn(rows)
        monkeypatch.setattr(sync.rw, "connect", lambda: conn)
        monkeypatch.setattr(src, "fetch_regimes", lambda: regimes)
        return conn
    return setup, sent


def test_the_body_carries_the_day_in_brussels_and_the_new_fields():
    item = src.ingest_council_sanctions([_regime(1)])[0]
    assert item.document_date == datetime(2024, 9, 13, tzinfo=UTC)
    for line in ("Adopted by: UN", "Programme codes: AFG", "Last amended: 2024-09-13", "  - UN committee https://un.org/x"):
        assert line in item.body_txt


def test_a_stored_local_midnight_date_is_repaired_and_an_absent_regime_is_marked(world):
    setup, sent = world
    rows = [_row(n, n) for n in range(1, 47)]
    day = datetime(2024, 9, 13, tzinfo=UTC)
    rows[1:] = [r[:5] + (day,) + r[6:] for r in rows[1:]]           # only regime 1 is still a day early
    conn = setup([_regime(n) for n in range(1, 46)], rows)
    assert sync.run(apply=True) == 0
    assert [(verb, [(r[0], r[5]) for r in batch]) for verb, batch in sent] == [("UPDATE", [(1, day)])]
    assert [p[0] for s, p in conn.sql if "removed_at = now()" in s] == [[46]]


def test_a_short_list_writes_nothing(world):
    setup, sent = world
    conn = setup([_regime(n) for n in range(1, 20)], [_row(1, 1)])
    assert sync.run(apply=True) == 1
    assert not sent and not [s for s, _ in conn.sql if s.lstrip().startswith(("INSERT", "UPDATE"))]


def test_a_source_that_cannot_be_read_fails(monkeypatch):
    monkeypatch.setattr(src, "fetch_regimes", lambda: (_ for _ in ()).throw(IOError("down")))
    assert sync.run(apply=True) == 1
