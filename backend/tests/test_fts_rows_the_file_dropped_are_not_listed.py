"""27 Dec 2026: 914 FTS rows we listed were no longer in the Commission's files (revised lines
counted twice; 472 natural persons the file now shows as NATURAL PERSON)."""
import importlib
import inspect
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from api.v2.funding import _fts, partners
from scripts import sync_fts_commitments as job


class Conn:
    def __init__(self):
        self.run, self.commits = [], 0

    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, args=None):
                conn.run.append((sql, args[0] if args else None))

            def fetchall(self):
                return [(i,) for i in conn.run[-1][1]]

        return Cur()

    def commit(self):
        self.commits += 1


IDS = {f"k{n}": n for n in range(100)}


def test_rows_the_file_dropped_are_marked_and_relisted_ones_cleared():
    conn = Conn()
    assert job.mark_removed(conn, IDS, {f"k{n}" for n in range(3, 100)}, 2025, apply=True) == 3
    (clear_sql, clear), (again_sql, again), (mark_sql, mark), (hide_sql, hide) = conn.run
    assert "removed_at = NULL" in clear_sql and clear == list(range(3, 100))
    assert "SET title = title" in again_sql and "search_vector IS NULL" in again_sql and again == clear
    assert "SET search_vector = NULL" in hide_sql and "<> 'Private Persons'" in hide_sql and hide == [0, 1, 2]
    assert "removed_at = now()" in mark_sql and mark == [0, 1, 2] and conn.commits == 1


def test_a_dry_run_and_a_file_missing_too_much_write_nothing():
    conn = Conn()
    assert job.mark_removed(conn, IDS, {f"k{n}" for n in range(3, 100)}, 2025, apply=False) == 3
    with pytest.raises(RuntimeError, match="nothing marked"):
        job.mark_removed(conn, IDS, {f"k{n}" for n in range(6, 100)}, 2025, apply=True)
    assert conn.run == []


def _row(**over):
    base = {c: None for c in _fts.FILE_COLUMNS}
    base.update(id=1, title="Jane Roe", summary="Jane Roe | EUR 10", source_kind="fts", public_url="u",
                document_date=None, creation_date=None, updated_at=datetime(2026, 12, 27, tzinfo=timezone.utc),
                body_txt="Beneficiary: Jane Roe", body_html="<p>Jane Roe</p>", has_columns=True,
                beneficiary="Jane Roe", city="Ghent", vat_number="BE1", beneficiary_type="Private Persons",
                removed_at=datetime(2026, 12, 27, tzinfo=timezone.utc))
    base.update(over)
    return SimpleNamespace(**base)


def test_a_withdrawn_natural_person_is_not_named():
    item = _fts.to_item(_row(), with_body=True)
    assert item.removed_date is not None
    assert "Jane" not in item.model_dump_json() and "Ghent" not in item.model_dump_json()
    assert item.title == item.beneficiary == "NATURAL PERSON"


def test_a_listed_person_and_a_removed_company_keep_their_names():
    assert _fts.to_item(_row(removed_at=None), with_body=True).beneficiary == "Jane Roe"
    company = _fts.to_item(_row(beneficiary_type="Private Companies"), with_body=True)
    assert company.beneficiary == "Jane Roe" and company.removed_date is not None


class Db:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(str(sql))
        return SimpleNamespace(scalar=lambda: 0, fetchall=lambda: [])


@pytest.mark.parametrize("name", ["eu_funding_recipients", "international_cooperation"])
@pytest.mark.parametrize("include_removed", [False, True])
def test_the_list_and_its_total_leave_removed_rows_out_unless_asked(name, include_removed):
    module = importlib.import_module(f"api.v2.funding.{name}")
    route = next(f for n, f in vars(module).items() if n.startswith("list_"))
    kwargs = {}
    for name, p in inspect.signature(route).parameters.items():
        default = getattr(p.default, "default", p.default)
        kwargs[name] = None if default is inspect.Parameter.empty or default is ... else default
    getattr(module, "_TOTALS", {}).clear()
    db = Db()
    kwargs.update(request=SimpleNamespace(base_url="http://x/"), db=db, user=None, page=1, limit=5,
                  include_body=False, include_removed=include_removed)
    if "published" in kwargs:
        kwargs["published"] = (None, None)
    result = route(**kwargs)
    if inspect.iscoroutine(result):
        import asyncio
        asyncio.run(result)
    fts_queries = [s for s in db.sql if "funding_recipient" in s]
    assert len(fts_queries) >= 2
    assert all(("e.removed_at IS NULL" in s) is (not include_removed) for s in fts_queries)


