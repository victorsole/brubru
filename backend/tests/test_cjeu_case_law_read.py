"""CJEU case law from Cellar: months, merged fields, no ceiling, empty is a failure."""
from __future__ import annotations

from datetime import date, timezone

import pytest

from services.scrapers import economy_cjeu as cjeu
from services.sync import cellar_union as cu


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)


def _cellar():
    calls = {"n": 0}

    def ask(query: str) -> list[dict]:
        if '>= "2026-01-01"' in query:
            return [{"celex": "62026CJ0001", "date": "2026-01-08", "ecli": "ECLI:EU:C:2026:1", "title": "Judgment"}]
        if '>= "2026-02-01"' in query:
            calls["n"] += 1
            bare = {"celex": "62026CJ0002", "date": "2026-02-28"}
            if calls["n"] == 1:                    # the first answer lacks the title
                return [bare]
            return [bare, dict(bare, title="Order", ecli="ECLI:EU:C:2026:2")]
        return []
    return ask


def test_months_cover_the_year_and_last_december_in_january():
    assert [m[0].month for m in cjeu._months(date(2026, 3, 5), full_year=True)] == [1, 2, 3]
    assert [m[0].month for m in cjeu._months(date(2026, 3, 5))] == [2, 3]
    assert cjeu._months(date(2027, 1, 5))[0] == (date(2026, 12, 1), date(2026, 12, 31))
    assert cjeu._months(date(2027, 1, 5), full_year=True)[0] == (date(2026, 12, 1), date(2026, 12, 31))


def test_items_merge_fields_across_runs_and_keep_the_day():
    items = cjeu.ingest_cjeu_case_law(today=date(2026, 3, 5), full_year=True, ask=_cellar())
    by = {i.guid: i for i in items}
    assert set(by) == {"62026CJ0001", "62026CJ0002"}
    assert by["62026CJ0002"].title == "Order"
    assert by["62026CJ0002"].document_date.date() == date(2026, 2, 28)
    assert by["62026CJ0002"].document_date.tzinfo == timezone.utc and by["62026CJ0002"].document_date.hour == 0


def test_an_empty_year_raises():
    with pytest.raises(RuntimeError):
        cjeu.ingest_cjeu_case_law(today=date(2026, 3, 5), ask=lambda q: [])


def test_union_stops_when_rows_alternate_and_no_single_run_holds_them_all():
    answers = iter([[{"k": "a"}], [{"k": "b"}]] * 10)
    rows = cu.union_select("q", "k", ask=lambda q: next(answers))
    assert sorted(r["k"] for r in rows) == ["a", "b"]


def test_the_frequent_run_reads_only_the_last_two_months():
    items = cjeu.ingest_cjeu_case_law(today=date(2026, 3, 5), ask=_cellar())
    assert [i.guid for i in items] == ["62026CJ0002"]
