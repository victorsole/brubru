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


# ---- superseded_by (migration 390) ----------------------------------------------------
# A row another row of the same list replaces: hidden from lists, still answered by id.
_sup_present: bool = False
_sup_asked_at: float | None = None


def has_superseded_by(db) -> bool:
    global _sup_present, _sup_asked_at
    if _sup_present:
        return True
    now = time.monotonic()
    if _sup_asked_at is None or now - _sup_asked_at >= RECHECK_SECONDS:
        _sup_present = bool(db.execute(text(_SQL.replace("'removed_at'", "'superseded_by'"))).scalar())
        _sup_asked_at = now
    return _sup_present


def reset_superseded(present: bool = False) -> None:
    global _sup_present, _sup_asked_at
    _sup_present, _sup_asked_at = present, None
