"""
/api/v1/who-is-who/* — the EU interinstitutional directory (Who is Who).

Backed by ``who_is_who_departments`` + ``who_is_who_officials`` (migrations 113, 234, 328),
ingested by ``scripts/sync_who_is_who.py`` from the EU SPARQL endpoint.

    /who-is-who/departments  every organisational unit of the EU directory, with parent, type, names, contacts
    /who-is-who/officials    every post held (name, position, unit, start date, role, work contacts)
"""

from __future__ import annotations

from core.identifiers import PkUuid
from datetime import date, datetime
from typing import Dict, Optional, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import and_, false, or_
from sqlalchemy.orm import Session

from core.database import get_db
from models.who_is_who import WhoIsWhoDepartment, WhoIsWhoOfficial
from models.user import User

from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope
from ._change_window import SYNC_FIELDS_DOC, SYNC_PARAMS_DOC, UpperBoundDatetime, orm_order, orm_window, validate_window
from api.v1._pagination import stable

departments_router = APIRouter(prefix="/who-is-who/departments", tags=["v1-who-is-who-departments"])
officials_router = APIRouter(prefix="/who-is-who/officials", tags=["v1-who-is-who-officials"])


def _DESC(what, when, inp, gives, example) -> str:
    return f"""**What it does**
{what}

**When to use it**
{when}

**Input**
{inp}

**Try it**
```
{example}
```

**You get back**
{gives} The five envelope datapoints are filled (`public_url` = the Who is Who page, `body_txt`/`body_html` composed, `document_date` = null, `creation_date`).

**Data freshness**
Synced from the EU SPARQL endpoint (the structured EU Whoiswho directory). Bodies composed at ingest."""


class WhoIsWhoContact(BaseModel):
    emails: List[str] = Field(default_factory=list, description="Email addresses, as the EU directory publishes them.")
    phones: List[str] = Field(default_factory=list, description="Phone numbers, as published (international format).")
    address: Optional[str] = Field(None, description="One line: office, building, street, postcode and town, country code.")
    homepages: List[str] = Field(default_factory=list, description="Web pages and accounts the directory lists.")


class WhoIsWhoDepartmentItem(BaseModel):
    id: str
    uri: Optional[str] = Field(None, description="The unit's identifier in the EU directory (an identifier, not a page).")
    mnemonic: Optional[str] = None
    name: str
    names: Dict[str, str] = Field(default_factory=dict, description="The unit's name in every language the directory gives, by two-letter code.")
    unit_type: Optional[str] = Field(None, description="Directorate-General, directorate, unit, sector, cabinet, delegation... Null where the directory gives only a number.")
    unit_type_code: Optional[str] = Field(None, description="The directory's code for the type, always given when it has one.")
    parent_id: Optional[str] = Field(None, description="The `id` of the unit this one belongs to, for walking the organisation chart.")
    institution_uri: Optional[str] = None
    official_count: int = Field(0, description="Posts held in this unit itself (not in the units below it).")
    contact: Optional[WhoIsWhoContact] = Field(None, description="The unit's emails, phones, address and web pages. Null when the directory gives none.")
    public_url: Optional[str] = None
    body_txt: Optional[str] = None
    body_html: Optional[str] = None
    document_date: Optional[date] = None
    creation_date: Optional[datetime] = Field(None, description="When Brubru first recorded this unit.")
    updated_date: Optional[datetime] = Field(None, description="When this unit's record last changed. A re-sync with the same content does not move it.")
    removed_date: Optional[datetime] = Field(None, description="When the unit stopped appearing in the EU directory. Null while listed.")


