"""Is economy_items.removed_at there yet? (migration 360, 27 Dec 2026)

The factory reads this so that the code and the migration can reach production in either order.
A yes is kept for the life of the process; a no is asked again after ten minutes, so applying the
migration needs no restart.

Who may write removed_at: a job marks only rows of its own type AND source_kind whose full listing it
reads. A rotating or partial job never marks anything.
"""
from __future__ import annotations

import time

from datetime import datetime
from typing import Optional, Union

from pydantic import BaseModel, Field, model_serializer
from sqlalchemy import text

from api.v1._change_window import utc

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


# ---- what every list over economy_items does with the two marks ------------------------

def live_where(db, alias: str = "", include_removed: bool = False) -> list:
    """The WHERE conditions that hide removed and superseded rows: none when the caller asked
    for them, and none for a column that is not there yet."""
    if include_removed:
        return []
    p = f"{alias}." if alias else ""
    out = []
    if has_removed_at(db):
        out.append(f"{p}removed_at IS NULL")
    if has_superseded_by(db):
        out.append(f"{p}superseded_by IS NULL")
    return out


def removal_cols(db, alias: str = "") -> str:
    """", removed_at, superseded_by" to add to a SELECT; NULL for a column that is not there yet."""
    p = f"{alias}." if alias else ""
    removed = f"{p}removed_at" if has_removed_at(db) else "CAST(NULL AS timestamptz) AS removed_at"
    superseded = f"{p}superseded_by" if has_superseded_by(db) else "CAST(NULL AS bigint) AS superseded_by"
    return f", {removed}, {superseded}"


INCLUDE_REMOVED_DOC = ("Also list items their source no longer publishes and items another item has replaced. "
                       "Each carries removed_date or superseded_by.")


def changed_within(item: dict, updated_from=None, updated_to=None) -> bool:
    """The change window for the aggregators that merge two stores in Python. Applied AFTER their
    de-duplication, so a window never brings back a copy the whole list hides."""
    if updated_from is None and updated_to is None:
        return True
    stamp = item.get("updated_at") or item.get("last_updated") or item.get("creation_date")
    if stamp is None:
        return False
    stamp = utc(stamp)
    return (updated_from is None or stamp >= updated_from) and (updated_to is None or stamp <= updated_to)


class RemovalMarks(BaseModel):
    """removed_date and superseded_by on an item. An item with neither carries neither key, so its
    answer is what it was."""
    removed_date: Optional[datetime] = Field(None, description="Present only when the source no longer serves this item: when Brubru found it gone. Lists hide such items unless include_removed=true.")
    superseded_by: Optional[Union[int, str]] = Field(None, description="Present only when another item replaces this one: that item's id. Lists hide replaced items unless include_removed=true.")

    @model_serializer(mode="wrap")
    def _omit_unmarked(self, handler):
        data = handler(self)
        for key in ("removed_date", "superseded_by"):
            if data.get(key) is None:
                data.pop(key, None)
        return data
