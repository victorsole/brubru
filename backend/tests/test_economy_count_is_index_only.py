"""B170: an economy list's exact `total` must be answerable from migration 401's index."""
import re
from pathlib import Path

import pytest

from api.v2 import economy_endpoints as ee

_SQL = (Path(__file__).resolve().parents[1] / "migrations" / "401_economy_items_live_slice_index.sql").read_text()
_INDEX = " ".join(line for line in _SQL.splitlines() if not line.startswith("--"))


class _Result:
    def scalar(self):
        return 0

    def fetchall(self):
        return []


class _Db:
    def __init__(self):
        self.sql = []

    def execute(self, stmt, params=None):
        self.sql.append(str(stmt))
        return _Result()


def _count_sql(monkeypatch, **kw):
    from api.v2 import _removed_column as rc
    monkeypatch.setattr(rc, "has_removed_at", lambda db: True)
    monkeypatch.setattr(rc, "has_superseded_by", lambda db: True)
    db = _Db()
    args = dict(q=None, since=None, until=None, order="recent", page=1, limit=2)
    args.update(kw)
    ee._list_items(db, "esma", "financial_instrument", **args)
    return next(s for s in db.sql if s.startswith("SELECT count(*) FROM economy_items"))


@pytest.mark.parametrize("window", [{}, {"since": "2026-01-01", "until": "2026-12-01"}])
def test_the_count_uses_only_what_the_index_holds(monkeypatch, window):
    where = _count_sql(monkeypatch, **window).split(" WHERE ", 1)[1]
    columns = set(re.findall(r"\b(body_code|item_type|document_date|creation_date|updated_at|removed_at|"
                             r"superseded_by|title|summary|status|deadline|search_vector|public_url)\b", where))
    keys = re.search(r"\(body_code, item_type\)\s+INCLUDE \(([^)]*)\)", _INDEX)
    included = {c.strip() for c in keys.group(1).split(",")}
    assert columns <= included | {"body_code", "item_type", "removed_at", "superseded_by"}
    assert "removed_at IS NULL AND superseded_by IS NULL" in _INDEX and "removed_at IS NULL" in where \
        and "superseded_by IS NULL" in where


@pytest.mark.live
def test_the_esma_instruments_page_answers_in_seconds():
    """Against the real database, after migration 401."""
    import time

    from core.database import SessionLocal

    db = SessionLocal()
    try:
        started = time.monotonic()
        items, total = ee._list_items(db, "esma", "financial_instrument", None, None, None, "recent", 1, 2)
        assert total > 200_000 and len(items) == 2
        assert time.monotonic() - started < 10
    finally:
        db.rollback()
        db.close()