class WhoIsWhoOfficialItem(BaseModel):
    id: str
    name: str
    honorific: Optional[str] = None
    position: Optional[str] = None
    department: Optional[str] = None
    mnemonic: Optional[str] = None
    institution_uri: Optional[str] = None
    person_uri: Optional[str] = Field(
        None,
        description=(
            "The Publications Office's internal identifier for this person, as returned "
            "by its SPARQL directory. An IDENTIFIER, not an address: it returns 404 both "
            "as a web page and under `Accept: application/rdf+xml`, so do not follow it. "
            "Use `public_url` for the person's actual page."
        ),
    )
    public_url: Optional[str] = Field(
        None,
        description=(
            "The official's own page on EU Whoiswho. Until 1 October 2026 this was built "
            "from the full dotted mnemonic ('EDPS.EDPB.LCE'), which 404s, and the 13,238 "
            "officials with no mnemonic got the bare directory search page instead of "
            "themselves. It is now the person page, which exists for all 18,377."
        ),
    )
    body_txt: Optional[str] = None
    body_html: Optional[str] = None
    document_date: Optional[date] = None
    creation_date: Optional[datetime] = Field(None, description="When Brubru first recorded this official.")
    updated_date: Optional[datetime] = Field(None, description="When this official's record last changed (position, department, name...). A re-sync with the same content does not move it.")
    removed_date: Optional[datetime] = Field(None, description="When the official stopped appearing in the EU directory. Null while listed.")
    uri: Optional[str] = Field(None, description="The post's identifier in the EU directory (an identifier, not a page).")
    department_id: Optional[str] = Field(None, description="The `id` of the unit, as /who-is-who/departments gives it.")
    start_date: Optional[date] = Field(None, description="When the official took up this post.")
    role: Optional[str] = Field(None, description="The capacity the post is held in, as the directory words it, e.g. 'Official (head of entity) (post in the official organisation chart)' or 'Member of the European Parliament'.")
    position_status: Optional[str] = Field(None, description="Assignment, Acting, Ad Interim or Handover.")
    description: Optional[str] = Field(None, description="What the post does, where the directory says (English).")
    contact: Optional[WhoIsWhoContact] = Field(None, description="The post's work email, phone, office address and web pages, as the EU directory publishes them. Null when it gives none.")


def _contact(c) -> Optional[WhoIsWhoContact]:
    return WhoIsWhoContact(**c) if c else None


def _to_dept(r: WhoIsWhoDepartment) -> WhoIsWhoDepartmentItem:
    return WhoIsWhoDepartmentItem(
        id=str(r.id), uri=r.org_uri, mnemonic=r.mnemonic, name=r.name, names=r.names or {},
        unit_type=r.unit_type, unit_type_code=r.unit_type_code, parent_id=str(r.parent_id) if r.parent_id else None,
        institution_uri=r.institution_uri, official_count=r.official_count or 0, contact=_contact(r.contact),
        public_url=r.public_url, body_txt=r.body_txt, body_html=r.body_html, document_date=None,
        creation_date=r.first_seen, updated_date=r.content_updated_at, removed_date=r.removed_at)


def _uuid_or_none(value: str):
    """A reference that is not an id matches nothing (an empty list), never a 500."""
    import uuid
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _to_official(r: WhoIsWhoOfficial) -> WhoIsWhoOfficialItem:
    return WhoIsWhoOfficialItem(
        id=str(r.id), name=r.name, honorific=r.honorific, position=r.position,
        department=r.department, mnemonic=r.mnemonic, institution_uri=r.institution_uri,
        person_uri=r.person_uri, public_url=r.public_url,
        body_txt=r.body_txt, body_html=r.body_html, document_date=None, creation_date=r.first_seen,
        updated_date=r.content_updated_at, removed_date=r.removed_at, uri=r.membership_uri,
        department_id=str(r.department_id) if r.department_id else None, start_date=r.start_date, role=r.role,
        position_status=r.position_status, description=r.description, contact=_contact(r.contact))


