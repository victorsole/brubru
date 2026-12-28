"""EDPS news held twice: the older row is pointed at the canonical one, backed up first, never deleted."""
import json
from datetime import date

import pytest

from scripts import supersede_edps_news_doubles as s

NEW = "https://www.edps.europa.eu/press-publications/press-news/news/2026/"
OLD = "https://www.edps.europa.eu/press-publications/"
D = lambda d: date(2026, 11, d)  # noqa: E731

# The Coordinator's five known pairs, with the titles stored on 28 Dec and the cards on the page.
KNOWN = [
    (13828202, "https://data-protection-day.eu/", "Data Protection Day 2027: Protecting the vulnerable",
     "Data Protection Day 2027: Protecting the vulnerable", 16),
    (15631496, OLD + "publications/newsletters/newsletter-124_en", "New EDPS Newsletter out now",
     "New EDPS Newsletter out now", 26),
    (15789831, OLD + "press-news/blog/shaping-future-data-protection-edps-and-dpos-meet-amsterdam_en",
     "'Shaping the future of data protection: EDPS and DPOs meet in Amsterdam'",
     "Blogpost - Shaping the future of data protection: EDPS and DPOs meet in Amsterdam", 24),
    (15188681, OLD + "press-news/news_en?page=0#news_15267",
     "New Opinion: EU-Interpol cooperation requires effective safeguards",
     "New Opinion: EU-Interpol cooperation requires effective safeguards", 23),
    (13172027, OLD + "press-news/news_en?page=0#news_15251", "EDPS publishes Opinion on EU KIDS Act",
     "EDPS publishes Opinion on EU KIDS Act", 13),
]


def _rows():
    rows = []
    for n, (old_id, url, old_title, new_title, day) in enumerate(KNOWN):
        rows.append((old_id, url, old_title, D(day), 100))  # shorter than the canonical row
        rows.append((900 + n, f"{NEW}slug-{n}", new_title, D(day), 500))
    # the other Data Protection Day item: a dash, not a colon
    rows.append((990, NEW + "data-protection-day-0", "Data Protection Day 2027 - Protecting the vulnerable", D(16), 500))
    return rows


def test_the_five_known_pairs_and_nothing_else():
    pairs, held = s.match(_rows())
    assert {(o[0], n[0]) for o, n in pairs} == {(k[0], 900 + i) for i, k in enumerate(KNOWN)} and not held


@pytest.mark.parametrize("old,why", [
    ((1, OLD + "x", "A title", D(1), 10), None),                       # last month's issue, same title
    ((1, OLD + "x", "A title", None, 10), None),                       # undated: not proven
    ((1, OLD + "x", "A title indeed", D(20), 10), None),               # another title
    ((15263492, OLD + "x", "A title", D(20), 10), None),               # a row with its own fault
    ((1, NEW + "other", "A title", D(20), 10), None),                  # a canonical row is never hidden
])
def test_rows_that_are_not_doubles_are_left(old, why):
    pairs, held = s.match([old, (2, NEW + "a-title", "A title", D(20), 500)])
    assert not [p for p in pairs if p[0][0] == old[0]] and not held


def test_two_candidates_or_a_textless_canonical_row_are_held():
    old = (1, OLD + "x", "A title", D(20), 10)
    for news in ([(2, NEW + "a", "A title", D(20), 50), (3, NEW + "b", "A title", D(21), 50)],
                 [(2, NEW + "a", "A title", D(20), 0)]):
        pairs, held = s.match([old, *news])
        assert not pairs and [h[0][0] for h in held] == [1]


class Db:
    def __init__(self, rows, column=True):
        self.rows, self.column, self.sql, self.rowcount, self.commits = rows, column, [], 1, 0

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def fetchone(self):
        return (1,) if self.column else None

    def fetchall(self):
        sql, params = self.sql[-1]
        return [({"id": i},) for i in params[0]] if "to_jsonb" in sql else self.rows

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


def test_dry_run_writes_nothing_and_needs_no_column(tmp_path):
    db = Db(_rows(), column=False)
    assert s.main([], conn=db, backups=tmp_path / "b") == 0
    assert db.sql[0][0] == "SET TRANSACTION READ ONLY" and not db.commits and not (tmp_path / "b").exists()
    assert not any(q.startswith("UPDATE") or "superseded_by IS NULL" in q for q, _ in db.sql)


def test_apply_backs_up_then_points_old_at_new(tmp_path):
    db = Db(_rows())
    assert s.main(["--apply"], conn=db, backups=tmp_path) == 0
    [saved] = tmp_path.glob("edps_news_doubles_*.json")
    assert {r["id"] for r in json.loads(saved.read_text())} == {k[0] for k in KNOWN}
    order = [q.split()[0] for q, _ in db.sql if "to_jsonb" in q or q.startswith("UPDATE")]
    assert order == ["SELECT"] + ["UPDATE"] * 5 and db.commits == 1
    assert {p for q, p in db.sql if q.startswith("UPDATE")} == {(900 + i, k[0]) for i, k in enumerate(KNOWN)}
    assert not any("DELETE" in q for q, _ in db.sql)


@pytest.mark.parametrize("db", [Db(_rows(), column=False), Db([(1, OLD + "x", "A title", D(20), 10)])])
def test_apply_refuses_without_the_column_or_the_canonical_rows(db, tmp_path):
    assert s.main(["--apply"], conn=db, backups=tmp_path) == 1
    assert not db.commits and not any(q.startswith("UPDATE") for q, _ in db.sql)


@pytest.mark.parametrize("old_len,new_len,hidden", [(501, 500, False), (500, 500, True), (0, 0, True), (12935, 400, False)])
def test_a_longer_old_body_is_held(old_len, new_len, hidden):
    old = (1, OLD + "x", "A title", D(20), old_len)
    pairs, held = s.match([old, (2, NEW + "a", "A title", D(20), new_len)])
    assert bool(pairs) is hidden and bool(held) is not hidden
