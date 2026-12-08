"""
/api/v1/specialised/transparency-register — EU Transparency Register
(interest representatives / lobbyists).

Backed by eu_transparency_register, populated daily from
transparency-register.europa.eu/odplastorganisationxml_en. ~17,247
active organisations as of May 2026.

Endpoints:
    GET /api/v1/specialised/transparency-register              — list with filters
    GET /api/v1/specialised/transparency-register/categories   — registration_category counts
    GET /api/v1/specialised/transparency-register/{code}       — single organisation detail with body
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.database import get_db
from models.user import User

from ._body import body_threshold_param, deprecated_body
from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope
from ._row_dates import row_updated

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/specialised/transparency-register", tags=["v1-specialised-ec-databases"])


# ----------------------------- response shapes -----------------------------


class TrListItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    identification_code: str
    original_name: Optional[str] = None
    acronym: Optional[str] = None
    registration_category: Optional[str] = None
    head_office_country: Optional[str] = None
    head_office_city: Optional[str] = None
    website_url: Optional[str] = None
    ep_accredited_number: Optional[int] = None
    members_fte: Optional[float] = None
    costs_max: Optional[float] = None
    registration_date: Optional[datetime] = None
    last_update_date: Optional[datetime] = None
    public_url: Optional[str] = None
    in_register: bool = Field(True, description="True while the organisation is in the register's latest daily file. False once it has left.")
    removed_from_register_at: Optional[datetime] = Field(None, description="Export date of the first official daily file without this organisation. Null while it is registered.")
    has_body: bool = False
    # 5 mandatory Brubru v1 datapoints (public_url already present above).
    body_txt: Optional[str] = Field(None, description="Plain-text composition: name + acronym + category + country + city + FTE + costs + dates.")
    body_html: Optional[str] = Field(None, description="HTML composition of the same fields.")
    document_date: Optional[date] = Field(None, description="Registration date (date-only).")
    creation_date: Optional[datetime] = Field(None, description="Last update of this registrant (alias of last_update_date).")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


class AccreditedPerson(BaseModel):
    """A person holding a European Parliament access pass for a registered organisation."""
    model_config = ConfigDict(populate_by_name=True)

    id: int
    first_name: str
    last_name: str
    org_identification_code: str
    org_name: Optional[str] = None
    accreditation_start_date: Optional[date] = None
    accreditation_end_date: Optional[date] = None
    in_file: bool = Field(True, description="True while the person is in the register's latest accredited-persons file.")
    removed_from_file_at: Optional[datetime] = Field(None, description="Export date of the first daily file without this accreditation. Null while it is listed.")
    self: Optional[str] = Field(None, description="The organisation this person is accredited for.")
    public_url: Optional[str] = Field(None, description="The organisation's page on the Transparency Register.")
    body_txt: Optional[str] = None
    body_html: Optional[str] = None
    document_date: Optional[date] = Field(None, description="Start date of the accreditation.")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first saw this accreditation in the file.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync.")


class TrDetail(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    identification_code: str
    registration_date: Optional[datetime] = None
    last_update_date: Optional[datetime] = None

    original_name: Optional[str] = None
    acronym: Optional[str] = None
    entity_form: Optional[str] = None
    website_url: Optional[str] = None
    registration_category: Optional[str] = None

    head_office_address: Optional[str] = None
    head_office_post_code: Optional[str] = None
    head_office_city: Optional[str] = None
    head_office_country: Optional[str] = None
    head_office_phone: Optional[str] = None

    eu_office_address: Optional[str] = None
    eu_office_post_code: Optional[str] = None
    eu_office_city: Optional[str] = None
    eu_office_country: Optional[str] = None
    eu_office_phone: Optional[str] = None

    goals: Optional[str] = None
    eu_legislative_proposals: Optional[str] = None
    communication_activities: Optional[str] = None
    intergroup_activities: Optional[str] = None
    info_members: Optional[str] = None
    is_member_of: Optional[str] = None
    organisation_members: Optional[str] = None
    interest_represented: Optional[str] = None
    complementary_info: Optional[str] = None

    members_100_percent: Optional[int] = None
    members_50_percent: Optional[int] = None
    members_total: Optional[float] = None
    members_fte: Optional[float] = None
    ep_accredited_number: Optional[int] = None

    financial_year_start: Optional[date] = None
    financial_year_end: Optional[date] = None
    costs_min: Optional[float] = None
    costs_max: Optional[float] = None
    grants_total: Optional[float] = None
    intermediaries_costs: Optional[float] = None
    new_organisation: Optional[bool] = None

    levels_of_interest: list[str] = Field(default_factory=list)
    interests: list[str] = Field(default_factory=list)

    public_url: Optional[str] = None
    in_register: bool = Field(True, description="True while the organisation is in the register's latest daily file. False once it has left.")
    removed_from_register_at: Optional[datetime] = Field(None, description="Export date of the first official daily file without this organisation. Null while it is registered.")
    accredited_persons: list[AccreditedPerson] = Field(default_factory=list, description="Persons currently holding a European Parliament access pass for this organisation, from the register's daily accredited-persons file.")

    has_body: bool = False
    body_html: Optional[str] = None
    body_txt: Optional[str] = None
    body_source: Optional[str] = None
    body: Optional[str] = Field(None, description="DEPRECATED: always null since 16 Oct 2026 (it repeated body_txt). Read body_txt / body_html.")
    fetched_at: Optional[datetime] = None
    # 5 mandatory Brubru v1 datapoints (public_url already present above).
    document_date: Optional[date] = Field(None, description="Registration date.")
    creation_date: Optional[datetime] = Field(None, description="When Brubru last refreshed this row (alias of fetched_at).")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


class CategoryCount(BaseModel):
    registration_category: Optional[str]
    organisations: int
    ep_passes: int
    median_costs_max: Optional[float] = None


# ----------------------------- list -----------------------------


@router.get(
    "",
    response_model=PaginatedResponse[TrListItem],
    summary="EU Transparency Register (lobbyists / interest representatives)",
    description="""**What it does**