@departments_router.get(
    "",
    response_model=PaginatedResponse[WhoIsWhoDepartmentItem],
    summary="EU departments — every organisational unit of the EU institutions",
    description=_DESC(
        "Returns every organisational unit in the EU's official interinstitutional directory: Directorates-General, directorates, units, sectors, cabinets, delegations, services. Each comes with its code, type, the unit it belongs to (`parent_id`), its name in every language the directory gives, its contacts (emails, phones, address, web pages) and the number of posts held in it.",
        "To map the EU's organisational structure, walk a Directorate-General down to its units, resolve a department code, or find how to reach a unit.",
        "- `q` — substring search over department name / code.\n- `mnemonic` — exact department code (e.g. AGRI).\n- `parent_id` — the units directly under one unit.\n- `unit_type` — e.g. `Directorate-General`, `Unit`, `Cabinet`, `Delegation`.\n"
        + SYNC_PARAMS_DOC + " Also `created_desc`, `updated_desc`, `created_asc`; the default is `size` (most posts first).\n"
        "- `include_removed`: units that have left the directory are hidden by default; included, with `removed_date`, when you pass `include_removed=true` or an `updated_` window.\n"
        "- `limit` (default 25, max 100), `page`.",
        "A `PaginatedResponse[WhoIsWhoDepartmentItem]`. " + SYNC_FIELDS_DOC + " `removed_date` is set once a unit is no longer listed.",
        "GET /api/v1/who-is-who/departments?q=agriculture\nGET /api/v1/who-is-who/departments?unit_type=Directorate-General",
    ),
)
async def list_departments(
    request: Request,
    q: Optional[str] = Query(None),
    mnemonic: Optional[str] = Query(None),
    parent_id: Optional[str] = Query(None, description="The `id` of a unit: returns the units directly under it."),
    unit_type: Optional[str] = Query(None, description="Unit type as served in `unit_type` (case-insensitive), e.g. Unit, Directorate-General."),
    created_from: Optional[datetime] = Query(None, description="First recorded by Brubru on or after (ISO date or datetime)."),
    created_to: Optional[UpperBoundDatetime] = Query(None, description="First recorded on or before; a bare date covers the whole day."),
    updated_from: Optional[datetime] = Query(None, description="Record last changed on or after. The incremental-sync filter; includes departures."),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Record last changed on or before; a bare date covers the whole day."),
    include_removed: bool = Query(False, description="Include units no longer in the directory (always on when an updated_ window is given)."),
    order: str = Query("size", pattern="^(size|updated_asc|updated_desc|created_asc|created_desc)$",
                       description="size (default: most posts first) | updated_asc (use for incremental sync) | updated_desc | created_asc | created_desc."),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[WhoIsWhoDepartmentItem]:
    window = validate_window(created_from, created_to, updated_from, updated_to)
    query = orm_window(db.query(WhoIsWhoDepartment), window, WhoIsWhoDepartment.first_seen, WhoIsWhoDepartment.content_updated_at)
    if not (include_removed or window["updated_from"] or window["updated_to"]):
        query = query.filter(WhoIsWhoDepartment.removed_at.is_(None))
    f = []
    if q:
        like = f"%{q}%"
        f.append(or_(WhoIsWhoDepartment.name.ilike(like), WhoIsWhoDepartment.mnemonic.ilike(like)))
    if mnemonic:
        f.append(WhoIsWhoDepartment.mnemonic == mnemonic.upper())
    if parent_id:
        pid = _uuid_or_none(parent_id)
        f.append(WhoIsWhoDepartment.parent_id == pid if pid else false())
    if unit_type:
        f.append(WhoIsWhoDepartment.unit_type.ilike(unit_type))
    if f:
        query = query.filter(and_(*f))
    total = query.count()
    ordering = orm_order(order, WhoIsWhoDepartment.first_seen, WhoIsWhoDepartment.content_updated_at, WhoIsWhoDepartment.id) \
        or (WhoIsWhoDepartment.official_count.desc().nullslast(), WhoIsWhoDepartment.name)
    rows = stable(query.order_by(*ordering)).offset((page - 1) * limit).limit(limit).all()
    return build_envelope([_to_dept(r) for r in rows], total=total, page=page, limit=limit,
                          op_core_title="EU departments", op_core_type="EU department",
                          op_core_identifier=str(request.url))


@departments_router.get(
    "/{item_id}",
    response_model=WhoIsWhoDepartmentItem,
    summary="One EU department by id",
    description="Fetch a single EU department by the reference the list gives it. 404 with `reason_code: not_found` if absent.",
)
async def get_department(item_id: PkUuid, user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db)) -> WhoIsWhoDepartmentItem:
    row = db.query(WhoIsWhoDepartment).filter(WhoIsWhoDepartment.id == item_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail={"reason_code": "not_found", "message": f"No department with id {item_id}"})
    return _to_dept(row)


