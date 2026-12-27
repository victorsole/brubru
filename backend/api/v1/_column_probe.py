"""Does the database have these columns yet? So a route works before and after its migration."""
from __future__ import annotations

from sqlalchemy import inspect
from sqlalchemy.orm import Session

_present: set[tuple] = set()


def has_columns(db: Session, table: str, *columns: str) -> bool:
    """True once every column exists. Only a yes is remembered (per database), so applying the
    migration is picked up by a running process."""
    bind = db.get_bind()
    key = (str(bind.url), id(bind), table, columns)
    if key in _present:
        return True
    names = {c["name"] for c in inspect(db.connection()).get_columns(table)}
    if not set(columns) <= names:
        return False
    _present.add(key)
    return True