Returns organisations registered in the EU Transparency Register — the interest representatives (lobbyists, NGOs, trade unions, professional associations, think tanks, law firms, churches, etc.) who declare lobbying activity towards the European Commission and the European Parliament. Sourced from the daily public XML at `transparency-register.europa.eu/odplastorganisationxml_en` (~17,247 active organisations).

**When to use it**
- Journalists / researchers tracking who lobbies on what.
- Compliance teams running counterparty due diligence on stakeholders.
- Mapping the EU political-influence landscape by category, country or interest area.

**Input**
- `country` (string, optional) — head-office country (free-text match, case-insensitive).
- `category` (string, optional) — registration category (e.g. "Trade unions and professional associations", "Companies & groups", "NGOs"). Use the `/categories` endpoint to see all available values.
- `interest` (string, optional) — case-insensitive substring search on the `interests` array (matches policy areas like "Climate action", "Digital economy and society", "Trade").
- `q` (string, optional) — full-text search on organisation name + acronym.
- `min_fte` (float, optional) — minimum lobbyists full-time-equivalent (active staff).
- `min_costs` (float, optional) — minimum declared annual lobbying costs (lower bound).
- `ep_accredited_only` (bool, optional) — true to return only orgs with at least one EP-accredited pass.
- `register_status` (string, default `registered`) — `registered` returns the organisations in the register's latest daily file; `left` returns those that have left it (with `removed_from_register_at`); `all` returns both.
- `limit` (int, 1–200, default 50), `page` (int, default 1).
- `body_threshold` (int, default 500) — kept for contract parity; the list endpoint never embeds the body.

**Try it**
```
GET /api/v1/specialised/transparency-register?country=BELGIUM&interest=climate&min_fte=1
```

**You get back**
A paginated envelope of `TrListItem` rows: identification code, name, acronym, category, head-office country/city, website, EP-accredited count, FTE, costs ceiling, registration / update timestamps, public URL, plus `in_register` and `removed_from_register_at` (the export date of the first official daily file without the organisation). `updated_date` moves only when the organisation's record changed or it left or rejoined the register. The register publishes no email addresses, so none are served.

