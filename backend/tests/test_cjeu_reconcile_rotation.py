"""The weekly CJEU reconcile stays inside its slot: the recent months, and one older quarter in turn."""
from __future__ import annotations

from datetime import date

from services.scrapers import economy_cjeu as cjeu
from services.sync import cellar_union as cu


def test_cjeu_reconcile_is_the_last_24_months():
    months = cjeu._months(date(2028, 6, 15), full_year=True)
    assert len(months) == 24
    assert (months[0][0], months[-1][1]) == (date(2026, 7, 1), date(2028, 6, 30))
    assert cjeu.older_quarter(date(2027, 6, 15)) is None          # nothing held is older yet


def test_cjeu_older_quarters_take_turns_week_by_week():
    # June 2030: the recent months start at July 2028, so ten quarters are older
    quarters = [f"{y} Q{q}" for y in (2026, 2027) for q in (1, 2, 3, 4)] + ["2028 Q1", "2028 Q2"]
    picked = [cjeu.older_quarter(date.fromordinal(date(2030, 6, 2).toordinal() + 7 * week))[0]
              for week in range(4)]
    first = quarters.index(picked[0])
    assert picked == [quarters[(first + n) % 10] for n in range(4)]   # each week the next one


def test_cjeu_quarter_cut_by_the_recent_months_reads_only_the_rest():
    found = dict(filter(None, (cjeu.older_quarter(date.fromordinal(date(2028, 5, 7).toordinal() + 7 * w))
                               for w in range(3))))
    assert [m[0].month for m in found["2026 Q2"]] == [4, 5]      # June 2026 is in the recent months


def _rows_by_month(seen: list):
    def ask(query: str) -> list[dict]:
        month = query.split('?date >= "')[1][:7]
        seen.append(month)
        return [{"celex": f"6{month.replace('-', '')}", "date": f"{month}-05", "title": "Judgment"}]
    return ask


def test_cjeu_reconcile_reads_recent_and_the_older_quarter_twice_and_says_so(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    seen, covered = [], []
    today = date(2028, 6, 15)
    label, older = cjeu.older_quarter(today)
    items = cjeu.ingest_cjeu_case_law(today=today, full_year=True, ask=_rows_by_month(seen), coverage=covered)
    assert covered == [f"2026-07 to 2028-06, plus older quarter {label} "
                       f"({older[0][0]:%Y-%m} to {older[-1][0]:%Y-%m})"]
    assert len(items) == 24 + len(older)
    assert seen.count(f"{older[0][0]:%Y-%m}") == seen.count("2028-06")


def test_cjeu_reconcile_stops_before_the_slot_ends_and_names_the_months(monkeypatch, capsys):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    clock = [0.0]
    monkeypatch.setattr(cjeu.time, "monotonic", lambda: clock[0])
    seen: list = []
    answer = _rows_by_month(seen)

    def ask(query):                                    # every answer takes 100 s
        clock[0] += 100
        return answer(query)

    covered: list = []
    items = cjeu.ingest_cjeu_case_law(today=date(2026, 12, 15), full_year=True, ask=ask, coverage=covered)
    out = capsys.readouterr().out
    assert 0 < len(items) < 12                         # what was read is kept
    assert f"{cjeu.UNREAD_MARK}2026-{len(items) + 1:02d}, " in out and "2026-12" in out
    assert f"{12 - len(items)} month(s) not reached" in covered[0]


def test_cjeu_months_not_reached_are_read_first(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    seen: list = []
    cjeu.ingest_cjeu_case_law(today=date(2026, 12, 15), full_year=True, ask=_rows_by_month(seen),
                              first_months=["2026-11", "2026-12"])
    order = list(dict.fromkeys(seen))
    assert order[:3] == ["2026-11", "2026-12", "2026-01"] and len(order) == 12


def test_the_unread_months_come_from_the_last_run_row():
    from scripts import sync_economy as eco

    class Db:
        def __init__(self, error):
            self.error = error

        def execute(self, sql, params):
            assert "sync_runs" in sql and cjeu.UNREAD_MARK in params[0]

        def fetchall(self):
            return [(self.error,)]

        def rollback(self):
            pass

    assert eco._unread_last_time(Db(f"{cjeu.UNREAD_MARK}2026-03, 2026-04; found 2 documents in 2025-01")) \
        == ["2026-03", "2026-04"]
    assert eco._unread_last_time(Db(None)) == []
