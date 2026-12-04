"""The batch writers keep their very long statements out of pg_stat_statements, and a guard empties it if text piles up.

4 Dec 2026 (O249): 180 MB of statement text, 82% from the batch inserts of the infringement register and the
partner search. Supabase's metrics agent reads the view twice every two minutes and each read spilled to disk:
about 280 GB of temporary files a day, which is what emptied the Disk IO budget.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

_BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND))

from services.sql_untracked import UNTRACK, untracked  # noqa: E402


def _load(name: str):
    sys.path.insert(0, str(_BACKEND / "scripts"))
    spec = importlib.util.spec_from_file_location(name, _BACKEND / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class Cur:
    """A cursor that records what it is sent; `refuse` makes the setting fail like a role without the right."""

    def __init__(self, log=None, refuse=False):
        self.log = log if log is not None else []
        self.refuse = refuse
        self.rowcount = 0
        self.connection = type("C", (), {"encoding": "UTF8"})()

    def execute(self, sql, params=None):
        sql = sql.decode() if isinstance(sql, bytes) else str(sql)
        self.log.append(sql)
        if self.refuse and sql == UNTRACK:
            raise PermissionError("permission denied to set parameter")

    def mogrify(self, template, args):
        return b"(" + b",".join(repr(a).encode() for a in args) + b")"

    def fetchone(self):
        return (0,)

    def fetchall(self):
        return []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_the_setting_is_local_to_the_transaction_and_names_no_statement():
    cur = Cur()
    assert untracked(cur) is True
    assert cur.log == ["SAVEPOINT brubru_untracked", "SET LOCAL pg_stat_statements.track = 'none'",
                       "RELEASE SAVEPOINT brubru_untracked"]


def test_a_role_that_may_not_set_it_keeps_a_usable_transaction():
    cur = Cur(refuse=True)
    assert untracked(cur) is False
    assert cur.log[-1] == "ROLLBACK TO SAVEPOINT brubru_untracked"


def _positions(log, needle):
    return [i for i, s in enumerate(log) if needle in s]


def test_every_partner_search_batch_is_sent_untracked():
    ps = _load("sync_ft_partner_search")
    log = []

    class Conn:
        def cursor(self):
            return Cur(log)

        def commit(self):
            log.append("COMMIT")

    rows = [("pic%d" % i, "n", "c", "BE", "t", 1, 1, ["a", "b"], "u") for i in range(ps.BATCH * 2 + 3)]
    ps.store(Conn(), ps._upsert("ft_partner_search_orgs", "pic", ("name", "city", "country", "organisation_type",
                                                                  "projects", "portal_announcements", "topics",
                                                                  "public_url")), rows)
    inserts, sets, commits = _positions(log, "INSERT INTO"), _positions(log, UNTRACK), _positions(log, "COMMIT")
    assert len(inserts) == 3 == len(sets) == len(commits)
    # each batch: the setting, then the insert, then the commit that ends the setting
    assert all(s < i < c for s, i, c in zip(sets, inserts, commits))
    assert all(c < s for c, s in zip(commits, sets[1:]))


def test_the_partner_search_deletes_with_long_lists_are_sent_untracked():
    ps = _load("sync_ft_partner_search")
    log = []

    class Conn:
        def cursor(self):
            return Cur(log)

        def commit(self):
            log.append("COMMIT")

    ps._delete_left_out(Conn(), {"1", "2"})
    assert _positions(log, UNTRACK)[0] < _positions(log, "DELETE FROM")[0]
    src = (_BACKEND / "scripts" / "sync_ft_partner_search.py").read_text()
    for stmt in ("cur.execute(DELETE_ANNOUNCEMENTS", "cur.execute(DELETE_ORGS", "cur.execute(UNFLAGGED_PICS"):
        before = src[:src.index(stmt)].rstrip().splitlines()[-1].strip()
        assert before == "untracked(cur)", stmt


def test_every_infringement_batch_is_sent_untracked(monkeypatch):
    reg = _load("sync_infringement_register")
    import scripts._specialised_helpers as helpers
    log = []

    class Db:
        def __init__(self, *a, **k):
            self.cur = Cur(log)

        def execute(self, sql, params=None):
            self.cur.execute(sql, params)

        def commit(self):
            log.append("COMMIT")

        def close(self):
            pass

    monkeypatch.setattr(helpers, "ChunkedDb", Db)
    from datetime import datetime, timezone
    decisions = [{c: None for c in reg._DECISION_COLS} for _ in range(2001)]
    cases = [{c: None for c in reg._CASE_COLS} for _ in range(5)]
    reg.write(decisions, cases, datetime.now(timezone.utc))
    inserts, sets = _positions(log, "INSERT INTO public.infringement"), _positions(log, UNTRACK)
    assert len(inserts) == 4 == len(sets)                      # 3 batches of decisions, 1 of cases
    assert all(s < i for s, i in zip(sets, inserts))
    commits = _positions(log, "COMMIT")
    assert all(any(i < c < s for c in commits) for i, s in zip(inserts, sets[1:]))


def test_the_guard_empties_only_over_the_limit_and_names_the_holders():
    guard = _load("guard_statement_statistics")
    assert guard.verdict(19_999_999) is False and guard.verdict(20_000_001) is True
    assert guard.verdict(5_000_000, limit_mb=4) is True
    note = guard.holders_note([("INSERT INTO public.infringement_decisions (infringement_number, member", 398, 77_300_000),
                               ("INSERT INTO ft_partner_search_orgs AS t (pic, name", 312, 27_200_000)])
    assert "infringement_decisions" in note and "77 MB in 398 entries" in note and "27 MB in 312 entries" in note


def test_the_guard_runs_in_a_tier_and_its_run_is_recorded():
    src = (_BACKEND / "api" / "cron.py").read_text()
    assert '"scripts/guard_statement_statistics.py", ["--apply"]' in src
    recorded = src[src.index("_WARM_TIER_RECORDED = ("):]
    assert '"statement_statistics"' in recorded[:recorded.index(")")]
