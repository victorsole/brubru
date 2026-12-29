"""The live filter for readers of economy_items outside the API v2 list factory.

A row marked removed_at (its source no longer publishes it) or superseded_by (another row
replaces it) stays in the table and is still answered by id, but no list, search, page, chat
context or MCP tool may serve it (B189, 29 Dec 2026). The condition itself is
api.v2._removed_column.live_where; this only shapes it for hand-written SQL. Imported late
because importing anything under `api` loads every router.
"""


def live_sql(db, alias: str = "") -> str:
    """" AND removed_at IS NULL AND superseded_by IS NULL", for the end of a WHERE clause."""
    from api.v2._removed_column import live_where

    return "".join(f" AND {condition}" for condition in live_where(db, alias))


def removal_cols_sql(db) -> str:
    """", removed_at, superseded_by" for a by-id read, which still answers for a marked row."""
    from api.v2._removed_column import removal_cols

    return removal_cols(db)


def live_mirror_sql(db) -> str:
    """For public_consultations, which has no marks of its own: agency consultations are copies of
    economy_items rows under initiative_id '99' + id (scripts/sync_agency_consultations), so a copy
    of a marked row is not served either. TRUE when there is nothing to filter on."""
    from api.v2._removed_column import live_where

    live = live_where(db, "m")
    if not live:
        return "TRUE"
    # NOT EXISTS, not NOT IN: with NOT IN a row whose initiative_id is NULL would vanish as soon
    # as any consultation is marked.
    return ("NOT EXISTS (SELECT 1 FROM economy_items m WHERE m.item_type = 'consultation' "
            "AND public_consultations.initiative_id = '99' || m.id::text "
            f"AND NOT ({' AND '.join(live)}))")
