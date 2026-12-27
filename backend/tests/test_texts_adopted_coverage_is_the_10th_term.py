"""The route states the 10th term as its coverage, and counts only 10th-term texts in it."""
import asyncio
from datetime import datetime
from unittest.mock import MagicMock

from api.v1 import texts_adopted as route


def test_coverage_is_the_current_term_only():
    queries = []

    class Q(MagicMock):
        pass

    db = MagicMock()

    def query(*cols):
        q = MagicMock()
        q.filter.return_value = q
        q.order_by.return_value = q
        q.offset.return_value = q
        q.limit.return_value = q
        q.count.return_value = 0
        q.all.return_value = []
        q.one.return_value = (datetime(2024, 7, 16), datetime(2026, 12, 17))
        queries.append(q)
        return q

    db.query.side_effect = query
    out = asyncio.run(route.list_texts_adopted(
        request=MagicMock(), q=None, text_type=None, procedure_ref=None, parliamentary_term=None,
        committee=None, rapporteur_mep_id=None, published_from=None, published_to=None,
        published_end=None, updated_from=None, updated_to=None, updated_end=None, limit=50, page=1,
        body_threshold=0, user=MagicMock(), db=db))
    condition = str(queries[-1].filter.call_args.args[0].compile(compile_kwargs={"literal_binds": True}))
    assert "ta_reference" in condition and "P10/_" in condition
    assert "10th term" in out.coverage_note and "TOC" not in out.coverage_note
    assert out.coverage_from.isoformat() == "2024-07-16"