**Data freshness**
Synced once per day at 04:00 UTC from Joint Transparency Register XML (transparency-register.europa.eu). Daily XML dump from the Joint Secretariat.
""",
)
async def list_tr(
    request: Request,
    country: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    interest: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    min_fte: Optional[float] = Query(None),
    min_costs: Optional[float] = Query(None),
    ep_accredited_only: Optional[bool] = Query(None),
    register_status: Literal["registered", "left", "all"] = Query("registered", description="registered (default) = in the register's latest daily file; left = no longer in it; all = both."),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    body_threshold: int = Depends(body_threshold_param),  # parity
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TrListItem]:
    where: list[str] = []
    params: dict = {}
    if register_status == "registered":
        where.append("removed_from_register_at IS NULL")
    elif register_status == "left":
        where.append("removed_from_register_at IS NOT NULL")
    if country:
        where.append("UPPER(head_office_country) = UPPER(:country)"); params["country"] = country
    if category:
        where.append("registration_category ILIKE :category"); params["category"] = f"%{category}%"
    if interest:
        where.append("EXISTS (SELECT 1 FROM unnest(interests) i WHERE i ILIKE :interest)")
        params["interest"] = f"%{interest}%"
    if q:
        where.append("(original_name ILIKE :q OR acronym ILIKE :q)")
        params["q"] = f"%{q}%"
    if min_fte is not None:
        where.append("members_fte >= :min_fte"); params["min_fte"] = min_fte
    if min_costs is not None:
        where.append("costs_max >= :min_costs"); params["min_costs"] = min_costs
    if ep_accredited_only:
        where.append("ep_accredited_number > 0")
    where_sql = "WHERE " + " AND ".join(where) if where else ""

    total = int(db.execute(
        text(f"SELECT COUNT(*) FROM eu_transparency_register {where_sql}"), params
    ).scalar() or 0)

    offset = (page - 1) * limit
    rows = db.execute(
        text(f"""
            SELECT identification_code, original_name, acronym, registration_category,
                   head_office_country, head_office_city, website_url,
                   ep_accredited_number, members_fte, costs_max,
                   registration_date, last_update_date, public_url, has_body,
                   removed_from_register_at, updated_at
              FROM eu_transparency_register
              {where_sql}
             ORDER BY costs_max DESC NULLS LAST, original_name, id
             LIMIT :limit OFFSET :offset
        """),
        {**params, "limit": limit, "offset": offset},
    ).mappings().all()

    def _tr_body(r):
        import html as _html
        name = r.get("original_name") or r["identification_code"]
        lines = [name]
        parts_html = [f"<h2>{_html.escape(name)}</h2>"]
        for k, v in [
            ("Identification code", r["identification_code"]),
            ("Acronym", r.get("acronym")),
            ("Category", r.get("registration_category")),
            ("Country", r.get("head_office_country")),
            ("City", r.get("head_office_city")),
            ("Website", r.get("website_url")),
            ("EP-accredited representatives", r.get("ep_accredited_number")),
            ("Lobbyists (FTE)", r.get("members_fte")),
            ("Max declared costs", r.get("costs_max")),
            ("Registered", r.get("registration_date")),
            ("Last updated", r.get("last_update_date")),
            ("Left the register", r.get("removed_from_register_at")),
        ]:
            if v is None or v == "": continue
            lines.append(f"{k}: {v}")
            parts_html.append(f"<p><strong>{_html.escape(k)}:</strong> {_html.escape(str(v))}</p>")
        return "\n".join(lines), "<article>" + "".join(parts_html) + "</article>"

    items = []
    for r in rows:
        bt, bh = _tr_body(r)
        rd = r.get("registration_date")
        items.append(TrListItem(
            identification_code=r["identification_code"],
            original_name=r.get("original_name"),
            acronym=r.get("acronym"),
            registration_category=r.get("registration_category"),
            head_office_country=r.get("head_office_country"),
            head_office_city=r.get("head_office_city"),
            website_url=r.get("website_url"),
            ep_accredited_number=r.get("ep_accredited_number"),
            members_fte=float(r["members_fte"]) if r.get("members_fte") is not None else None,
            costs_max=float(r["costs_max"]) if r.get("costs_max") is not None else None,
            registration_date=rd,
            last_update_date=r.get("last_update_date"),
            public_url=r.get("public_url"),
            in_register=r.get("removed_from_register_at") is None,
            removed_from_register_at=r.get("removed_from_register_at"),
            has_body=False,
            body_txt=bt,
            body_html=bh,
            document_date=rd.date() if hasattr(rd, "date") and rd else None,
            creation_date=r.get("last_update_date"),
            updated_date=row_updated(r),
        ))

    return build_envelope(
        items=items, total=total, page=page, limit=limit,
        op_core_title="EU Transparency Register",
        op_core_type="Interest representative",
        op_core_identifier=str(request.url),
        op_core_referenced_by=[
            "/api/v1/specialised/transparency-register/{code}",
            "/api/v1/specialised/transparency-register/categories",
        ],
    )


# ----------------------------- categories meta -----------------------------


@router.get(
    "/categories",
    response_model=list[CategoryCount],
    summary="Registration-category breakdown with EP-pass and costs aggregates",
    description="""**What it does**
