"""The conclusions list gives originals only and says from the CONCL numbering whether it is complete."""
import asyncio
from datetime import date, datetime
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

import api.v1.european_council as ec
from models.council_register_item import CouncilRegisterItem


def _key(n, year=2026, kind="init"):
    return f"euco_conclusions:st-{n}-{year}-{kind}"


def test_coverage_is_false_and_names_the_missing_number():
    held = [(_key(1), {"concl": 1}, date(2026, 3, 19)), (_key(20), {"concl": 4}, date(2026, 12, 16))]
    complete, first, last, note = ec.conclusions_coverage(held)
    assert (complete, first, last) == (False, date(2026, 3, 19), date(2026, 12, 16))
    assert "2026: 2, 3" in note


def test_coverage_is_true_only_when_every_row_is_numbered_without_a_hole():
    held = [(_key(1), {"concl": 1}, date(2026, 3, 19)), (_key(8), {"concl": 2}, date(2026, 6, 19))]
    assert ec.conclusions_coverage(held)[0] is True
    assert ec.conclusions_coverage(held + [(_key(12, 2025), {}, None)])[0] is False
    assert ec.conclusions_coverage([])[0] is False


class _Query:
    def __init__(self, db, cols):
        self.db, self.cols, self.where = db, cols, []
        self.column_descriptions = [{"entity": CouncilRegisterItem}]

    def filter(self, *clauses):
        self.where += clauses
        self.db.sql.append(" AND ".join(str(c.compile(dialect=postgresql.dialect(),
                                                      compile_kwargs={"literal_binds": True})) for c in clauses))
        return self

    def order_by(self, *a):
        return self

    def offset(self, n):
        return self

    def limit(self, n):
        return self

    def count(self):
        return 0

    def all(self):
        if len(self.cols) == 3:
            return [(_key(1), {"concl": 1}, date(2026, 3, 19)), (_key(14), {"concl": 3}, date(2026, 10, 16))]
        return []


class _Db:
    def __init__(self):
        self.sql = []

    def query(self, *cols):
        return _Query(self, cols)


def test_the_list_route_hides_versions_and_reports_the_gap():
    db = _Db()
    params = dict(q=None, council_configuration=None, interinstitutional_ref=None, published_from=None,
                  published_to=None, updated_from=None, updated_to=None, limit=25, page=1)
    request = SimpleNamespace(url="http://x/api/v2/european-council/euco-conclusions")
    out = asyncio.run(ec.list_euco_conclusions(request=request, params=params, user=None, db=db))
    assert out.coverage_complete is False and "2026: 2" in out.coverage_note
    assert all("!~" in sql and "-(cor|rev)-[0-9]+$" in sql for sql in db.sql)
