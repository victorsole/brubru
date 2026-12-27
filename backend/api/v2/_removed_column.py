"""Is economy_items.removed_at there yet? (migration 360, 27 Dec 2026)

The factory reads this so that the code and the migration can reach production in either order.
A yes is kept for the life of the process; a no is asked again after ten minutes, so applying the
migration needs no restart.

Who may write removed_at: a job marks only rows of its own type AND source_kind whose full listing it
reads. A rotating or partial job never marks anything.
"""
from __future__ import annotations

import time

from sqlalchemy import text

RECHECK_SECONDS = 600
_present: bool = False
_asked_at: float | None = None

_SQL = ("SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' "
        "AND table_name = 'economy_items' AND column_name = 'removed_at'")


def has_removed_at(db) -> bool:
    global _present, _asked_at
    if _present:
        return True
    now = time.monotonic()
    if _asked_at is None or now - _asked_at >= RECHECK_SECONDS:
        _present = bool(db.execute(text(_SQL)).scalar())
        _asked_at = now
    return _present


def reset(present: bool = False) -> None:
    """For tests: forget what was asked, or state it."""
    global _present, _asked_at
    _present, _asked_at = present, None
