"""/eesc/opinions and /cor/opinions from the Publications Office registers (27 Dec 2026).

They served the committees' web pages out of economy_items: 158 and 29 rows, none dated, while
eu_eesc_opinions and eu_cor_opinions held the adopted opinions, dated, and only
/advisory-opinions read them. An id that economy_items issued still answers, with that record.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Query, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from api.v1._change_window import (SYNC_ORDERS, SYNC_PARAMS_DOC, UpperBoundDatetime, sql_order,
                                   sql_window, validate_window)
from api.v1._deps import api_user_with_rate_limit
from api.v1._envelope import PaginatedResponse, build_envelope
from api.v1._row_dates import row_updated
from api.v2.economy_endpoints import EconomyItem, _get_item
from core.database import get_db
from core.identifiers import PkInt
from services.retention import FLOOR

SINCE = date.fromisoformat(FLOOR)
_ORDERS = {"recent": "document_date DESC NULLS LAST, id DESC", "oldest": "document_date ASC, id ASC",
           "title": "title ASC, id ASC"}
_TABLES = {"eesc": ("eu_eesc_opinions", "eesc_url"), "cor": ("eu_cor_opinions", "cor_url")}


class CommitteeOpinion(EconomyItem):
    celex: Optional[str] = None
    related_celex: Optional[str] = None
    own_initiative: Optional[bool] = None


def _midnight(value) -> Optional[datetime]:
    if value is None:
        return None
    day = date.fromisoformat(str(value)[:10])
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def _item(r, body_code: str, with_body: bool) -> CommitteeOpinion:
    return CommitteeOpinion(
        id=r.id, body_code=body_code, item_type="opinion",
        title=(r.title or "").strip() or f"CELEX {r.celex}",
        summary=None, source_kind="cellar", public_url=r.public_url,
        body_txt=r.body_text if with_body else None, body_html=r.body_html if with_body else None,
        document_date=_midnight(r.document_date), creation_date=r.created_at, updated_date=row_updated(r),
        celex=r.celex, related_celex=r.related_celex, own_initiative=r.own_initiative,
    )


def _columns(body_code: str, with_body: bool) -> str:
    own = _TABLES[body_code][1]
    bodies = "body_text, body_html" if with_body else "NULL AS body_text, NULL AS body_html"
    return (f"id, celex, title, coalesce({own}, eurlex_url) AS public_url, document_date, created_at, "
            f"updated_at, related_celex, own_initiative, {bodies}")


def list_opinions(db: Session, body_code: str, *, q, since, until, order, page, limit, include_body, window):
    table = _TABLES[body_code][0]
    # A corrigendum is not an opinion; its id still opens it.
    where = ["document_date >= :floor", "celex NOT LIKE '%R(%'"]
    params: dict = {"floor": max(since or SINCE, SINCE), "limit": limit, "offset": (page - 1) * limit}
    if until:
        where.append("document_date <= :until")
        params["until"] = until
    for n, word in enumerate((q or "").split()):
        where.append(f"(lower(coalesce(title, '')) LIKE :q{n} OR lower(coalesce(body_text, '')) LIKE :q{n})")
        params[f"q{n}"] = f"%{word.lower()}%"
    sql_window(where, params, window, "created_at", "updated_at")
    order_sql = sql_order(order, "created_at", "updated_at") or _ORDERS[order]
    clause = " AND ".join(where)
    total = db.execute(text(f"SELECT count(*) FROM {table} WHERE {clause}"), params).scalar() or 0
    rows = db.execute(text(f"SELECT {_columns(body_code, include_body)} FROM {table} WHERE {clause} "
                           f"ORDER BY {order_sql} LIMIT :limit OFFSET :offset"), params).fetchall()
    return [_item(r, body_code, include_body) for r in rows], total


def get_opinion(db: Session, body_code: str, item_id: int):
    table = _TABLES[body_code][0]
    r = db.execute(text(f"SELECT {_columns(body_code, True)} FROM {table} WHERE id = :id"), {"id": item_id}).fetchone()
    if r:
        return _item(r, body_code, True)
    old = _get_item(db, body_code, "opinion", item_id)      # an id issued before 27 Dec 2026
    return CommitteeOpinion(**old.model_dump()) if old else None


def count_opinions(db: Session, body_code: str) -> int:
    return list_opinions(db, body_code, q=None, since=None, until=None, order="recent", page=1, limit=1,
                         include_body=False, window={})[1]


def _list_doc(name: str, code: str, celex: str) -> str:
    return f"""**What it does**