Returns each `registration_category` with the number of organisations currently in the register (those that have left are not counted), the total EP-accredited passes for that category, and the median of declared maximum lobbying costs. Useful for high-level dashboards.

**When to use it**
- Building a category picker.
- Quick comparative view of which categories spend the most.

**Input**
None.

**Try it**
```
GET /api/v1/specialised/transparency-register/categories
```

**You get back**
A flat list of `CategoryCount` objects sorted by organisation count descending.

**Data freshness**
Synced once per day at 04:00 UTC from Joint Transparency Register XML (transparency-register.europa.eu). Daily XML dump from the Joint Secretariat.
""",
)
async def list_categories(
    request: Request,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> list[CategoryCount]:
    rows = db.execute(text(
        """
        SELECT registration_category,
               COUNT(*) AS organisations,
               COALESCE(SUM(ep_accredited_number), 0) AS ep_passes,
               PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY costs_max) AS median_costs
          FROM eu_transparency_register
         WHERE removed_from_register_at IS NULL
         GROUP BY registration_category
         ORDER BY organisations DESC
        """
    )).mappings().all()
    return [
        CategoryCount(
            registration_category=r["registration_category"],
            organisations=int(r["organisations"]),
            ep_passes=int(r["ep_passes"] or 0),
            median_costs_max=(float(r["median_costs"]) if r.get("median_costs") is not None else None),
        )
        for r in rows
    ]


# ----------------------------- accredited persons -----------------------------

_PERSON_SELECT = """
        SELECT id, org_identification_code, org_name, first_name, last_name,
               accreditation_start_date, accreditation_end_date, removed_from_file_at,
               first_seen, last_updated
          FROM eu_transparency_register_accredited_persons
"""
_REGISTER_PAGE = "https://transparency-register.europa.eu/search-detail_en?id={code}"


def _person_item(r) -> AccreditedPerson:
    import html as _html
    name = f"{r['first_name']} {r['last_name']}"
    org = r.get("org_name") or r["org_identification_code"]
    lines = [name, f"Accredited to the European Parliament for: {org}",
             f"Organisation identification code: {r['org_identification_code']}"]
    if r.get("accreditation_start_date"):
        lines.append(f"Accreditation start: {r['accreditation_start_date']}")
    if r.get("accreditation_end_date"):
        lines.append(f"Accreditation end: {r['accreditation_end_date']}")
    if r.get("removed_from_file_at"):
        lines.append(f"No longer in the register's file since: {r['removed_from_file_at']}")
    body_html = ("<article><h2>" + _html.escape(name) + "</h2>"
                 + "".join(f"<p>{_html.escape(line)}</p>" for line in lines[1:]) + "</article>")
    return AccreditedPerson(
        id=r["id"],
        first_name=r["first_name"],
        last_name=r["last_name"],
        org_identification_code=r["org_identification_code"],
        org_name=r.get("org_name"),
        accreditation_start_date=r.get("accreditation_start_date"),
        accreditation_end_date=r.get("accreditation_end_date"),
        in_file=r.get("removed_from_file_at") is None,
        removed_from_file_at=r.get("removed_from_file_at"),
        self=f"/api/v2/transparency-register/{r['org_identification_code']}",
        public_url=_REGISTER_PAGE.format(code=r["org_identification_code"]),
        body_txt="\n".join(lines),
        body_html=body_html,
        document_date=r.get("accreditation_start_date"),
        creation_date=r.get("first_seen"),
        updated_date=r.get("last_updated"),
    )


@router.get(
    "/accredited-persons",
    response_model=PaginatedResponse[AccreditedPerson],
    summary="People holding a European Parliament access pass for a registered organisation",
    description="""**What it does**
Returns the persons accredited to enter the European Parliament on behalf of an organisation in the EU Transparency Register: first name, last name, the organisation, and the start and end date of the accreditation. Sourced from the register's official daily accredited-persons file.

