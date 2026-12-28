"""28 Dec 2026: the two weekly fund refreshes deleted whatever an answer did not list, however short."""
import pytest

from scripts import backfill_cap_payments as cap
from scripts import backfill_cohesion_finances as coh


class _Db:
    def __init__(self, gone, held):
        self.answer, self.sql, self.rolled_back = (gone, held), [], False
        self.cur, self.conn = self, self

    def execute(self, sql, params=None):
        self.sql.append(sql)

    def fetchone(self):
        return ("now",) if self.sql[-1] == "SELECT now()" else self.answer

    def rollback(self):
        self.rolled_back = True

    def deleted(self):
        return any(s.lstrip().startswith("DELETE") for s in self.sql)


def _cohesion(db, monkeypatch):
    coh.upsert_fund(db, "ERDF", [])


def _cap(db, monkeypatch):
    monkeypatch.setattr(cap, "fetch", lambda dataset: [])
    monkeypatch.setattr(cap, "figures_date", lambda rows: None)
    cap.upsert(db, "EAGF")


@pytest.mark.parametrize("run", [_cohesion, _cap])
def test_a_short_answer_deletes_nothing(run, monkeypatch):
    db = _Db(28, 28)
    with pytest.raises(RuntimeError, match="28 of 28"):
        run(db, monkeypatch)
    assert db.rolled_back and not db.deleted()


@pytest.mark.parametrize("run", [_cohesion, _cap])
def test_a_few_dropped_rows_are_still_removed(run, monkeypatch):
    db = _Db(2, 28)
    run(db, monkeypatch)
    assert db.deleted() and not db.rolled_back