@officials_router.get(
    "",
    response_model=PaginatedResponse[WhoIsWhoOfficialItem],
    summary="EU officials — named officials with position and department",
    description=_DESC(
        "Returns every post held in the EU's official interinstitutional directory, across all EU institutions: the person, their position (job title), the unit (`department`, `department_id`), when they took it up, the capacity it is held in (`role`), what the post does where the directory says, and the post's work contacts (email, phone, office address) as the EU publishes them.",
        "To find who holds a position (e.g. the Director-General of a DG), list the people of a unit, or find how to reach an official.",
        "- `q` — substring search over the official's name.\n- `department` — substring match on the department name.\n- `department_id` — the posts of one unit, by its `id`.\n- `mnemonic` — exact department code.\n- `position` — substring match on the position / job title.\n"
        + SYNC_PARAMS_DOC + " Also `created_desc`, `updated_desc`, `created_asc`; the default is `name`.\n"
        "- `include_removed`: officials who have left the directory are hidden by default. They are included, with `removed_date` set, "
        "when you pass `include_removed=true` OR any `updated_from`/`updated_to`, so an incremental sync sees departures and can delete them.\n"
        "- `limit` (default 100, max 500), `page`.",
        "A `PaginatedResponse[WhoIsWhoOfficialItem]`. " + SYNC_FIELDS_DOC + " `removed_date` is set once an official is no longer listed.",
        "GET /api/v1/who-is-who/officials?position=Director-General&mnemonic=AGRI\nGET /api/v1/who-is-who/officials?updated_from=2026-09-21&order=updated_asc&limit=500",
    ),
)
async def list_officials(
    request: Request,
    q: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    department_id: Optional[str] = Query(None, description="The `id` of a unit: the posts held in it."),
    mnemonic: Optional[str] = Query(None),
    position: Optional[str] = Query(None),
    created_from: Optional[datetime] = Query(None, description="First recorded by Brubru on or after (ISO date or datetime)."),
    created_to: Optional[UpperBoundDatetime] = Query(None, description="First recorded on or before; a bare date covers the whole day."),
    updated_from: Optional[datetime] = Query(None, description="Record last changed on or after. The incremental-sync filter; includes departures."),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Record last changed on or before; a bare date covers the whole day."),
    include_removed: bool = Query(False, description="Include officials no longer in the directory (always on when an updated_ window is given)."),
    order: str = Query("name", pattern="^(name|updated_asc|updated_desc|created_asc|created_desc)$",
                       description="name (default) | updated_asc (use for incremental sync) | updated_desc | created_asc | created_desc."),
    limit: int = Query(100, ge=1, le=500, description="Items per page (default 100, max 500)."),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[WhoIsWhoOfficialItem]:
    window = validate_window(created_from, created_to, updated_from, updated_to)
    query = orm_window(db.query(WhoIsWhoOfficial), window, WhoIsWhoOfficial.first_seen, WhoIsWhoOfficial.content_updated_at)
    # A sync over an updated_ window must see departures, or it keeps them for ever.
    if not (include_removed or window["updated_from"] or window["updated_to"]):
        query = query.filter(WhoIsWhoOfficial.removed_at.is_(None))
    f = []
    if q:
        f.append(WhoIsWhoOfficial.name.ilike(f"%{q}%"))
    if department:
        f.append(WhoIsWhoOfficial.department.ilike(f"%{department}%"))
    if department_id:
        did = _uuid_or_none(department_id)
        f.append(WhoIsWhoOfficial.department_id == did if did else false())
    if mnemonic:
        f.append(WhoIsWhoOfficial.mnemonic == mnemonic.upper())
    if position:
        f.append(WhoIsWhoOfficial.position.ilike(f"%{position}%"))
    if f:
        query = query.filter(and_(*f))
    total = query.count()
    ordering = orm_order(order, WhoIsWhoOfficial.first_seen, WhoIsWhoOfficial.content_updated_at, WhoIsWhoOfficial.id) \
        or (WhoIsWhoOfficial.name, WhoIsWhoOfficial.id)
    rows = stable(query.order_by(*ordering)).offset((page - 1) * limit).limit(limit).all()
    return build_envelope([_to_official(r) for r in rows], total=total, page=page, limit=limit,
                          op_core_title="EU officials", op_core_type="EU official",
                          op_core_identifier=str(request.url))


@officials_router.get(
    "/{item_id}",
    response_model=WhoIsWhoOfficialItem,
    summary="One EU official by id",
    description="Fetch a single EU official by the reference the list gives it. 404 with `reason_code: not_found` if absent.",
)
async def get_official(item_id: PkUuid, user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db)) -> WhoIsWhoOfficialItem:
    row = db.query(WhoIsWhoOfficial).filter(WhoIsWhoOfficial.id == item_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail={"reason_code": "not_found", "message": f"No official with id {item_id}"})
    return _to_official(row)