The opinions of the {name} adopted since {SINCE.year}, newest first, from the Publications Office: on
referral and on its own initiative. Resolutions and corrigenda are not listed.

**When to use it**
To follow what the committee has said on EU legislation. `/advisory-opinions/{code}` lists the same
opinions, since {SINCE.year}, with the rapporteur and session. An opinion still being drafted is not
here until it is published.

**Input**
- `q`: words to find in the title or the text.
- `since` / `until` (YYYY-MM-DD; `from` / `to` accepted): the opinion's date.
- `order`: recent (default), oldest, title, or a sync order.
- `include_body` (default false), `page`, `limit` (default 20, max 100).
{SYNC_PARAMS_DOC}

**Try it**
```
GET /api/v2/{code}/opinions?since=2026-01-01
```

**You get back**
Items with `id`, `self`, `title`, `celex` (such as {celex}), `related_celex`, `own_initiative`,
`document_date`, `creation_date`, `updated_date`, `public_url` and, on request, `body_txt` /
`body_html`. Not every opinion has its text yet: it is null where it has not been read."""


def _item_doc(name: str, code: str) -> str:
    return f"""**What it does**
One {name} opinion with its full text where held.

**When to use it**
After a list call, to read one opinion.

**Input**
`item_id`: the `id` from the list. An id this route gave before 27 December 2026 still answers,
with the record from the committee's web page that it pointed to.

**Try it**
```
GET /api/v2/{code}/opinions/{{item_id}}
```

**You get back**
The five datapoints, `title`, `celex`, `related_celex`, `own_initiative`. 404 with
`reason_code: not_found` when no opinion has that id."""


def add_opinion_routes(router, body_code: str, name: str) -> None:
    """Add the two opinion routes to a single-body folder, and count them in its directory."""
    def list_ep(
        request: Request,
        db: Session = Depends(get_db),
        user=Depends(api_user_with_rate_limit),
        q: Optional[str] = Query(None),
        since: Optional[date] = Query(None),
        until: Optional[date] = Query(None),
        from_: Optional[date] = Query(None, alias="from", include_in_schema=False),
        to: Optional[date] = Query(None, include_in_schema=False),
        created_from: Optional[datetime] = Query(None),
        created_to: Optional[UpperBoundDatetime] = Query(None),
        updated_from: Optional[datetime] = Query(None),
        updated_to: Optional[UpperBoundDatetime] = Query(None),
        order: str = Query("recent"),
        page: int = Query(1, ge=1),
        limit: int = Query(20, ge=1, le=100),
        include_body: bool = Query(False),
    ):
        if order not in _ORDERS and order not in SYNC_ORDERS:
            raise HTTPException(status_code=400, detail=f"order must be one of {sorted(_ORDERS) + list(SYNC_ORDERS)}")
        window = validate_window(created_from, created_to, updated_from, updated_to)
        items, total = list_opinions(db, body_code, q=q, since=since or from_, until=until or to, order=order,
                                     page=page, limit=limit, include_body=include_body, window=window)
        return build_envelope(items, total, page, limit,
                              updated_from=window["updated_from"], updated_to=window["updated_to"])

    def detail_ep(item_id: PkInt, request: Request, db: Session = Depends(get_db),
                  user=Depends(api_user_with_rate_limit)):
        item = get_opinion(db, body_code, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail={
                "reason_code": "not_found", "message": f"No opinion with id {item_id} ({name})"})
        return item

    detail_ep.brubru_item_key = (body_code, "opinion")
    tag = f"v2-{body_code}"
    router.add_api_route("/opinions", list_ep, methods=["GET"], tags=[tag],
                         response_model=PaginatedResponse[CommitteeOpinion],
                         summary=f"{name}: opinions since {SINCE.year} (newest first)",
                         description=_list_doc(name, body_code, "52026" + ("AE" if body_code == "eesc" else "AR") + "NNNN"))
    router.add_api_route("/opinions/{item_id}", detail_ep, methods=["GET"], tags=[tag],
                         response_model=CommitteeOpinion, summary=f"{name}: one opinion (full text)",
                         description=_item_doc(name, body_code))

    directory = next(r for r in router.routes if r.path == router.prefix)
    router.routes.remove(directory)
    listing = directory.endpoint

    def directory_ep(request: Request, db: Session = Depends(get_db), user=Depends(api_user_with_rate_limit)):
        bodies = listing(request, db, user)
        for body in bodies:
            body.item_counts["opinion"] = count_opinions(db, body_code)
        return bodies

    router.add_api_route("", directory_ep, methods=["GET"], tags=[tag], response_model=directory.response_model,
                         summary=directory.summary, description=directory.description)