**When to use it**
- Seeing who actually represents an organisation in the Parliament.
- Finding which organisation a named lobbyist is accredited for.
- Following new and ended accreditations day by day.

**Input**
- `organisation` (string, optional) — the organisation's identification code (e.g. `880143435725-46`).
- `q` (string, optional) — case-insensitive search on the person's first or last name, or the organisation's name.
- `status` (string, default `current`) — `current` returns the accreditations in the latest daily file; `ended` returns those no longer in it; `all` returns both.
- `updated_from`, `updated_to` (datetime, optional) — only records changed inside this window, for incremental sync.
- `limit` (int, 1 to 200, default 50), `page` (int, default 1).

**Try it**
```
GET /api/v1/specialised/transparency-register/accredited-persons?q=european%20consumer
```

**You get back**
A paginated envelope of persons, each with name, organisation code and name, accreditation dates, `in_file`, `removed_from_file_at`, a `self` link to the organisation, and the standard fields (`public_url` = the organisation's page on the register, `body_txt`, `body_html`, `document_date`, `updated_date`). The register publishes no email address or other contact detail for these persons, so none are served.

**Data freshness**
Read once per day from the register's accredited-persons file (transparency-register.europa.eu).
""",
)
async def list_accredited_persons(
    request: Request,
    organisation: Optional[str] = Query(None, description="Organisation identification code."),
    q: Optional[str] = Query(None, description="Search on the person's name or the organisation's name."),
    status: Literal["current", "ended", "all"] = Query("current", description="current (default) = in the latest daily file; ended = no longer in it; all = both."),
    updated_from: Optional[datetime] = Query(None, description="Only records changed at or after this moment."),
    updated_to: Optional[datetime] = Query(None, description="Only records changed at or before this moment."),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AccreditedPerson]:
    where: list[str] = []
    params: dict = {}
    if status == "current":
        where.append("removed_from_file_at IS NULL")
    elif status == "ended":
        where.append("removed_from_file_at IS NOT NULL")
    if organisation:
        where.append("org_identification_code = :organisation"); params["organisation"] = organisation
    if q:
        where.append("((first_name || ' ' || last_name) ILIKE :q OR org_name ILIKE :q)")
        params["q"] = f"%{q}%"
    if updated_from:
        where.append("last_updated >= :updated_from"); params["updated_from"] = updated_from
    if updated_to:
        where.append("last_updated <= :updated_to"); params["updated_to"] = updated_to
    where_sql = "WHERE " + " AND ".join(where) if where else ""
    total = int(db.execute(
        text(f"SELECT COUNT(*) FROM eu_transparency_register_accredited_persons {where_sql}"), params
    ).scalar() or 0)
    rows = db.execute(
        text(_PERSON_SELECT + f" {where_sql} ORDER BY last_name, first_name, id LIMIT :limit OFFSET :offset"),
        {**params, "limit": limit, "offset": (page - 1) * limit},
    ).mappings().all()
    return build_envelope(
        items=[_person_item(r) for r in rows], total=total, page=page, limit=limit,
        updated_from=updated_from, updated_to=updated_to,
        op_core_title="EU Transparency Register: accredited persons",
        op_core_type="Accredited person",
        op_core_identifier=str(request.url),
        op_core_referenced_by=["/api/v1/specialised/transparency-register/{code}"],
    )


# ----------------------------- detail -----------------------------


@router.get(
    "/{code}",
    response_model=TrDetail,
    summary="Single organisation in the Transparency Register (full record + body)",
    description="""**What it does**
Returns the full record for one registered organisation: head and EU offices, lobbying activities (free text), declared interests, financial data (closed-year costs and grants), EP-accredited passes, and the composed body fields combining all the substantive free-text declarations into a single readable article.

**When to use it**
- Compliance / KYC workflows.
- Investigative journalism.
- Generating an organisation profile.

**Input**
- `code` (path) — Transparency Register identification code (e.g. `880143435725-46`).
- `body_threshold` (int, default 500) — minimum char length of `body_text` to flag `has_body=True`.

**Try it**
```
GET /api/v1/specialised/transparency-register/880143435725-46
```

**You get back**
A `TrDetail` object with all stored fields plus body_html / body_text composed from goals + EU legislative proposals + communication activities + intergroup activities + member info + structure + complementary info. `in_register` is false and `removed_from_register_at` is set when the organisation has left the register (the record Brubru last saw is still returned). `accredited_persons` lists the persons currently holding a European Parliament access pass for it. The register publishes no email addresses, so none are served.

**Data freshness**
Synced once per day at 04:00 UTC from Joint Transparency Register XML (transparency-register.europa.eu). Daily XML dump from the Joint Secretariat.
""",
)
async def get_tr(
    request: Request,
    code: str = Path(..., description="Transparency Register identification code, e.g. 880143435725-46."),
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> TrDetail:
    row = db.execute(text(
        "SELECT * FROM eu_transparency_register WHERE identification_code = :code LIMIT 1"
    ), {"code": code}).mappings().first()
    if not row:
        raise HTTPException(
            status_code=404,
            detail={"error": f"Organisation '{code}' not found.", "reason_code": "not_found"},
        )

    body_text = row.get("body_text")
    has_body_at_threshold = bool(body_text and len(body_text) >= body_threshold)
    persons = db.execute(text(_PERSON_SELECT + """
         WHERE org_identification_code = :code AND removed_from_file_at IS NULL
         ORDER BY last_name, first_name, id
    """), {"code": code}).mappings().all()

    return TrDetail(
        identification_code=row["identification_code"],
        registration_date=row.get("registration_date"),
        last_update_date=row.get("last_update_date"),
        original_name=row.get("original_name"),
        acronym=row.get("acronym"),
        entity_form=row.get("entity_form"),
        website_url=row.get("website_url"),
        registration_category=row.get("registration_category"),
        head_office_address=row.get("head_office_address"),
        head_office_post_code=row.get("head_office_post_code"),
        head_office_city=row.get("head_office_city"),
        head_office_country=row.get("head_office_country"),
        head_office_phone=row.get("head_office_phone"),
        eu_office_address=row.get("eu_office_address"),
        eu_office_post_code=row.get("eu_office_post_code"),
        eu_office_city=row.get("eu_office_city"),
        eu_office_country=row.get("eu_office_country"),
        eu_office_phone=row.get("eu_office_phone"),
        goals=row.get("goals"),
        eu_legislative_proposals=row.get("eu_legislative_proposals"),
        communication_activities=row.get("communication_activities"),
        intergroup_activities=row.get("intergroup_activities"),
        info_members=row.get("info_members"),
        is_member_of=row.get("is_member_of"),
        organisation_members=row.get("organisation_members"),
        interest_represented=row.get("interest_represented"),
        complementary_info=row.get("complementary_info"),
        members_100_percent=row.get("members_100_percent"),
        members_50_percent=row.get("members_50_percent"),
        members_total=float(row["members_total"]) if row.get("members_total") is not None else None,
        members_fte=float(row["members_fte"]) if row.get("members_fte") is not None else None,
        ep_accredited_number=row.get("ep_accredited_number"),
        financial_year_start=row.get("financial_year_start"),
        financial_year_end=row.get("financial_year_end"),
        costs_min=float(row["costs_min"]) if row.get("costs_min") is not None else None,
        costs_max=float(row["costs_max"]) if row.get("costs_max") is not None else None,
        grants_total=float(row["grants_total"]) if row.get("grants_total") is not None else None,
        intermediaries_costs=float(row["intermediaries_costs"]) if row.get("intermediaries_costs") is not None else None,
        new_organisation=row.get("new_organisation"),
        levels_of_interest=row.get("levels_of_interest") or [],
        interests=row.get("interests") or [],
        public_url=row.get("public_url"),
        in_register=row.get("removed_from_register_at") is None,
        removed_from_register_at=row.get("removed_from_register_at"),
        accredited_persons=[_person_item(p) for p in persons],
        has_body=has_body_at_threshold,
        body_html=row.get("body_html"),
        body_txt=body_text,
        body_source=row.get("body_source"),
        body=deprecated_body(body_text, row.get("body_html")),
        fetched_at=row.get("fetched_at"),
        # 5 mandatory datapoints
        document_date=row.get("registration_date").date() if hasattr(row.get("registration_date"), "date") and row.get("registration_date") else None,
        creation_date=row.get("fetched_at") or row.get("last_update_date"),
        updated_date=row_updated(row),
    )
