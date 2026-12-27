"""A register's "no date" (1900-01-01, year 9999) is not served as a date."""
import datetime as dt
from types import SimpleNamespace

import pytest

from scripts import repair_placeholder_document_dates as r
from scripts import sync_economy as se

UTC = dt.timezone.utc


@pytest.mark.parametrize("day,kept", [((9999, 12, 30), False), ((1900, 1, 1), False), ((1922, 3, 13), True),
                                      ((2026, 12, 27), True)])
def test_only_the_placeholders_are_emptied(day, kept):
    it = SimpleNamespace(document_date=dt.datetime(*day, tzinfo=UTC))
    se._reject_placeholder_date(it)
    assert (it.document_date is not None) is kept


class Db:
    def __init__(self):
        self.updates, self.result = [], []

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.result = []
        if sql.startswith("SELECT") and params == ("financial_instrument",):
            self.result = [(5, "9999-12-31 00:00:00+00")]
        elif sql.startswith("UPDATE"):
            self.updates += params[0]

    def fetchall(self):
        return self.result

    def commit(self):
        pass

    def rollback(self):
        pass


def test_the_repair_writes_only_with_apply():
    db = Db()
    assert r.main([], conn=db) == 0 and db.updates == []
    assert r.main(["--apply"], conn=db) == 0 and db.updates == [5]
