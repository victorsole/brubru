"""A 500 answer never carries the text of the exception that caused it (B120).

About 200 handlers raise HTTPException(500, detail=f"... {e}"); a database error's text holds the SQL and
its parameters. Rather than trust each one, the application's HTTPException handler looks at
the exception being handled when it was raised: when its text is in the detail of a 5xx, or a SQL
statement is in the detail of any answer, the detail is logged and sent cut where that text starts, with
the kind of error in its place. A detail that carries no exception text passes unchanged,
and so does the wording of our own exceptions (our_own_message).
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

_SQL_MARKERS = ("[sql:", "[parameters:", "psycopg2.", "sqlalche.me", "(psycopg")


def public_reason(exc: BaseException) -> str:
    """What a client may be told about a failure: the kind of error, never its text."""
    return type(exc).__name__


def fixed_message(kind: str = "") -> str:
    return ("Something went wrong on our side" + (f" ({kind})" if kind else "")
            + ". Try again; if it persists, write to hello@beresol.eu.")


def _texts(cause: BaseException):
    seen = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        for value in (cause, getattr(cause, "orig", None), *cause.args):
            if isinstance(value, (str, BaseException)):
                text = str(value).strip()
                if len(text) >= 4:
                    yield text, type(cause).__name__
        cause = cause.__cause__ or cause.__context__


_BACKEND = Path(__file__).resolve().parents[1]
_OUR_CODE = tuple(str(_BACKEND / d) + os.sep for d in ("api", "core", "services", "models", "schemas", "scripts"))
_OUR_PACKAGES = ("api", "core", "services", "models", "schemas", "scripts")
_TRACE_MARKERS = ("traceback (most recent call last)", 'file "')


def our_own_message(cause: BaseException | None) -> bool:
    """A message we wrote ourselves: one of our exception classes, or a ValueError / RuntimeError raised
    in our code, whose text holds no SQL, no traceback and no other exception's text."""
    if cause is None:
        return False
    if type(cause).__module__.split(".")[0] not in _OUR_PACKAGES:
        if type(cause) not in (ValueError, RuntimeError):
            return False
        tb = cause.__traceback__
        while tb is not None and tb.tb_next is not None:
            tb = tb.tb_next
        if tb is None or not tb.tb_frame.f_code.co_filename.startswith(_OUR_CODE):
            return False
    said = str(cause).lower()
    if any(marker in said for marker in _SQL_MARKERS + _TRACE_MARKERS):
        return False
    inner = cause.__cause__ or cause.__context__
    return not any(text.lower() in said for text, _ in _texts(inner))


def scrub(value, texts: list[tuple[str, str]], cause_kind: str):
    """`value` (a detail: text, dict or list) with each string cut where the exception text or SQL starts.

    The handler's own words and keys stay: "Export failed: <the text>" answers "Export failed (ValueError)"."""
    if isinstance(value, dict):
        return {k: scrub(v, texts, cause_kind) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(v, texts, cause_kind) for v in value]
    if not isinstance(value, str):
        return value
    low = value.lower()
    if any(marker in low for marker in _SQL_MARKERS):
        return fixed_message(cause_kind)                      # the statement's words can precede the marker
    found = []
    for text, kind in texts:
        for form in (text, repr(text)[1:-1]):
            at = value.find(form[:24])                        # 24: a handler may truncate what it sends
            if at >= 0:
                found.append((at, kind))
    if not found:
        return value
    at, kind = min(found)
    said = value[:at].rstrip(" :-([{'\"")
    return f"{said} ({kind})" if said else fixed_message(kind)


def redacted(request, exc: StarletteHTTPException) -> StarletteHTTPException:
    """`exc` as it may be sent. Called by the application's one HTTPException handler (api/v1/_errors.py)."""
    cause = exc.__cause__ or exc.__context__
    texts = list(_texts(cause)) if exc.status_code >= 500 and not our_own_message(cause) else []
    detail = scrub(exc.detail, texts, type(cause).__name__ if cause else "")
    if detail == exc.detail:
        return exc
    logger.error("[ERROR] %s %s answered %s: %s", request.method, request.url.path, exc.status_code, exc.detail)
    return StarletteHTTPException(exc.status_code, detail, headers=exc.headers)
