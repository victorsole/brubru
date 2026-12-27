"""
/api/v1/general-publications — EU general publications (Publications Office).

Backed by ``eu_general_publications`` (migration 114), ingested by
``scripts/sync_general_publications.py`` from the EU SPARQL endpoint (Cellar
works of resource-type PUB_GEN: brochures, reports, studies).
"""
from __future__ import annotations
from datetime import date, datetime
from typing import Optional
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, literal_column, or_
from sqlalchemy.orm import Session
from core.database import get_db
from models.general_publication import EuGeneralPublication
from models.user import User
from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope
from api.v1._pagination import stable
from ._column_probe import has_columns
from ._change_window import UpperBoundDatetime, orm_order, orm_window, validate_window

router = APIRouter(prefix="/general-publications", tags=["v1-general-publications"])


class GeneralPublicationItem(BaseModel):
    id: str
    publication_id: str
    cellar_uri: Optional[str] = None
    title: str
    public_url: Optional[str] = None
    body_txt: Optional[str] = None
    body_html: Optional[str] = None
    document_date: Optional[date] = Field(None, description="Publication date.")
    creation_date: Optional[datetime] = None
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


def _change_column(db: Session):
    """`last_updated` once migration 350 is applied, else None."""
    if not has_columns(db, "eu_general_publications", "last_updated"):
        return None
    return literal_column("eu_general_publications.last_updated", DateTime(timezone=True))


def _to_item(r: EuGeneralPublication, changed: Optional[datetime] = None) -> GeneralPublicationItem:
    return GeneralPublicationItem(
        id=str(r.id), publication_id=r.publication_id, cellar_uri=r.cellar_uri, title=r.title,
        public_url=r.public_url, body_txt=r.body_txt, body_html=r.body_html,
        document_date=r.publication_date, creation_date=r.first_seen, updated_date=changed)


@router.get(
    "",
    response_model=PaginatedResponse[GeneralPublicationItem],
    summary="EU general publications — brochures, reports and studies",
    description="""**What it does**
Returns the EU Publications Office's general publications (Cellar resource type PUB_GEN): reports, studies and brochures, and also newsletters, factsheets and infographics. Each has its title, publication date and read/download page.

**When to use it**
To search the EU's catalogue of general (non-legal) publications across all policy areas.

**Input**
- `q` — substring search over the title.
- `published_from`, `published_to` — bound on the publication date.
- `created_from`, `created_to`: when Brubru first recorded the item (a bare date as `_to` covers the whole day).
- `updated_from`, `updated_to`: when the item last changed. A re-sync that finds the same content does not move it.
- `order`: `updated_asc`, `updated_desc`, `created_asc`, `created_desc`; default newest publication first. Use `updated_asc` to page an incremental window.
- `limit` (default 25, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/general-publications?q=artificial+intelligence
```

**You get back**
A `PaginatedResponse[GeneralPublicationItem]` with the five envelope datapoints filled (`public_url` = the publication page, `document_date` = publication date, `creation_date`, `updated_date`). `body_txt` is the text of the publication where it has been read from the PDF, otherwise a short description with the link.

**Data freshness**
Read from the Publications Office (Cellar). Titles in English; works without an English title are not listed. Every publication Cellar lists is read from January 2026; publications dated earlier are a partial selection."""
)
async def list_general_publications(
    request: Request,
    q: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    created_from: Optional[datetime] = Query(None),
    created_to: Optional[UpperBoundDatetime] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    order: Optional[str] = Query(None, pattern="^(updated|created)_(asc|desc)$"),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[GeneralPublicationItem]:
    window = validate_window(created_from, created_to, updated_from, updated_to)
    changed = _change_column(db)
    # Before migration 350 the last change known is when the row was written, which is also
    # what the migration backfills.
    updated_col = changed if changed is not None else EuGeneralPublication.first_seen
    query = orm_window(db.query(EuGeneralPublication), window, EuGeneralPublication.first_seen, updated_col)
    if q:
        query = query.filter(EuGeneralPublication.title.ilike(f"%{q}%"))
    if published_from:
        query = query.filter(EuGeneralPublication.publication_date >= published_from)
    if published_to:
        query = query.filter(EuGeneralPublication.publication_date <= published_to)
    total = query.count()
    sync = orm_order(order, EuGeneralPublication.first_seen, updated_col,
                     EuGeneralPublication.id) if order else None
    ordered = query.order_by(*sync) if sync else query.order_by(EuGeneralPublication.publication_date.desc().nullslast())
    # With the change column each row is (publication, changed); without it, the publication.
    rows = (stable(ordered).add_columns(*([changed] if changed is not None else []))
            .offset((page - 1) * limit).limit(limit).all())
    items = [_to_item(*r) if changed is not None else _to_item(r) for r in rows]
    return build_envelope(items, total=total, page=page, limit=limit,
                          published_from=published_from, published_to=published_to,
                          updated_from=window["updated_from"], updated_to=window["updated_to"],
                          op_core_title="EU general publications", op_core_type="EU publication",
                          op_core_identifier=str(request.url))


@router.get(
    "/{item_id}",
    response_model=GeneralPublicationItem,
    summary="One EU general publication by id",
    description="""**What it does**
Returns one general publication.

**When to use it**
After a list call, to read one item again.

**Input**
The item's `id`, or its `publication_id` (the Publications Office identifier).

**Try it**
```
GET /api/v1/general-publications/{id}
```

**You get back**
The same fields as a list item. 404 with `reason_code: not_found` if there is no such publication.""",
)
async def get_general_publication(item_id: str, user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db)) -> GeneralPublicationItem:
    match = [EuGeneralPublication.publication_id == item_id]
    try:
        match.append(EuGeneralPublication.id == UUID(item_id))
    except ValueError:
        pass  # not an id; a non-UUID must be a 404, not a database error
    changed = _change_column(db)
    query = db.query(EuGeneralPublication).filter(or_(*match))
    row = (query.add_columns(changed) if changed is not None else query).first()
    if row is None:
        raise HTTPException(status_code=404, detail={"reason_code": "not_found", "message": f"No publication with id {item_id}"})
    return _to_item(*row) if changed is not None else _to_item(row)