def test_the_other_readers_of_fts_rows_leave_removed_rows_out():
    from api import tenderator
    assert "e.removed_at IS NULL" in inspect.getsource(partners)
    # The Tenderator's readers use the shared live filter: tests/test_readers_hide_marked_rows.py runs them.
    assert "live_sql(db)" in inspect.getsource(tenderator)


def _queries(name, **given):
    """The SQL the list route sends for these parameters."""
    module = importlib.import_module(f"api.v2.funding.{name}")
    route = next(f for n, f in vars(module).items() if n.startswith("list_"))
    kwargs = {}
    for key, p in inspect.signature(route).parameters.items():
        default = getattr(p.default, "default", p.default)
        kwargs[key] = None if default is inspect.Parameter.empty or default is ... else default
    getattr(module, "_TOTALS", {}).clear()
    db = Db()
    kwargs.update(request=SimpleNamespace(base_url="http://x/"), db=db, user=None, page=1, limit=5,
                  include_body=False, include_removed=True)
    if "published" in kwargs:
        kwargs["published"] = (None, None)
    kwargs.update(given)
    result = route(**kwargs)
    if inspect.iscoroutine(result):
        import asyncio
        asyncio.run(result)
    return [s for s in db.sql if "funding_recipient" in s]


@pytest.mark.parametrize("name,given", [
    ("eu_funding_recipients", {"q": "Jane Roe"}), ("eu_funding_recipients", {"vat": "BE1"}),
    ("eu_funding_recipients", {"order": "title"}), ("international_cooperation", {"q": "Jane Roe"}),
])
def test_a_withdrawn_person_answers_no_search_by_name_or_vat(name, given):
    queries = _queries(name, **given)
    assert len(queries) >= 2 and all(_fts.NAMED in s for s in queries)      # the count and the page


def test_without_a_search_the_withdrawn_rows_are_still_given_to_a_syncing_client():
    assert all(_fts.NAMED not in s for s in _queries("eu_funding_recipients"))


@pytest.mark.parametrize("key", [None, "vat:BE1"])
def test_partners_totals_leave_the_dropped_rows_out(key):
    """The list and one organisation's page both sum from this query."""
    sql, _ = partners._sql(q=None, name=None, role=None, programme=None, topic=None, dg=None, country=None,
                           activity_type=None, is_sme=None, since=None, source="all", min_amount_eur=None,
                           key=key, order="amount", matches_cap=5)
    payments = sql[sql.index("'payment' AS kind"):].split("UNION ALL")[0]
    assert "e.removed_at IS NULL" in payments


@pytest.mark.parametrize("removed,kind,found", [
    (None, "Private Persons", True), (None, None, True), ("2026-12-28", "Private Companies", True),
    ("2026-12-28", "Private Persons", False), ("2026-12-28", None, False),
])
def test_the_name_search_condition_on_real_rows(removed, kind, found):
    """NAMED is plain SQL: run it. A dropped row with no file columns may be a person."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE e (removed_at TEXT)")
    db.execute("CREATE TABLE c (beneficiary_type TEXT)")
    db.execute("INSERT INTO e VALUES (?)", (removed,))
    db.execute("INSERT INTO c VALUES (?)", (kind,))
    assert bool(db.execute(f"SELECT count(*) FROM e, c WHERE {_fts.NAMED}").fetchone()[0]) is found


def test_a_dropped_row_with_no_file_columns_is_not_named():
    item = _fts.to_item(_row(beneficiary_type=None, beneficiary=None, has_columns=False), with_body=True)
    assert item.title == "NATURAL PERSON" and "Jane" not in item.model_dump_json()
