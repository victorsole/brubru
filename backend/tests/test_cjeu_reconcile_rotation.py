"""The weekly CJEU reconcile stays inside its slot: the recent months, and one older year in turn."""
from __future__ import annotations

from datetime import date

from services.scrapers import economy_cjeu as cjeu
from services.sync import cellar_union as cu


def test_cjeu_reconcile_is_the_last_24_months():
    months = cjeu._months(date(2028, 6, 15), full_year=True)
    assert len(months) == 24
    assert (months[0][0], months[-1][1]) == (date(2026, 7, 1), date(2028, 6, 30))
    assert cjeu.older_year(date(2027, 6, 15)) is None          # nothing held is older yet


def test_cjeu_older_years_take_turns_week_by_week():
    picked = {cjeu.older_year(date(2030, 6, 2 + 7 * week))[0] for week in range(3)}
    assert picked == {2026, 2027, 2028}
    year, months = next(o for o in (cjeu.older_year(date(2030, 6, 2 + 7 * w)) for w in range(3)) if o[0] == 2028)
    assert [m[0].month for m in months] == [1, 2, 3, 4, 5, 6]  # the rest of 2028 is in the recent months


def _rows_by_month(seen: list):
    def ask(query: str) -> list[dict]:
        month = query.split('?date >= "')[1][:7]
        seen.append(month)
        return [{"celex": f"6{month.replace('-', '')}", "date": f"{month}-05", "title": "Judgment"}]
    return ask


def test_cjeu_reconcile_reads_recent_twice_the_older_year_once_and_says_so(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    seen, covered = [], []
    items = cjeu.ingest_cjeu_case_law(today=date(2028, 6, 15), full_year=True, ask=_rows_by_month(seen),
                                      coverage=covered)
    assert covered == ["2026-07 to 2028-06, plus older year 2026"]
    assert len(items) == 30                                    # 24 recent months and Jan-Jun 2026
    assert seen.count("2028-06") == 2 * seen.count("2026-01")


def test_cjeu_older_year_out_of_time_is_reported(monkeypatch, capsys):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)
    monkeypatch.setattr(cjeu, "OLDER_YEAR_BUDGET_SECONDS", -1)
    seen: list = []
    items = cjeu.ingest_cjeu_case_law(today=date(2028, 6, 15), full_year=True, ask=_rows_by_month(seen))
    assert len(items) == 24 and "2026-01" not in seen
    assert "6 month(s) of 2026 from 2026-01 were not read" in capsys.readouterr().out
