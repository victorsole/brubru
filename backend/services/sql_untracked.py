"""Keep a statement out of pg_stat_statements when its text is a new, very long one on every call.

psycopg2's execute_values and `= ANY(%s)` put the values into the statement itself. The server
then stores the statement with one placeholder per value: a 1,000-row batch is a text of about
200,000 characters, and a batch with a different number of rows, or arrays of other lengths, is
another entry. On 4 Dec 2026 the 4,925 stored statements held 180 MB of text, 82% of it from the
batch inserts of the infringement register and the partner search. Supabase's own metrics agent
reads that view twice every two minutes, and each read spilled the texts to temporary files (the
server keeps 3.5 MB in memory): about 385 MB every two minutes, some 280 GB a day of disk writes,
against 23 GB a day read from every table together. That, not the tables, emptied the Disk IO
budget (problem register O249).

A statement whose text is the same on every call does not need this, and keeps its statistics.
"""
from __future__ import annotations

UNTRACK = "SET LOCAL pg_stat_statements.track = 'none'"
_SAVEPOINT = "brubru_untracked"


def untracked(cur) -> bool:
    """Stop recording this transaction's statements in pg_stat_statements. Call it after each
    commit, before the long statement: SET LOCAL ends with the transaction. Returns False, and
    leaves the transaction usable, where the role may not set it."""
    cur.execute(f"SAVEPOINT {_SAVEPOINT}")
    try:
        cur.execute(UNTRACK)
    except Exception:  # noqa: BLE001  (a refusal must not cost the write)
        cur.execute(f"ROLLBACK TO SAVEPOINT {_SAVEPOINT}")
        return False
    cur.execute(f"RELEASE SAVEPOINT {_SAVEPOINT}")
    return True
