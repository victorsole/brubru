"""
/api/v1/consultations/* — EC Have Your Say consultation feedback.

Reference endpoint for the Data Provider API. Wraps the existing
HaveYourSayFeedbackClient and returns data in the canonical
PaginatedResponse envelope.
"""

from core.identifiers import PkInt
import logging
import re
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from ._enum_filter import enum_choice
from api.v1._date_bounds import UpperBoundDatetime
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from core.database import get_db
from models.public_consultation import PublicConsultation
from models.user import User

from ._body import (
    DEFAULT_HAS_BODY_THRESHOLD,
    body_threshold_param,
    compose_html_from_sections,
    deprecated_body,
)
from ._row_dates import row_updated

# What document_date serves (15 Oct 2026): the publication date. A Have Your Say initiative's
# first publication; an agency consultation, which has no separate one, the day it opened.
# Filters and the default order use the same value.
_DOCUMENT_DATE = func.coalesce(PublicConsultation.published_date, PublicConsultation.start_date)


def _feedback_period(r):
    """(opens, closes): the current feedback period, which the nightly sync keeps, or when it
    has none (a closed initiative) the last one that took feedback. Never one of each."""
    if r.start_date or r.end_date:
        return r.start_date, r.end_date
    return getattr(r, "feedback_start_date", None), getattr(r, "feedback_end_date", None)
from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope
from core.identifiers import resolve_row
from api.v1._pagination import stable

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/consultations", tags=["v1-consultations"])


def _derive_feedback_url(portal_url: Optional[str], stored: Optional[str] = None) -> Optional[str]:
    """Return the public 'submit feedback' URL for a Have Your Say initiative.

    Stored value wins when present. Otherwise derive from the portal URL —
    the canonical pattern is: replace the trailing ``_en`` of the initiative
    page with ``/feedback_en``. Verified across the EC HYS portal: every
    open initiative exposes the feedback page at this URL (HTTP 200), even
    when the consultation row in our DB has feedback_url=NULL.
    """
    if stored:
        return stored
    if not portal_url:
        return None
    if portal_url.endswith("_en"):
        return portal_url[:-3] + "/feedback_en"
    if portal_url.endswith("/"):
        return portal_url + "feedback_en"
    return portal_url + "/feedback_en"


def _normalise_date(raw) -> Optional[str]:
    """Normalise upstream HYS date to ISO-8601 'YYYY-MM-DDTHH:MM:SSZ'.

    Upstream ranges from 'YYYY/MM/DD HH:MM:SS' to 'YYYY-MM-DD' to datetime objects.
    """
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.strftime("%Y-%m-%dT%H:%M:%SZ")
    s = str(raw).strip()
    if not s:
        return None
    s = s.replace("/", "-")
    m = re.match(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})", s)
    if m:
        return f"{m.group(1)}T{m.group(2)}Z"
    m = re.match(r"(\d{4}-\d{2}-\d{2})$", s)
    if m:
        return f"{m.group(1)}T00:00:00Z"
    return s


class FeedbackItem(BaseModel):
    feedback_id: Optional[str] = None
    date: Optional[str] = None  # upstream format varies; pass through as string
    user_type: Optional[str] = None
    organisation: Optional[str] = None
    author_name: Optional[str] = None
    country: Optional[str] = None
    language: Optional[str] = None
    company_size: Optional[str] = None
    transparency_register_number: Optional[str] = None
    # Body fields — Stage 1: HYS API gives us the short feedback text; we
    # surface it as body_text. body_html stays None because HYS does not
    # provide HTML rendering through the allFeedback endpoint. Stage 2
    # (deferred) would fetch each feedback's detail page for full HTML.
    has_body: bool = False
    body_html: Optional[str] = None
    body_txt: Optional[str] = None
    # Deprecated: always null since 16 Oct 2026 (it repeated body_txt); the key stays
    # until the next major version.
    text: Optional[str] = None
    attachments: list = Field(default_factory=list)
    public_url: Optional[str] = None


class FeedbackAggregates(BaseModel):
    """Summary aggregates exposed alongside the items list."""

    consultation_id: Optional[str] = None
    initiative_id: str
    publication_id: int
    title: Optional[str] = None
    portal_url: Optional[str] = None
    feedback_url: Optional[str] = None
    summary_total: int
    by_user_type: dict = Field(default_factory=dict)
    by_country: dict = Field(default_factory=dict)


