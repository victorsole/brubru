"""O307: a stated day never reaches economy_items as Brussels midnight, and the repair backs the rows
up, repairs only exact Brussels midnights and is a dry run unless told (27 Dec 2026)."""
import pathlib
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import repair_economy_document_dates as repair  # noqa: E402
from services.scrapers.economy_common import brussels_day  # noqa: E402

UTC = timezone.utc


def test_only_a_brussels_midnight_becomes_the_day():
    day = datetime(2026, 7, 16, tzinfo=UTC)
    assert brussels_day(datetime(2026, 7, 15, 22, tzinfo=UTC)) == day
    assert brussels_day(datetime(2026, 7, 16, tzinfo=ZoneInfo("Europe/Brussels"))) == day
    assert brussels_day(datetime(2026, 1, 15, 23, tzinfo=UTC)) == datetime(2026, 1, 16, tzinfo=UTC)
    for kept in (day, datetime(2026, 1, 15, 22, tzinfo=UTC), datetime(2026, 7, 15, 22, 30, tzinfo=UTC), None):
        assert brussels_day(kept) == kept


class _Cursor:
    rowcount = 1

    def __init__(self, conn): self.conn = conn
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, sql, params=None): self.conn.sql.append(sql)
    def fetchone(self): return (10, 1)

    def fetchall(self):
        return [(7, datetime(2026, 7, 15, 22, tzinfo=UTC), datetime(2026, 7, 16).date())] \
            if "LIMIT 5" in self.conn.sql[-1] else [(7, datetime(2026, 7, 15, 22, tzinfo=UTC))]


class _Conn:
    def __init__(self): self.sql, self.readonly, self.commits = [], False, 0
    def cursor(self): return _Cursor(self)
    def set_session(self, readonly=False): self.readonly = readonly
    def commit(self): self.commits += 1
    def rollback(self): pass


def _run(monkeypatch, *args):
    conn = _Conn()
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@127.0.0.1:1/x")
    monkeypatch.setattr(repair.psycopg2, "connect", lambda url: conn)
    return repair.main(["--body", "commission", "--type", "state_aid_case", *args]), conn


def test_the_dry_run_is_read_only_and_apply_backs_up_first(monkeypatch, capsys):
    code, conn = _run(monkeypatch)
    assert code == 0 and conn.readonly and not [s for s in conn.sql if s.startswith("UPDATE")]
    code, conn = _run(monkeypatch, "--apply")
    out = capsys.readouterr().out
    assert code == 0 and conn.commits == 1 and "backup of 1 stored dates" in out
    update = next(s for s in conn.sql if s.startswith("UPDATE"))
    assert "fetched_at = now()" in update and "Europe/Brussels" in update
