"""The generic economy writer stores a Brussels-midnight date as the stated day (O307). It writes
17 of the 18 affected types, so dropping the call there must fail a test."""
import pathlib
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import sync_economy  # noqa: E402
from services.scrapers.economy_common import Item  # noqa: E402


class _Db:
    cur = None

    def commit(self): pass


def test_the_rows_written_carry_the_day_not_the_evening_before(monkeypatch):
    early = datetime(2026, 7, 15, 22, tzinfo=timezone.utc)          # 16 July, Brussels midnight
    item = Item(body_code="eib", item_type="project", title="A project", summary="s",
                public_url="https://example.europa.eu/p/1", body_txt="x" * 300, body_html=None,
                document_date=early)
    sent = []
    monkeypatch.setitem(sync_economy.INGESTORS, ("eib", "project"), lambda **kw: [item])
    monkeypatch.setattr(sync_economy, "execute_values", lambda cur, sql, rows, **kw: sent.extend(rows) or rows)
    monkeypatch.setattr(sync_economy, "_record_feed_reads", lambda db, rows: None)
    assert sync_economy._run_one(_Db(), "eib", "project", fetch_bodies=False, legal_limit=1) == 1
    assert [r[7] for r in sent] == [datetime(2026, 7, 16, tzinfo=timezone.utc)]
