"""A Commissioner nobody has checked for three days goes first on X (18 Dec 2026)."""
import pathlib
import sys

_REPO_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
sys.path.insert(0, _REPO_ROOT + "/backend")

from services.social import post_fetcher as pf  # noqa: E402


class _Empty:
    def mappings(self):
        return self

    def all(self):
        return []


class _Db:
    def __init__(self):
        self.sql = []

    def execute(self, statement, *_a, **_k):
        self.sql.append(str(statement))
        return _Empty()


def _order(**kwargs):
    db = _Db()
    pf.run(db, platforms=("x",), dry_run=True, **kwargs)
    return next(q for q in db.sql if "FROM social_accounts" in q).split("ORDER BY", 1)[1]


def test_stale_commissioners_come_before_the_other_verified_accounts():
    order = _order(prioritise_verified=True)
    assert order.index("commissioner") < order.index("verified DESC") < order.rindex("last_checked_at ASC")
    assert "interval '3 days'" in order


def test_the_plain_queue_stays_oldest_first():
    assert "commissioner" not in _order()