class FeedbackEnvelope(PaginatedResponse[FeedbackItem]):
    """Response envelope + aggregates. Partners get analytics + detail in one call."""

    aggregates: FeedbackAggregates


@router.get(
    "/by-initiative/{initiative_id}/feedback",
    response_model=FeedbackEnvelope,
    summary="Stakeholder feedback on a HaveYourSay consultation — live, paginated, with aggregates",
    description="""**What it does**
Returns the stakeholder feedback submitted to the EC HaveYourSay portal for one initiative, plus summary aggregates (totals per country, per stakeholder type) in the same payload — so you get analytics + detail in a single round-trip.

**When to use it**
For consultation-tracking work: "who submitted feedback on the housing-crisis call?", "what's the country breakdown of responses to the AI Act?", or "which industry associations have weighed in?". The aggregates give you the macro view; the paginated feedback array gives you per-response detail.

**Input**
- `initiative_id` (path) — numeric initiative ID. Slug-style call-for-evidence IDs return 422 — only initiatives that accept feedback have numeric IDs.
- Pagination + filter params for the feedback list.

**Try it**
```
GET /api/v1/consultations/by-initiative/13693/feedback?limit=10
```

**You get back**
A `FeedbackEnvelope` extending the standard paginated response, with an additional `aggregates` field carrying totals_by_country, totals_by_stakeholder_type, and overall counts. Each feedback row carries the submitter org/individual, country, stakeholder type, position summary, attachment URLs, and submission date.

**Data freshness**
Live pass-through to the EC HaveYourSay portal, with a 6-hour in-process cache. Feedback closes when the consultation window ends; once closed, the dataset is stable (cache TTL is purely about reducing upstream load).""",
)
async def get_feedback_by_initiative(
    request: Request,
    initiative_id: PkInt,
    limit: int = Query(50, ge=1, le=100, description="Items per page (default 50, max 100)"),
    page: int = Query(1, ge=1),
    country: Optional[str] = Query(None, min_length=3, max_length=3),
    user_type: Optional[str] = Query(None),
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> FeedbackEnvelope:
    from services.api_clients.have_your_say_feedback_client import (
        get_have_your_say_feedback_client,
    )

    consultation = (
        db.query(PublicConsultation)
        .filter(PublicConsultation.initiative_id == str(initiative_id))
        .first()
    )

    client = get_have_your_say_feedback_client()
    try:
        # Fetch more than we strictly need for the page so the client cache warms
        # but still cap at 100. Pagination here is intentionally bounded.
        items = await client.fetch_feedback(
            initiative_id,
            limit=limit,
            country=country,
            user_type=user_type,
        )
        summary = await client.get_summary_counts(initiative_id)
    except Exception as exc:  # noqa: BLE001
        logger.error(f"[v1] HYS feedback fetch failed for initiative {initiative_id}: {exc}")
        raise HTTPException(
            status_code=502,
            detail={
                "error": "upstream_error",
                "detail": "Upstream EU Have Your Say portal temporarily unavailable",
                "source": "have-your-say",
            },
        )

    total = int(summary.get("total", 0))
    if consultation is None and not total and not items:
        raise HTTPException(status_code=404, detail={
            "error": f"Consultation initiative_id={initiative_id} not found", "reason_code": "not_found",
            "resource": "consultation", "id": str(initiative_id)})

    data = []
    for it in items:
        body_text = it.short_text or None
        has_body = bool(body_text and len(body_text.strip()) >= body_threshold)
        data.append(FeedbackItem(
            feedback_id=str(it.feedback_id) if it.feedback_id is not None else None,
            date=_normalise_date(it.date),
            user_type=it.user_type,
            organisation=it.organisation,
            author_name=it.author_name,
            country=it.country,
            language=it.language,
            company_size=it.company_size,
            transparency_register_number=it.transparency_register_number,
            has_body=has_body,
            body_html=None,  # Stage 2 (deferred): per-feedback HTML fetch
            body_txt=body_text,
            text=None,  # deprecated alias, kept as a key only
            attachments=it.attachments,
            public_url=it.public_url,
        ))

    envelope = build_envelope(
        data,
        total=total,
        page=page,
        limit=limit,
        detail_level="Full",
    )
    # Surface rate-limit headers for successful responses
    return FeedbackEnvelope(
        **envelope.model_dump(),
        aggregates=FeedbackAggregates(
            consultation_id=str(consultation.id) if consultation else None,
            initiative_id=str(initiative_id),
            publication_id=initiative_id,
            title=consultation.title if consultation else None,
            portal_url=consultation.portal_url if consultation else None,
            feedback_url=_derive_feedback_url(
                getattr(consultation, "portal_url", None) if consultation else None,
                getattr(consultation, "feedback_url", None) if consultation else None,
            ),
            summary_total=total,
            by_user_type=summary.get("by_user_type", {}),
            by_country=summary.get("by_country", {}),
        ),
    )


# ============================================================================
# Consultations LIST endpoint (W1 P0 — Thursday brief 1.9)
# ============================================================================


class ConsultationItem(BaseModel):
    id: str
    initiative_id: str
    title: str
    short_title: Optional[str] = None
    description: Optional[str] = None
    consultation_type: Optional[str] = None
    status: Optional[str] = None
    dg_responsible: Optional[str] = None
    policy_areas: list = Field(default_factory=list)
    start_date: Optional[date] = Field(
        None, description="When feedback opens or opened: the current feedback period or, for a "
                          "closed initiative, the last period that took feedback.")
    end_date: Optional[date] = Field(None, description="When that same feedback period closes or closed.")
    published_date: Optional[date] = Field(
        None, description="When the initiative was first published on Have your say (its earliest "
                          "publication at the Commission's own API). Null for an agency consultation "
                          "and for an initiative not yet published.")
    feedback_count: int = 0
    portal_url: Optional[str] = None
    feedback_url: Optional[str] = None
    com_references: list = Field(default_factory=list)
    celex_numbers: list = Field(default_factory=list, description="Not filled: always empty for consultations (15 Oct 2026). com_references carries the Commission documents an initiative names.")
    last_updated: Optional[datetime] = None
    # Body fields — Stage 1 composer. Wraps description / full_description /
    # objectives / target_group / outcome_summary as semantic HTML <article>.
    # Stage 2 (deferred) will replace this with the byte-identical HYS body
    # div captured by a re-scrape pass.
    has_body: bool = False
    body_html: Optional[str] = None
    body_txt: Optional[str] = None
    # The five contracted datapoints. Until 1 October 2026 this model carried none
    # of the three below, so /api/v2/commission/consultations returned public_url
    # and document_date as null on EVERY row while the portal link and the opening
    # date sat on the same item under other names. GovClipping reported the sibling
    # case on who-is-who the same day; this is the same defect one layer up.
    public_url: Optional[str] = Field(
        None, description="The consultation's page on Have your say (its portal_url).")
    document_date: Optional[date] = Field(
        None, description="The date the consultation was published: a Have your say initiative's "
                          "first publication (published_date); an agency consultation, which has no "
                          "separate one, the day it opened. Never the date Brubru stored it, which "
                          "is creation_date.")
    creation_date: Optional[datetime] = Field(
        None, description="When Brubru first captured this consultation.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


def _consultation_body(r: PublicConsultation, threshold: int = DEFAULT_HAS_BODY_THRESHOLD):
    """Compose body_html / body_text / has_body from PublicConsultation columns."""
    sections = [
        ("Description", r.description),
        ("Full description", r.full_description),
        ("Objectives", r.objectives),
        ("Target group", r.target_group),
        ("Outcome summary", r.outcome_summary),
    ]
    return compose_html_from_sections(sections, threshold=threshold)


@router.get(
    "",
    response_model=PaginatedResponse[ConsultationItem],
    summary="EC HaveYourSay consultations + calls for evidence — open, upcoming, closed, outcome-published",
    description="""**What it does**
Returns the EC's public consultations from HaveYourSay (ec.europa.eu/info/law/better-regulation/have-your-say) — public consultations, calls for evidence, feedback periods, roadmaps, and inception initiatives. Each row carries the initiative_id, title, status, consultation type, the policy area, the responsible DG, the open + close dates, and the URLs to the consultation page + feedback summary.

**When to use it**
For advocacy planning — find open consultations to submit feedback on, track upcoming ones for your sector, or audit which DGs are most consultation-heavy. For per-consultation stakeholder feedback (who responded and what they said), follow up with `/by-initiative/{id}/feedback`.

**Input**
- `q` — substring on title + description.
- `status` — `open` / `upcoming` / `closed` / `outcome_published` / `withdrawn`.
- `consultation_type` — `public_consultation` / `call_for_evidence` / `initiative`.
- Date + DG filters as standard.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/consultations?status=open&consultation_type=public_consultation
GET /api/v1/consultations?q=AI%20Act
```

**You get back**
A `PaginatedResponse[ConsultationItem]` envelope. Each item carries `initiative_id` (numeric), `title`, `status`, `consultation_type`, `responsible_dg`, `policy_area`, `open_date`, `close_date`, `feedback_count`, `outcome_summary`, plus the 5 envelope-level datapoints.

**Data freshness**
Synced once per day at 04:00 UTC (daily tier) from ec.europa.eu/info/law/better-regulation/have-your-say. Consultations open and close on known schedules; daily sync is sufficient.""",
)
async def list_consultations(
    request: Request,
    q: Optional[str] = Query(None, description="Substring match on title + description"),
    status: Optional[str] = Query(None, description="open | upcoming | closed | outcome_published | withdrawn"),
    consultation_type: Optional[str] = Query(None, description="public_consultation | call_for_evidence | initiative"),
    dg_responsible: Optional[str] = Query(None, description="DG code, e.g. CNECT, JUST"),
    policy_area: Optional[str] = Query(None, description="Single policy area tag"),
    published_from: Optional[date] = Query(None, description="document_date >= value"),
    published_to: Optional[date] = Query(None),
    published_end: Optional[date] = Query(None, description="Alias of published_to. 422 if both differ."),
    updated_from: Optional[datetime] = Query(None, description="last_updated >= value. Returns rows ordered by last_updated desc when set."),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    updated_end: Optional[UpperBoundDatetime] = Query(None, description="Alias of updated_to. 422 if both differ."),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ConsultationItem]:
    if published_end and published_to and published_end != published_to:
        raise HTTPException(status_code=422, detail={
            "error": f"Conflicting upper-bound parameters: published_to={published_to} and published_end={published_end}.",
            "reason_code": "conflicting_params",
        })
    if published_end and not published_to:
        published_to = published_end
    if published_from and published_to and published_from > published_to:
        raise HTTPException(status_code=422, detail={
            "error": f"Invalid date range: published_from={published_from} is after published_to={published_to}.",
            "reason_code": "invalid_date_range",
        })
    if updated_end and updated_to and updated_end != updated_to:
        raise HTTPException(status_code=422, detail={
            "error": f"Conflicting upper-bound parameters: updated_to={updated_to} and updated_end={updated_end}.",
            "reason_code": "conflicting_params",
        })
    if updated_end and not updated_to:
        updated_to = updated_end

    query = db.query(PublicConsultation)
    filters = []
    if status:
        filters.append(PublicConsultation.status == enum_choice(PublicConsultation.status, status, "status"))
    if consultation_type:
        filters.append(PublicConsultation.consultation_type == enum_choice(PublicConsultation.consultation_type, consultation_type, "consultation_type"))
    if dg_responsible:
        filters.append(PublicConsultation.dg_responsible == dg_responsible.upper())
    if policy_area:
        filters.append(PublicConsultation.policy_areas.any(policy_area))
    if published_from:
        filters.append(_DOCUMENT_DATE >= published_from)
    if published_to:
        filters.append(_DOCUMENT_DATE <= published_to)
    if updated_from:
        filters.append(PublicConsultation.last_updated >= updated_from)
    if updated_to:
        filters.append(PublicConsultation.last_updated <= updated_to)
    if q:
        like = f"%{q}%"
        filters.append(or_(PublicConsultation.title.ilike(like), PublicConsultation.description.ilike(like)))
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    if updated_from or updated_to:
        order_col = PublicConsultation.last_updated.desc().nullslast()
    else:
        order_col = _DOCUMENT_DATE.desc().nullslast()
    rows = stable(query.order_by(order_col)).offset((page - 1) * limit).limit(limit).all()

    data = []
    for r in rows:
        body_html, body_text, has_body = _consultation_body(r, threshold=body_threshold)
        data.append(ConsultationItem(
            id=str(r.id),
            initiative_id=r.initiative_id,
            title=r.title,
            short_title=r.short_title,
            description=r.description,
            consultation_type=r.consultation_type.value if hasattr(r.consultation_type, "value") else (str(r.consultation_type) if r.consultation_type else None),
            status=r.status.value if hasattr(r.status, "value") else (str(r.status) if r.status else None),
            dg_responsible=r.dg_responsible,
            policy_areas=list(r.policy_areas or []),
            start_date=_feedback_period(r)[0],
            published_date=r.published_date,
            end_date=_feedback_period(r)[1],
            feedback_count=int(r.feedback_count or 0),
            portal_url=r.portal_url,
            feedback_url=_derive_feedback_url(r.portal_url, r.feedback_url),
            com_references=list(r.com_references or []),
            celex_numbers=list(r.celex_numbers or []),
            last_updated=r.last_updated,
            has_body=has_body,
            body_html=body_html,
            body_txt=body_text,
            public_url=r.portal_url,
            document_date=r.published_date or r.start_date,
            creation_date=getattr(r, "first_seen", None),
            updated_date=row_updated(r),
        ))

    return build_envelope(
        data, total=total, page=page, limit=limit,
        published_from=published_from, published_to=published_to,
        updated_from=updated_from, updated_to=updated_to,
    )


@router.get(
    "/{initiative_id}",
    response_model=ConsultationItem,
    summary="Look up one HaveYourSay consultation by its initiative_id — full description + dates",
    description="""**What it does**
Returns a single HaveYourSay consultation / call for evidence by its initiative_id. Includes the full description (objectives, scope, target group, outcome summary), dates, responsible DG, status, plus the composed body for embedding.

**When to use it**
After locating a consultation via the list endpoint, use this for the full record — particularly when drafting a feedback submission and you need the consultation's stated objectives + scope in front of you.

**Input**
- `initiative_id` (path) — numeric initiative ID (e.g. `13693`). Always numeric — the underlying table has a CHECK constraint that forbids non-numeric values.

**Try it**
```
GET /api/v1/consultations/13693
GET /api/v1/consultations/13687
```

**You get back**
A single `ConsultationItem` (same shape as the list endpoint's `data[i]`), or HTTP 404 with `reason_code: not_found`.

**Data freshness**
Same as the list endpoint — synced once per day at 04:00 UTC.""",
)
async def get_consultation_detail(
    initiative_id: str,
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> ConsultationItem:
    r = resolve_row(db, PublicConsultation, initiative_id, natural_keys=("initiative_id",))
    if not r:
        raise HTTPException(status_code=404, detail={
            "error": f"Consultation initiative_id={initiative_id} not found",
            "reason_code": "not_found",
            "resource": "consultation",
            "id": initiative_id,
        })
    body_html, body_text, has_body = _consultation_body(r, threshold=body_threshold)
    return ConsultationItem(
        id=str(r.id),
        initiative_id=r.initiative_id,
        title=r.title,
        short_title=r.short_title,
        description=r.description,
        consultation_type=r.consultation_type.value if hasattr(r.consultation_type, "value") else (str(r.consultation_type) if r.consultation_type else None),
        status=r.status.value if hasattr(r.status, "value") else (str(r.status) if r.status else None),
        dg_responsible=r.dg_responsible,
        policy_areas=list(r.policy_areas or []),
        start_date=_feedback_period(r)[0],
        published_date=r.published_date,
        end_date=_feedback_period(r)[1],
        feedback_count=int(r.feedback_count or 0),
        portal_url=r.portal_url,
        feedback_url=_derive_feedback_url(r.portal_url, r.feedback_url),
        com_references=list(r.com_references or []),
        celex_numbers=list(r.celex_numbers or []),
        last_updated=r.last_updated,
        public_url=r.portal_url,
        document_date=r.published_date or r.start_date,
        creation_date=getattr(r, "first_seen", None),
        updated_date=row_updated(r),
        has_body=has_body,
        body_html=body_html,
        body_txt=body_text,
    )
