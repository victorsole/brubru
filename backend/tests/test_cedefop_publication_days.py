"""Cedefop publications take the day their page states; the migration stamp is not a date."""
import datetime as dt
from types import SimpleNamespace

import pytest

from scripts import backfill_cedefop_publication_days as b
from services.scrapers import cedefop_content as c

PAD = " " * b.STUB_CHARS


def page(day):
    return f'<meta property="article:published_time" content="{day}T00:00:00+02:00" />'


def test_the_page_date_is_taken_and_the_migration_stamp_is_not():
    assert c.publication_day(page("2026-02-27")) == dt.datetime(2026, 2, 27, tzinfo=dt.timezone.utc)
    assert c.publication_day(page("2009-11-30")) is None
    assert c.publication_day("<p>27/02/2026</p>") is None


class Db:
    def __init__(self, rows):
        self.rows, self.writes = rows, []

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        if sql.startswith("UPDATE"):
            self.writes.append(params)

    def fetchall(self):
        return self.rows

    def commit(self):
        pass

    def rollback(self):
        pass


def run(pages, *args):
    db = Db([(1, "u1"), (2, "u2")])
    code = b.main(list(args), conn=db, sleep=lambda _s: None,
                  get=lambda u: SimpleNamespace(text=pages[u] + PAD) if u in pages else None)
    return code, db.writes


def test_dry_run_writes_nothing_and_apply_writes_only_dated_pages():
    pages = {"u1": page("2026-02-27"), "u2": page("2009-11-27")}
    assert run(pages) == (0, [])
    assert run(pages, "--apply") == (0, [(dt.datetime(2026, 2, 27, tzinfo=dt.timezone.utc), 1)])


def test_a_site_that_answers_nothing_fails_the_run():
    assert run({})[0] == 1


@pytest.mark.parametrize("url,fetched", [("https://www.cedefop.europa.eu/en/publications/9212", True),
                                         ("https://www.cedefop.europa.eu/en/publications/flyers", False)])
def test_the_nightly_listing_dates_a_new_publication_and_leaves_category_pages(monkeypatch, url, fetched):
    item = c.Item(body_code="cedefop", item_type="publication", title="t", public_url=url)
    monkeypatch.setattr(c, "_fetch_listing", lambda *a: [item])
    monkeypatch.setattr(c, "cedefop_get", lambda u: SimpleNamespace(text=page("2026-12-24") + PAD))
    monkeypatch.setattr(c.time, "sleep", lambda _s: None)
    [out] = c.ingest_cedefop_publications()
    assert bool(out.document_date) is fetched


def test_a_day_shared_by_too_many_rows_is_a_stamp_and_is_not_written():
    rows = [(i, f"u{i}") for i in range(10)]
    pages = {f"u{i}": page("2012-05-05" if i < 4 else f"2020-01-{i:02d}") for i in range(10)}
    db = Db(rows)
    assert b.main(["--apply"], conn=db, sleep=lambda _s: None,
                  get=lambda u: SimpleNamespace(text=pages[u] + PAD)) == 0
    assert sorted(i for _day, i in db.writes) == [4, 5, 6, 7, 8, 9]
