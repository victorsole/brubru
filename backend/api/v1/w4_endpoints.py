"""
W4 P2 endpoints — partner-grade surfaces for parliamentary-questions, meetings,
rsb-opinions, delegated/implementing acts, tris-notifications.

Tables created by migration 038. Scrapers queued; endpoints return empty
result sets until ingestion ships, but partners can integrate against the
stable surface today.
"""

import logging
import uuid as _uuid
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from ._change_window import orm_order
from ._enum_filter import enum_choice
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_
from sqlalchemy import cast as sa_cast
from sqlalchemy.dialects.postgresql import UUID as PG_UUID, array as pg_array
from sqlalchemy.orm import Session, defer

from core.database import get_db
from models.user import User
from models.w4_entities import (
    ParliamentaryQuestion, RSBOpinion, SecondaryAct, SecondaryActStatusEnum, TRISNotification,
    TransparencyMeeting,
)

from ._body import (
    strip_active_html,
    DEFAULT_HAS_BODY_THRESHOLD,
    body_from_pdf_text,
    body_threshold_param,
    deprecated_body,
)
from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope
from core.identifiers import resolve_row
from api.v1._date_bounds import UpperBoundDatetime
from api.v1._pagination import stable
from ._row_dates import row_created, row_updated

logger = logging.getLogger(__name__)

parl_q_router = APIRouter(prefix="/parliamentary-questions", tags=["v1-parliamentary-questions"])
meetings_router = APIRouter(prefix="/meetings", tags=["v1-meetings"])
rsb_router = APIRouter(prefix="/rsb-opinions", tags=["v1-rsb-opinions"])
delegated_router = APIRouter(prefix="/delegated-acts", tags=["v1-delegated-acts"])
implementing_router = APIRouter(prefix="/implementing-acts", tags=["v1-implementing-acts"])
tris_router = APIRouter(prefix="/tris-notifications", tags=["v1-tris-notifications"])


# ============================================================================
# /parliamentary-questions
# ============================================================================


class ParliamentaryQuestionItem(BaseModel):
    id: str
    question_reference: str
    question_type: str
    parliamentary_term: int = 10
    subject: str
    text_question: Optional[str] = None
    text_answer: Optional[str] = None
    submitted_date: Optional[date] = None
    answered_date: Optional[date] = None
    asking_mep_ids: list = Field(default_factory=list)
    asking_mep_names: list = Field(default_factory=list)
    answering_institution: Optional[str] = None
    answering_commissioner: Optional[str] = Field(None, description="The Member who answered, as the answer names them (\"Executive Vice-President Séjourné\"). Null when the answer names no one, as a Council reply does; the institution is in `answering_institution`.")
    committees: list = Field(default_factory=list, description="Not filled: always empty here (15 Oct 2026).")
    procedure_ref: Optional[str] = None
    related_celex: list = Field(default_factory=list, description="Not filled: always empty here (15 Oct 2026).")
    policy_areas: list = Field(default_factory=list, description="Not filled: always empty here (15 Oct 2026).")
    source_url: Optional[str] = None
    answer_url: Optional[str] = None
    last_updated: Optional[datetime] = None
    # Body fields composed from text_question + text_answer (typically
    # 1k-3k chars total when both populated). Semantic <article> with
    # "Question" + "Answer" sections.
    has_body: bool = False
    body_html: Optional[str] = None
    body_txt: Optional[str] = None
    # The 5 mandatory Brubru v1 datapoints. public_url is the doceo
    # question page (citizen-facing); document_date is the submission
    # date; creation_date is when Brubru first ingested the row.
    public_url: Optional[str] = Field(None, description="Citizen URL — alias of source_url (the doceo question page).")
    document_date: Optional[date] = Field(None, description="The question's submission date (alias of submitted_date).")
    creation_date: Optional[datetime] = Field(None, description="Time the row was first ingested (alias of last_updated for now).")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


def _parl_q_to_item(r, body_threshold: int = DEFAULT_HAS_BODY_THRESHOLD) -> ParliamentaryQuestionItem:
    from ._body import compose_html_from_sections
    body_html, body_text, has_body = compose_html_from_sections([
        ("Question", r.text_question),
        ("Answer", r.text_answer),
    ], threshold=body_threshold)
    return ParliamentaryQuestionItem(
        id=str(r.id),
        question_reference=r.question_reference,
        question_type=r.question_type.value if hasattr(r.question_type, "value") else str(r.question_type),
        parliamentary_term=int(r.parliamentary_term or 10),
        subject=r.subject,
        text_question=r.text_question,
        text_answer=r.text_answer,
        submitted_date=r.submitted_date,
        answered_date=r.answered_date,
        asking_mep_ids=list(r.asking_mep_ids or []),
        asking_mep_names=list(r.asking_mep_names or []),
        answering_institution=r.answering_institution,
        answering_commissioner=r.answering_commissioner,
        committees=list(r.committees or []),
        procedure_ref=r.procedure_ref,
        related_celex=list(r.related_celex or []),
        policy_areas=list(r.policy_areas or []),
        source_url=r.source_url,
        answer_url=r.answer_url,
        last_updated=r.last_updated,
        has_body=has_body,
        body_html=body_html,
        body_txt=body_text,
        # 5 mandatory datapoints
        public_url=r.source_url,
        document_date=r.submitted_date,
        creation_date=row_created(r),
        updated_date=row_updated(r),
    )


@parl_q_router.get(
    "",
    response_model=PaginatedResponse[ParliamentaryQuestionItem],
    summary="European Parliament questions to Commission, Council or ECB — with answers",
    description="""**What it does**
Returns parliamentary questions submitted by MEPs to the Commission, Council, or ECB — written questions, oral questions, priority questions, and Question Time. Each row includes the original question text, the answering institution's reply when published, the asking MEPs, the answering commissioner (when applicable), related procedure/CELEX cross-references, and the canonical citizen URL on doceo.

**When to use it**
To track what MEPs are asking on a given policy area, find the official Commission position on an emerging topic before formal legislation drops, or build a "what's been asked about X" timeline. The `procedure_ref` filter lets you scope to questions related to a specific legislative file.

**Input**
- `q` — substring search on subject + question text + answer text.
- `question_type` — `written` / `oral` / `priority` / `question_time`.
- `parliamentary_term` — integer (current: 10).
- `asking_mep_id` — filter to questions asked by a specific MEP.
- `answering_institution` — `COMMISSION` / `COUNCIL` / `ECB`: the institution that answered, read from the answer; empty while a question is unanswered.
- `procedure_ref` — OEIL reference (e.g. `2026/0419(COD)`).
- `committee` — 4-letter committee code (e.g. `ENVI`).
- `published_from`, `published_to` — date filter on `submitted_date`.
- `updated_from`, `updated_to` — incremental sync (rows whose `last_updated` falls in that window).
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/parliamentary-questions?q=AI%20Act&limit=10
GET /api/v1/parliamentary-questions?committee=ENVI&published_from=2026-01-01
```

**You get back**
A `PaginatedResponse[ParliamentaryQuestionItem]` envelope. Each item carries `question_reference` (e.g. `E-001234/2026`), `question_type`, `subject`, `text_question`, `text_answer`, dates, asking-MEP arrays, `procedure_ref`, `related_celex`, `policy_areas`, `source_url`, `answer_url`, `body_txt` + `body_html` (semantic article with Question + Answer sections), plus the 5 envelope-level datapoints.

**Data freshness**
Synced once per day at 04:00 UTC (daily tier) from europarl.europa.eu/plenary/en/parliamentary-questions.html. New questions appear on doceo within hours of being tabled; answers can take days to weeks (Commission has up to 6 weeks under Rule 138). Scraper queued; endpoint returns empty result until ingestion completes.""",
)
async def list_parliamentary_questions(
    request: Request,
    q: Optional[str] = Query(None, description="Substring on subject + question text"),
    question_type: Optional[str] = Query(None, description="written | oral | priority | question_time"),
    parliamentary_term: Optional[int] = Query(None),
    asking_mep_id: Optional[str] = Query(None),
    answering_institution: Optional[str] = Query(None, description="COMMISSION | COUNCIL | ECB"),
    procedure_ref: Optional[str] = Query(None),
    committee: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None, description="submitted_date >= value"),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ParliamentaryQuestionItem]:
    query = db.query(ParliamentaryQuestion)
    filters = []
    if question_type:
        filters.append(ParliamentaryQuestion.question_type == enum_choice(ParliamentaryQuestion.question_type, question_type, "question_type"))
    if parliamentary_term is not None:
        filters.append(ParliamentaryQuestion.parliamentary_term == parliamentary_term)
    if asking_mep_id:
        filters.append(ParliamentaryQuestion.asking_mep_ids.any(asking_mep_id))
    if answering_institution:
        filters.append(ParliamentaryQuestion.answering_institution == answering_institution.upper())
    if procedure_ref:
        filters.append(ParliamentaryQuestion.procedure_ref == procedure_ref)
    if committee:
        filters.append(ParliamentaryQuestion.committees.any(committee.upper()))
    if published_from:
        filters.append(ParliamentaryQuestion.submitted_date >= published_from)
    if published_to:
        filters.append(ParliamentaryQuestion.submitted_date <= published_to)
    if updated_from:
        filters.append(ParliamentaryQuestion.last_updated >= updated_from)
    if updated_to:
        filters.append(ParliamentaryQuestion.last_updated <= updated_to)
    if q:
        like = f"%{q}%"
        filters.append(or_(
            ParliamentaryQuestion.subject.ilike(like),
            ParliamentaryQuestion.text_question.ilike(like),
            ParliamentaryQuestion.text_answer.ilike(like),
        ))
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    rows = (
        stable(query.order_by(ParliamentaryQuestion.submitted_date.desc().nullslast()))
        .offset((page - 1) * limit).limit(limit).all()
    )
    data = [_parl_q_to_item(r, body_threshold=body_threshold) for r in rows]
    return build_envelope(data, total=total, page=page, limit=limit,
                          published_from=published_from, published_to=published_to,
                          updated_from=updated_from, updated_to=updated_to)


@parl_q_router.get(
    "/{question_reference:path}",
    response_model=ParliamentaryQuestionItem,
    summary="Look up one parliamentary question by its reference (e.g. E-001234/2026)",
    description="""**What it does**
Fetches a single parliamentary question by its reference. Returns the same shape as the list endpoint, including the original question text, the official answer when published, and the citizen URL on doceo.

**When to use it**
After locating a question via the list endpoint, use this to get the full text + answer in a deeper-link context (e.g. embedding in a chat response). Common pattern: `q` search → pick a reference → fetch detail.

**Input**
- `question_reference` (path) — e.g. `E-001234/2026` for a written question or `O-000123/2026` for an oral question. Format: `<TYPE>-<NUMBER>/<YEAR>` where TYPE ∈ {E, O, P, QT}.

**Try it**
```
GET /api/v1/parliamentary-questions/E-001234/2026
```

**You get back**
A single `ParliamentaryQuestionItem` (same shape as the list endpoint's `data[i]`), or HTTP 404 with `reason_code: not_found` if no question with that reference exists in our mirror.

**Data freshness**
Same as the list endpoint — daily 04:00 UTC sync from europarl.europa.eu. If a question exists on doceo but not in our DB, it means it hasn't been picked up by the latest sync yet (max ~24h lag).""",
)
async def get_parl_question_detail(
    question_reference: str,
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> ParliamentaryQuestionItem:
    r = resolve_row(db, ParliamentaryQuestion, question_reference, natural_keys=("question_reference",))
    if not r:
        raise HTTPException(status_code=404, detail={
            "error": f"Parliamentary question {question_reference} not found",
            "reason_code": "not_found",
            "resource": "parliamentary_question",
            "id": question_reference,
        })
    return _parl_q_to_item(r, body_threshold=body_threshold)


# ============================================================================
# /meetings — Commission Transparency Initiative
# ============================================================================


class TransparencyMeetingItem(BaseModel):
    id: str
    host_uuid: Optional[str] = Field(None, description="The host's page id on the Commission's Transparency Initiative site (the Member of the College, the cabinet, the DG or the executive agency whose page lists the meeting). Empty for 48 meetings of two discontinued services, the UK Task Force and the Structural Reform Support Service, which have no page there.")
    host_name: Optional[str] = Field(None, description="Who held the meeting: the Member of the College when one was present, otherwise the first Commission person the record names.")
    host_role: Optional[str] = Field(None, description="`COMMISSIONER` (a Member of the College was present), `CABINET`, `DG` or `EA` (an executive agency).")
    host_dg: Optional[str] = None
    host_cabinet: Optional[str] = None
    meeting_date: date
    location: Optional[str] = None
    subject: str
    organisation_met: str = Field(..., description="The organisations met, by name, separated by semicolons. Each one, with its Transparency Register id, is in `organisations`.")
    transparency_register_id: Optional[str] = Field(None, description="The Transparency Register id of the first organisation met. Every organisation and its id is in `organisations`; the `transparency_register_id` filter matches any of them.")
    organisation_type: Optional[str] = Field(None, description="Always empty: the meetings register does not publish the organisation's type.")
    representatives: Optional[str] = Field(None, description="The other Commission people present, by name, separated by semicolons. With their titles in `staff`.")
    organisations: list = Field(default_factory=list, description="Every organisation met, each as `{name, register_id}`, as the Commission's export gives it. Empty on a meeting read from the Commission's pages and not yet in an export (`source` page).")
    staff: list = Field(default_factory=list, description="Every Commission person present, each as `{name, title}` (Commissioner, Cabinet member, Director-General, Head of Unit and so on).")
    source: Optional[str] = Field(None, description="`commission_export`: from one of the Commission's four meetings exports. `page`: read from the Transparency Initiative pages and not (yet) in an export.")
    source_file: Optional[str] = Field(None, description="The export the meeting comes from: `meetingscommissionrepresentatives1419`, `...1924` or `...2429` (the Commissioners and cabinets of 2014-19, 2019-24, 2024-29) or `meetingsdirectorgenerals`.")
    source_url: str = Field(..., description="The host's page on the Transparency Initiative site, which lists the meeting; the dataset's page on the EU Open Data portal for the 48 meetings whose host has none.")
    policy_areas: list = Field(default_factory=list, description="Not filled: always empty here (15 Oct 2026).")
    related_celex: list = Field(default_factory=list, description="Not filled: always empty here (15 Oct 2026).")
    last_updated: Optional[datetime] = None
    # The 5 mandatory Brubru v1 datapoints
    public_url: Optional[str] = Field(None, description="Canonical citizen URL (alias of source_url).")
    body_txt: Optional[str] = Field(None, description="Plain-text body composed from the meeting record: subject, host, organisations met, location and the Commission people present.")
    body_html: Optional[str] = Field(None, description="HTML rendering of the same composition (paragraphs + key:value rows).")
    meeting_start_date: Optional[date] = Field(None, description="The meeting date (alias of meeting_date: this IS a meeting endpoint).")
    # document_date was never declared here, so /api/v2/commission/meetings
    # returned it null on all 117,000 rows while meeting_date sat beside it.
    document_date: Optional[date] = Field(None, description="The meeting date (alias of meeting_date).")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first ingested this row.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


def _compose_meeting_body(r) -> tuple:
    """Build (body_txt, body_html) from a TransparencyMeeting row. Uses every
    informative field on the record so partners get a meaningful body, not
    just the subject line. No upstream HTTP: pure DB row composition.
    """
    import html as _html
    lines_txt: list = []
    lines_html: list = []
    if r.subject:
        lines_txt.append(r.subject)
        lines_html.append(f"<p><strong>Subject:</strong> {_html.escape(r.subject)}</p>")
    rows_kv: list = []
    if r.meeting_date:
        rows_kv.append(("Date", str(r.meeting_date)))
    if r.location:
        rows_kv.append(("Location", r.location))
    host_label = " / ".join(filter(None, [r.host_name, r.host_role, r.host_dg]))
    if host_label:
        rows_kv.append(("Commission host", host_label))
    if r.host_cabinet:
        rows_kv.append(("Cabinet", r.host_cabinet))
    orgs = [o for o in (getattr(r, "organisations", None) or []) if o.get("name")]
    if orgs:
        rows_kv.append(("Organisations met", "; ".join(
            f"{o['name']} (Transparency Register {o['register_id']})" if o.get("register_id") else o["name"] for o in orgs)))
    elif r.organisation_met:
        rows_kv.append(("Organisation met", r.organisation_met))
    if r.organisation_type:
        rows_kv.append(("Organisation type", r.organisation_type))
    if r.transparency_register_id:
        rows_kv.append(("Transparency Register ID", r.transparency_register_id))
    staff = [x for x in (getattr(r, "staff", None) or []) if x.get("name")]
    if staff:
        rows_kv.append(("Commission people present", "; ".join(
            f"{x['name']} ({x['title']})" if x.get("title") else x["name"] for x in staff)))
    elif r.representatives:
        rows_kv.append(("Representatives", r.representatives))
    if r.policy_areas:
        rows_kv.append(("Policy areas", ", ".join(r.policy_areas)))
    if r.related_celex:
        rows_kv.append(("Related CELEX", ", ".join(r.related_celex)))
    for k, v in rows_kv:
        lines_txt.append(f"{k}: {v}")
        lines_html.append(f"<p><strong>{_html.escape(k)}:</strong> {_html.escape(str(v))}</p>")
    if not lines_txt:
        return None, None
    body_txt = "\n".join(lines_txt)
    body_html = "<article>" + "".join(lines_html) + "</article>"
    return body_txt, body_html


def _meeting_item(r) -> TransparencyMeetingItem:
    """One row as the item both routes serve (one builder, so the list and the item cannot drift)."""
    body_txt, body_html = _compose_meeting_body(r)
    return TransparencyMeetingItem(
        id=str(r.id), host_uuid=r.host_uuid, host_name=r.host_name,
        host_role=r.host_role, host_dg=r.host_dg, host_cabinet=r.host_cabinet,
        meeting_date=r.meeting_date, location=r.location, subject=r.subject,
        organisation_met=r.organisation_met,
        transparency_register_id=r.transparency_register_id,
        organisation_type=r.organisation_type,
        representatives=r.representatives,
        organisations=list(getattr(r, "organisations", None) or []),
        staff=list(getattr(r, "staff", None) or []),
        source=getattr(r, "source", None),
        source_file=getattr(r, "source_file", None),
        source_url=r.source_url,
        policy_areas=list(r.policy_areas or []),
        related_celex=list(r.related_celex or []),
        last_updated=r.last_updated,
        public_url=r.source_url,
        body_txt=body_txt,
        body_html=body_html,
        meeting_start_date=r.meeting_date, document_date=r.meeting_date,
        creation_date=getattr(r, "first_seen", None) or getattr(r, "scraped_at", None) or r.last_updated,
        updated_date=row_updated(r),
    )


_MEETINGS_FRESHNESS = """**Where the data comes from**
The Commission's own exports of these meetings (EU Open Data portal, "European Commission - Meetings with interest representatives", CC BY 4.0): four files, for the Commissioners and their cabinets of 2014-19, 2019-24 and 2024-29, and for the Directors-General and their services. Brubru holds the meetings from 2019. On 16 Dec 2026: 48,841 meetings from the exports, every one with each organisation met and its Transparency Register id and each Commission person present with their title, plus 135 meetings read earlier from the Commission's pages and not yet in an export (`source`: `page`).

**Data freshness**
Brubru checks the four files several times a day and loads one only when it changed. The Commission regenerates them every few days, so a meeting arrives a few days after it is published (on 16 Dec 2026 the newest was 11 Dec)."""


@meetings_router.get(
    "",
    response_model=PaginatedResponse[TransparencyMeetingItem],
    summary="Commission officials' meetings with interest representatives (Transparency Initiative)",
    description="""**What it does**
Returns the meetings between the Commission (Members of the College, their cabinets, Directors-General and their services) and interest representatives: companies, trade bodies, NGOs, consultancies and others, as the Commission publishes them under its Transparency Initiative. Each meeting carries its date, location and subject, every organisation met with its Transparency Register id, every Commission person present with their title, and the host whose page lists it. Newest first.

**When to use it**
To see who met which Commissioner, cabinet or DG on a topic, follow one organisation's meetings by its register id, or tie a registered organisation (`/api/v2/transparency-register`) to the meetings it held.

**Input**
- `host_uuid`: a host's page id on the Transparency Initiative site (a Member of the College, a cabinet, a DG or an executive agency).
- `host_dg`: a DG acronym (e.g. `COMP`, `CLIMA`). A DG's own meetings carry it; a cabinet meeting of the 2024-29 College carries its Member's lead DG.
- `organisation_met`: part of an organisation's name (e.g. `Microsoft`).
- `transparency_register_id`: an organisation's Transparency Register id; matches a meeting where any organisation met has it.
- `q`: part of the subject.
- `published_from`, `published_to`: the meeting date.
- `updated_from`, `updated_to`: when the record last changed, for incremental sync.
- `limit` (default 50, max 100), `page` (from 1).

**Try it**
```
GET /api/v1/meetings?host_dg=COMP&q=AI
GET /api/v1/meetings?transparency_register_id=862029697231-57
```

**You get back**
A `PaginatedResponse[TransparencyMeetingItem]` envelope. Each item carries `host_uuid`, `host_name`, `host_role`, `host_dg`, `host_cabinet`, `meeting_date`, `location`, `subject`, `organisation_met`, `organisations` (each `{name, register_id}`), `transparency_register_id` (the first organisation's), `staff` (each `{name, title}`), `representatives` (the other people present, by name), `source`, `source_file`, `source_url`, a composed `body_txt`/`body_html` and the 5 envelope-level datapoints. Each meeting appears once with a stable `id`. A meeting Brubru read earlier from two hosts' pages (a Commissioner's and their cabinet's) is now one meeting; the other id still opens it on `/api/v1/meetings/{meeting_id}`.

""" + _MEETINGS_FRESHNESS,
)
async def list_meetings(
    request: Request,
    host_uuid: Optional[str] = Query(None, description="A host's page id on the Transparency Initiative site."),
    host_dg: Optional[str] = Query(None, description="A DG acronym, e.g. COMP."),
    organisation_met: Optional[str] = Query(None, description="Substring match"),
    transparency_register_id: Optional[str] = Query(None, description="Matches a meeting where any organisation met has this Transparency Register id."),
    q: Optional[str] = Query(None, description="Substring on subject"),
    published_from: Optional[date] = Query(None, description="meeting_date >= value"),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TransparencyMeetingItem]:
    query = db.query(TransparencyMeeting)
    filters = []
    if host_uuid:
        filters.append(TransparencyMeeting.host_uuid == host_uuid)
    if host_dg:
        filters.append(TransparencyMeeting.host_dg == host_dg.upper())
    if organisation_met:
        filters.append(TransparencyMeeting.organisation_met.ilike(f"%{organisation_met}%"))
    if transparency_register_id:
        filters.append(TransparencyMeeting.register_ids.contains([transparency_register_id.strip()]))
    if q:
        filters.append(TransparencyMeeting.subject.ilike(f"%{q}%"))
    if published_from:
        filters.append(TransparencyMeeting.meeting_date >= published_from)
    if published_to:
        filters.append(TransparencyMeeting.meeting_date <= published_to)
    if updated_from:
        filters.append(TransparencyMeeting.last_updated >= updated_from)
    if updated_to:
        filters.append(TransparencyMeeting.last_updated <= updated_to)
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    rows = (
        stable(query.order_by(TransparencyMeeting.meeting_date.desc()))
        .offset((page - 1) * limit).limit(limit).all()
    )
    data = [_meeting_item(r) for r in rows]
    return build_envelope(data, total=total, page=page, limit=limit,
                          published_from=published_from, published_to=published_to,
                          updated_from=updated_from, updated_to=updated_to)


@meetings_router.get(
    "/{meeting_id}",
    response_model=TransparencyMeetingItem,
    summary="Look up one Transparency Initiative meeting by its id",
    description="""**What it does**
Fetches one meeting between the Commission and interest representatives by its Brubru id. Returns the same shape as the list endpoint.

**When to use it**
After finding a meeting in the list, to link to it or read it again (e.g. from a report or a chat answer).

**Input**
- `meeting_id` (path): the meeting's `id` from the list endpoint. An id Brubru gave the same meeting earlier, when it read it from a second host's page, opens it too; the item then carries the meeting's own `id`.

**Try it**
```
GET /api/v1/meetings/<uuid>
```

**You get back**
A single `TransparencyMeetingItem` (same shape as the list endpoint's `data[i]`), or HTTP 404 with `reason_code: not_found` when no meeting has that id.

""" + _MEETINGS_FRESHNESS,
)
async def get_meeting_detail(
    meeting_id: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> TransparencyMeetingItem:
    not_found = HTTPException(status_code=404, detail={
        "error": f"Meeting {meeting_id} not found",
        "reason_code": "not_found",
        "resource": "transparency_meeting",
        "id": meeting_id,
    })
    try:
        wanted = _uuid.UUID(meeting_id.strip())
    except (ValueError, AttributeError):
        raise not_found  # a reference that is not an id: not found, never a server error (O217)
    r = db.query(TransparencyMeeting).filter(TransparencyMeeting.id == wanted).first()
    if not r:
        r = (db.query(TransparencyMeeting)
             .filter(TransparencyMeeting.merged_ids.contains(pg_array([sa_cast(str(wanted), PG_UUID(as_uuid=True))])))
             .first())
    if not r:
        raise not_found
    return _meeting_item(r)


# ============================================================================
# /rsb-opinions
# ============================================================================


class RSBOpinionItem(BaseModel):
    id: str
    opinion_reference: str
    title: str
    target_initiative: Optional[str] = None
    target_dg: Optional[str] = None
    procedure_ref: Optional[str] = None
    opinion_type: str
    verdict: str
    opinion_date: date
    summary: Optional[str] = None
    pdf_url: Optional[str] = None
    source_url: str
    policy_areas: list = Field(default_factory=list)
    last_updated: Optional[datetime] = None
    # The 5 mandatory Brubru datapoints. This endpoint carried two of them: the opinions'
    # full text has been stored all along (34 of 44 rows, averaging 5,170 characters) and
    # nothing served it, which is the same defect as the EPRS studies.
    public_url: Optional[str] = Field(None, description="Canonical citizen URL: the opinion's page, falling back to its PDF.")
    body_txt: Optional[str] = Field(None, description="The opinion's text when Brubru holds it, falling back to the summary. `full_text` is present for most rows.")
    body_html: Optional[str] = Field(None, description="The opinion's text as paragraphs: the Board publishes PDFs, so this is the extracted text marked up, no word added.")
    document_date: Optional[date] = Field(None, description="The date the Board states (the opinion date), never the date Brubru captured it.")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first ingested this opinion.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


@rsb_router.get(
    "",
    response_model=PaginatedResponse[RSBOpinionItem],
    summary="Regulatory Scrutiny Board opinions on Commission impact assessments + evaluations",
    description="""**What it does**
Returns opinions of the Regulatory Scrutiny Board — the independent body within the Commission that scrutinises impact assessments, evaluations, and fitness checks before they're submitted to the College. Each opinion carries the target initiative (the proposed regulation being assessed), the target DG, the procedure reference, the opinion type (`impact_assessment` / `evaluation` / `fitness_check`), and the verdict (`positive` / `positive_with_reservations` / `negative`).

**When to use it**
A negative RSB opinion is a red flag that a forthcoming proposal has methodological gaps — often a leading indicator that the College will delay adoption, send the file back for re-work, or amend the impact assessment. Use this endpoint to monitor RSB output on the policy files you care about, or to filter for "all negative opinions on environment files in 2026" as a quality signal.

**Input**
- `target_dg` — DG code (e.g. `CLIMA`, `ENVI`).
- `procedure_ref` — OEIL reference.
- `verdict` — `positive` / `positive_with_reservations` / `negative` / `unknown`.
- `opinion_type` — `impact_assessment` / `evaluation` / `fitness_check`.
- `q` — substring search on title + summary.
- `published_from`, `published_to` — date filter on `opinion_date`.
- `updated_from`, `updated_to`, `created_from`, `created_to`, `order` — incremental sync.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/rsb-opinions?verdict=negative&target_dg=CLIMA
GET /api/v1/rsb-opinions?q=AI%20Act
```

**You get back**
A `PaginatedResponse[RSBOpinionItem]` envelope. Each item carries `opinion_reference`, `title`, `target_initiative`, `target_dg`, `procedure_ref`, `opinion_type`, `verdict`, `opinion_date`, `summary`, `pdf_url`, `source_url`, `policy_areas`, `last_updated`.

**Data freshness**
Synced three times a day (warm tier, 09:00, 15:00 and 21:00 Brussels time) from two sources. The Board's opinions on impact assessments, most of its output, come from the Commission's document register, where each is a SEC document (type "Opinion on impact assessment"): `opinion_reference` is that SEC reference (`SEC(2026)780`), `pdf_url` the register's file, and the title, verdict, date and text are read from the opinion itself. Opinions on evaluations and fitness checks come from the Board's page on commission.europa.eu (references `RSB-...`). `opinion_date` is the date printed on the opinion; the register makes it public later, usually with the proposal. `verdict` is the Board's latest verdict on the file: a resubmitted impact assessment's document carries the second (or third) opinion first and the earlier ones after it, and `summary` then begins by naming the earlier verdicts. `unknown` covers opinions that state no overall verdict (the 2025 opinions on the next Multiannual Financial Framework, issued "without qualification", and the 2026 "not qualified" opinions on two omnibus files). One register document can carry the opinions on several impact assessments; its row then gives the first, and its summary says so. Not listed: opinions whose file the register keeps private. `procedure_ref` is filled where the opinion names a proposal (COM number) that Brubru links to a procedure; `policy_areas` is not filled.""",
)
async def list_rsb_opinions(
    request: Request,
    target_dg: Optional[str] = Query(None),
    procedure_ref: Optional[str] = Query(None),
    verdict: Optional[str] = Query(None, description="positive | positive_with_reservations | negative | unknown"),
    opinion_type: Optional[str] = Query(None, description="impact_assessment | evaluation | fitness_check"),
    q: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    created_from: Optional[datetime] = Query(None, description="Only opinions Brubru first stored from this moment."),
    created_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the same window. A bare date covers that whole day."),
    order: Optional[str] = Query(None, description="`updated_asc`, `updated_desc`, `created_asc` or `created_desc`. Default: newest opinion first."),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[RSBOpinionItem]:
    query = db.query(RSBOpinion)
    filters = []
    if target_dg:
        filters.append(RSBOpinion.target_dg == target_dg.upper())
    if procedure_ref:
        filters.append(RSBOpinion.procedure_ref == procedure_ref)
    if verdict:
        filters.append(RSBOpinion.verdict == enum_choice(RSBOpinion.verdict, verdict, "verdict"))
    if opinion_type:
        filters.append(RSBOpinion.opinion_type == opinion_type)
    if q:
        like = f"%{q}%"
        filters.append(or_(RSBOpinion.title.ilike(like), RSBOpinion.summary.ilike(like)))
    if published_from:
        filters.append(RSBOpinion.opinion_date >= published_from)
    if published_to:
        filters.append(RSBOpinion.opinion_date <= published_to)
    if updated_from:
        filters.append(RSBOpinion.last_updated >= updated_from)
    if updated_to:
        filters.append(RSBOpinion.last_updated <= updated_to)
    if created_from:
        filters.append(RSBOpinion.first_seen >= created_from)
    if created_to:
        filters.append(RSBOpinion.first_seen <= created_to)
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    sync = orm_order(order, RSBOpinion.first_seen, RSBOpinion.last_updated, RSBOpinion.id) if order else None
    ordered = query.order_by(*sync) if sync else stable(query.order_by(RSBOpinion.opinion_date.desc()))
    rows = (
        ordered
        .offset((page - 1) * limit).limit(limit).all()
    )
    data = [
        rsb_item(r)
        for r in rows
    ]
    return build_envelope(data, total=total, page=page, limit=limit,
                          published_from=published_from, published_to=published_to,
                          updated_from=updated_from, updated_to=updated_to)


@rsb_router.get(
    "/{opinion_reference}",
    response_model=RSBOpinionItem,
    summary="Look up one Regulatory Scrutiny Board opinion by its reference",
    description="""**What it does**
Fetches a single RSB opinion by its reference. Returns the same shape as the list endpoint.

**When to use it**
After locating an RSB opinion via the list endpoint, use this to deep-link into a specific record. Common pattern: list with `verdict=negative` to surface red-flag opinions, then drill into each one.

**Input**
- `opinion_reference` (path) — the RSB opinion reference (format varies; check the list endpoint for examples in the current data).

**Try it**
```
GET /api/v1/rsb-opinions/<reference>
```

**You get back**
A single `RSBOpinionItem` (same shape as the list endpoint's `data[i]`), or HTTP 404 with `reason_code: not_found`.

**Data freshness**
Same as the list endpoint: three times a day, from the Commission's document register and the Board's page.""",
)
async def get_rsb_detail(
    opinion_reference: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> RSBOpinionItem:
    r = resolve_row(db, RSBOpinion, opinion_reference, natural_keys=("opinion_reference",))
    if not r:
        raise HTTPException(status_code=404, detail={
            "error": f"RSB opinion {opinion_reference} not found",
            "reason_code": "not_found",
            "resource": "rsb_opinion",
            "id": opinion_reference,
        })
    return rsb_item(r)


def rsb_item(r) -> "RSBOpinionItem":
    """One opinion. The Board publishes PDFs: body_html is the text in paragraphs, as every
    PDF row is served (2 Oct 2026); it was null on all 487 until 16 Oct 2026."""
    return RSBOpinionItem(
        id=str(r.id), opinion_reference=r.opinion_reference, title=r.title,
        target_initiative=r.target_initiative, target_dg=r.target_dg,
        procedure_ref=r.procedure_ref, opinion_type=r.opinion_type,
        verdict=r.verdict.value if hasattr(r.verdict, "value") else str(r.verdict),
        opinion_date=r.opinion_date, summary=r.summary,
        pdf_url=r.pdf_url, source_url=r.source_url,
        public_url=r.source_url or r.pdf_url,
        body_txt=r.full_text or r.summary,
        body_html=body_from_pdf_text(r.full_text or r.summary)[0],
        document_date=r.opinion_date,
        creation_date=r.first_seen,
        updated_date=row_updated(r),
        policy_areas=list(r.policy_areas or []),
        last_updated=r.last_updated,
    )


# ============================================================================
# /delegated-acts + /implementing-acts (shared backing table secondary_acts)
# ============================================================================


class SecondaryActItem(BaseModel):
    id: str
    act_type: str
    reference: str
    title: str
    description: Optional[str] = None
    parent_celex: Optional[str] = None
    parent_procedure_ref: Optional[str] = None
    status: str
    proposing_dg: Optional[str] = None
    publication_date: Optional[date] = Field(
        None,
        description="Date the act appeared in the Official Journal (Cellar "
                    "cdm:work_date_creation_legacy).",
    )
    adoption_date: Optional[date] = Field(
        None,
        description="Date the Commission adopted the act (Cellar cdm:work_date_document). "
                    "Usually earlier than publication_date. Null where Cellar's own dates "
                    "contradict each other, rather than serving a date known to be wrong.",
    )
    planned_adoption_period: Optional[str] = Field(
        None,
        description="For an act the Commission has ANNOUNCED but not yet adopted, its "
                    "indicative timing exactly as the RegDel register states it. The "
                    "register uses three precisions and the precision is itself "
                    "information: 'Q3 2026', '06/2019' or '18/10/2013'. A period, not a "
                    "date, which is why it is a string and never populates adoption_date. "
                    "Null once the act is adopted.",
    )
    objection_deadline: Optional[date] = Field(
        None,
        description="Always null for now: the RegDel register does not publish the day the "
                    "scrutiny period starts (the notification to Parliament and Council), so "
                    "the deadline cannot be read. See objection_deadline_earliest.",
    )
    objection_deadline_earliest: Optional[date] = Field(
        None,
        description="The earliest the objection period can end: adoption date + the basic "
                    "act's scrutiny period (the shorter one where it is '1/3') + any "
                    "extension. Notification never precedes adoption, so the real deadline "
                    "is this date or later. Null when the period or "
                    "adoption date is unknown, when both Parliament and Council said early "
                    "that they will not object, and for withdrawn or cancelled acts. "
                    "Delegated acts only.",
    )
    scrutiny_period: Optional[str] = Field(
        None,
        description="The basic act's scrutiny period as the register states it: '1 month', "
                    "'2 months', '3 months', or '1 or 3 months' (1 when the Commission adopts "
                    "a supervisory authority's draft unchanged, 3 otherwise). Delegated acts only.",
    )
    urgency_procedure: Optional[bool] = Field(
        None,
        description="True when the register records the urgency procedure (in the act's "
                    "status or in an urgent adoption or publication event): the act applies "
                    "at once and Parliament or Council can still object. False when the "
                    "register records neither, which does not prove the act was not urgent. "
                    "Null until the act's events are read, and for implementing acts.",
    )
    ep_scrutiny: dict = Field(
        default_factory=dict,
        description="Parliament's scrutiny from the register's events: extension_requested, "
                    "extension_months, objection, objection_rejected (a motion to object "
                    "was voted down), early_non_objection, early_non_objection_rejected. "
                    "Each a date, null where the register records no such event (its record "
                    "can be incomplete). {} until the act's events "
                    "have been read. Delegated acts only.",
    )
    council_scrutiny: dict = Field(
        default_factory=dict,
        description="The Council's scrutiny, same keys as ep_scrutiny.",
    )
    celex: Optional[str] = None
    body_source: Optional[str] = Field(
        None,
        description="Where body_txt and body_html come from: 'official_journal' (the "
                    "published act, from the Publications Office) or 'commission_document' "
                    "(the act as the Commission adopted it, from its document register, "
                    "for an act not in the Official Journal: adopted, objected, withdrawn). "
                    "Null when the act has no text: a planned or cancelled act has none.",
    )
    source_url: str
    pdf_url: Optional[str] = Field(
        None,
        description="The act as a PDF a browser opens: EUR-Lex's for an act in the Official "
                    "Journal; the Commission document register's for an adopted act not "
                    "published there. Null when the act has no text.",
    )
    policy_areas: list = Field(default_factory=list)
    last_updated: Optional[datetime] = None
    # The 5 mandatory Brubru v1 datapoints
    public_url: Optional[str] = Field(
        None,
        description="Canonical citizen URL — EUR-Lex CELEX URL when available, else pdf_url, else source_url.",
    )
    document_date: Optional[date] = Field(
        None,
        description="The act's publication date (same as publication_date, surfaced under the uniform datapoint name).",
    )
    creation_date: Optional[datetime] = Field(
        None,
        description="When Brubru first ingested this row (secondary_acts.first_seen).",
    )
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")
    # Body fields — secondary acts are PDF-sourced (Cellar PDFs of C(YYYY)NNNN
    # delegated/implementing decisions). body_html stays None per the
    # "no PDF→HTML synthesis" rule.
    has_body: bool = False
    body_html: Optional[str] = None
    body_txt: Optional[str] = None
    # Deprecated: always null since 16 Oct 2026 (it repeated body_txt).
    body: Optional[str] = None


def _type_value(v) -> str:
    return v.value if hasattr(v, "value") else str(v)


def _scrutiny_period_label(raw: Optional[str]) -> Optional[str]:
    """'2' -> '2 months', '1' -> '1 month', '1/3' -> '1 or 3 months'."""
    if not raw:
        return None
    parts = raw.split("/")
    unit = "month" if parts == ["1"] else "months"
    return f"{' or '.join(parts)} {unit}"


def _secondary_act_to_item(
    r: SecondaryAct,
    body_threshold: int = DEFAULT_HAS_BODY_THRESHOLD,
    with_body: bool = True,
) -> SecondaryActItem:
    # Prefer the cached HTML body when present (Cellar XHTML manifestation,
    # backfilled by scripts/backfill_secondary_acts_body.py); fall back to
    # composing one from text_body for PDF-only sources.
    # with_body=False: the query left both columns out, and reading them here would fetch each row's text one by one.
    cached_html = None if not with_body else (r.body_html or "").strip() or None
    if not with_body:
        body_html, body_text, has_body = None, None, False
    elif cached_html:
        body_html = cached_html
        body_text = r.text_body
        has_body = bool(body_text and len(body_text) >= body_threshold)
    else:
        body_html, body_text, has_body = body_from_pdf_text(r.text_body, threshold=body_threshold)
    # Tier-2 fallback: draft delegated/implementing acts that haven't been
    # published in OJ yet (no CELEX, no text_body) — compose a structured
    # metadata body so the contract never returns empty.
    if with_body and not body_text:
        import html as _html
        title = r.title or r.reference or "(untitled delegated act)"
        lines = [title]
        parts_html = [f"<h2>{_html.escape(title)}</h2>"]
        for k, v in [
            ("Reference", r.reference),
            ("Type", r.act_type.value if hasattr(r.act_type, "value") else r.act_type),
            ("Status", r.status.value if hasattr(r.status, "value") else r.status),
            ("Parent CELEX", r.parent_celex),
            ("Parent procedure", r.parent_procedure_ref),
            ("Proposing DG", r.proposing_dg),
            ("Published", r.publication_date),
            ("Objection deadline", r.objection_deadline),
            ("Policy areas", ", ".join(r.policy_areas or []) or None),
        ]:
            if v in (None, ""):
                continue
            lines.append(f"{k}: {v}")
            parts_html.append(f"<p><strong>{_html.escape(k)}:</strong> {_html.escape(str(v))}</p>")
        if r.description:
            lines.append(r.description[:1000])
            parts_html.append(f"<p>{_html.escape(r.description[:1000])}</p>")
        body_text = "\n".join(lines)
        body_html = "<article>" + "".join(parts_html) + "</article>"
    # Derive canonical citizen URL. Preference ladder:
    #   1) EUR-Lex CELEX page when CELEX is known (citizen-friendly canonical).
    #   2) Specific regdel record page (webgate /regdel/#/delegatedActs/<id>).
    #      Lands on the act's scrutiny status / metadata page.
    #   3) Direct PDF URL — only if it's NOT a Cellar /resource/celex/ URL
    #      whose CELEX has been nulled (those 404). Same for source_url.
    #   4) Last resort: EUR-Lex search-by-reference (always 200; lets the
    #      citizen find the act once Cellar has indexed it).
    def _is_dead_celex_url(u: str) -> bool:
        return bool(u) and (
            "eur-lex.europa.eu/legal-content/" in u and "CELEX:" in u
            or "publications.europa.eu/resource/celex/" in u
        )

    # The PDF a browser opens (15 Oct 2026). 1,684 delegated acts carried
    # publications.europa.eu/resource/celex/<CELEX> and 345 none: that address is Cellar's
    # content negotiation for machines and answers a browser, or a request for a PDF, with
    # 404. EUR-Lex serves the act's PDF by its CELEX; an act outside the Official Journal
    # keeps the Commission document register's file.
    if r.celex:
        pdf_url = f"https://eur-lex.europa.eu/legal-content/EN/TXT/PDF/?uri=CELEX:{r.celex}"
    elif r.pdf_url and "publications.europa.eu/resource/celex/" not in r.pdf_url:
        pdf_url = r.pdf_url
    else:
        pdf_url = None
    if r.celex:
        public_url = f"https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{r.celex}"
    elif getattr(r, "regdel_id", None):
        # The register numbers delegated and implementing acts separately.
        kind = "implementingActs" if _type_value(r.act_type) == "implementing" else "delegatedActs"
        public_url = f"https://webgate.ec.europa.eu/regdel/#/{kind}/{r.regdel_id}?lang=en"
    elif r.pdf_url and not _is_dead_celex_url(r.pdf_url):
        public_url = r.pdf_url
    elif r.source_url and not _is_dead_celex_url(r.source_url):
        public_url = r.source_url
    else:
        # Search EUR-Lex by the C-number reference (e.g. C(2026)1567). The
        # search page always loads; if Cellar has indexed the act by the
        # time the citizen clicks, the top hit is the published regulation.
        from urllib.parse import quote
        public_url = (
            f"https://eur-lex.europa.eu/search.html?text={quote(r.reference or r.title or '')}"
            if (r.reference or r.title) else None
        )
    return SecondaryActItem(
        id=str(r.id),
        act_type=r.act_type.value if hasattr(r.act_type, "value") else str(r.act_type),
        reference=r.reference, title=r.title, description=r.description,
        parent_celex=r.parent_celex, parent_procedure_ref=r.parent_procedure_ref,
        status=r.status.value if hasattr(r.status, "value") else str(r.status),
        proposing_dg=r.proposing_dg, publication_date=r.publication_date,
        adoption_date=r.adoption_date,
        planned_adoption_period=getattr(r, "planned_adoption_period", None),
        objection_deadline=r.objection_deadline,
        objection_deadline_earliest=getattr(r, "objection_deadline_earliest", None),
        scrutiny_period=_scrutiny_period_label(getattr(r, "scrutiny_period", None)),
        urgency_procedure=getattr(r, "urgency_procedure", None),
        ep_scrutiny=dict(r.ep_scrutiny or {}),
        council_scrutiny=dict(r.council_scrutiny or {}),
        celex=r.celex, source_url=r.source_url, pdf_url=pdf_url,
        body_source=getattr(r, "body_source", None) if (not with_body or r.text_body) else None,
        policy_areas=list(r.policy_areas or []),
        last_updated=r.last_updated,
        # 5 mandatory datapoints
        public_url=public_url,
        # publication_date OR adoption_date. Using publication_date alone served an
        # empty document_date on 70 acts that carry an adoption date -- the act was
        # adopted and dated, we simply reported no date for it. Publication wins where
        # both exist, because that is the date the act is citable by.
        document_date=r.publication_date or r.adoption_date,
        creation_date=getattr(r, "first_seen", None),
        updated_date=row_updated(r),
        has_body=has_body,
        body_html=strip_active_html(body_html) if body_html else None,
        body_txt=body_text,
        body=deprecated_body(body_text, strip_active_html(body_html)) if body_html else None,
    )


_SECONDARY_STATUSES = tuple(s.value for s in SecondaryActStatusEnum)


def _list_secondary_acts(
    db: Session, act_type: str,
    parent_celex, proposing_dg, status, q, celex,
    published_from, published_to, updated_from,
    limit, page,
    body_threshold: int = DEFAULT_HAS_BODY_THRESHOLD,
    updated_to=None,
    include_body: bool = True,
    created_from=None,
    created_to=None,
    order: Optional[str] = None,
) -> PaginatedResponse[SecondaryActItem]:
    # A value outside the enum reached PostgreSQL and answered 500 (`status=scrutiny`,
    # the documented example, 14 Oct 2026). It is the caller's error: say so, and how.
    if status and status.lower() not in _SECONDARY_STATUSES:
        raise HTTPException(status_code=422, detail={
            "error": f"Unknown status '{status}'.",
            "reason_code": "invalid_param",
            "allowed": list(_SECONDARY_STATUSES),
        })
    query = db.query(SecondaryAct).filter(SecondaryAct.act_type == act_type)
    if include_body is False:
        # An act can run to megabytes: left out of the query, not only out of the answer.
        query = query.options(defer(SecondaryAct.text_body), defer(SecondaryAct.body_html))
    filters = []
    if celex:
        # The identifier callers actually hold. It was not a declared parameter, so
        # `?celex=32014R0241` was ignored and the caller got an unrelated act with a 200
        # (GovClipping identifies acts by CELEX, 25 Sep 2026).
        filters.append(SecondaryAct.celex == celex.upper())
    if parent_celex:
        filters.append(SecondaryAct.parent_celex == parent_celex.upper())
    if proposing_dg:
        filters.append(SecondaryAct.proposing_dg == proposing_dg.upper())
    if status:
        filters.append(SecondaryAct.status == status.lower())
    if q:
        filters.append(or_(SecondaryAct.title.ilike(f"%{q}%"), SecondaryAct.description.ilike(f"%{q}%")))
    if published_from:
        filters.append(SecondaryAct.publication_date >= published_from)
    if published_to:
        filters.append(SecondaryAct.publication_date <= published_to)
    if updated_from:
        filters.append(SecondaryAct.last_updated >= updated_from)
    if updated_to:
        filters.append(SecondaryAct.last_updated <= updated_to)
    if created_from:
        filters.append(SecondaryAct.first_seen >= created_from)
    if created_to:
        filters.append(SecondaryAct.first_seen <= created_to)
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    sync = orm_order(order, SecondaryAct.first_seen, SecondaryAct.last_updated, SecondaryAct.id) if order else None
    ordered = query.order_by(*sync) if sync else stable(
        query.order_by(SecondaryAct.publication_date.desc().nullslast()))
    rows = (
        ordered
        .offset((page - 1) * limit).limit(limit).all()
    )
    data = [_secondary_act_to_item(r, body_threshold=body_threshold, with_body=include_body is not False) for r in rows]
    return build_envelope(data, total=total, page=page, limit=limit,
                          published_from=published_from, published_to=published_to,
                          updated_from=updated_from, updated_to=updated_to)


@delegated_router.get(
    "",
    response_model=PaginatedResponse[SecondaryActItem],
    summary="EU delegated acts: Commission acts that supplement or amend a law, with their scrutiny and full text",
    description="""**What it does**
Returns the Commission's delegated acts: acts that supplement or amend an EU law under a power that law gives the Commission (Article 290 TFEU). Every act the Interinstitutional Register of Delegated Acts (RegDel) lists is here, at every stage: announced (`planned`), `adopted`, `published` in the Official Journal, `objected` to by Parliament or the Council, `withdrawn` or `cancelled`. Each act carries the law it comes from, the scrutiny Parliament and the Council exercised over it, and its full text.

**When to use it**
To follow what the Commission adopts under a law you track (`parent_celex`), to catch acts whose objection period may still be running (`status=adopted`, then `objection_deadline_earliest`), or to keep a copy in sync (`updated_from` / `updated_to`).

**Input**
- `parent_celex`: CELEX of the law that grants the power, e.g. `32018R0858` (motor vehicle type-approval).
- `celex`: the act's own CELEX.
- `proposing_dg`: the lead Commission department, e.g. `FISMA`.
- `status`: `planned`, `adopted`, `published`, `objected`, `scrutiny_finished`, `notified`, `withdrawn`, `cancelled`, `on_hold`, `rejected`, `draft` or `unknown`. Any other value is a 422.
- `q`: words in the title or summary.
- `published_from`, `published_to`: the Official Journal date (`publication_date`).
- `updated_from`, `updated_to`: incremental sync on `updated_date`, which moves only when something served changes. A bare date in `updated_to` covers the whole day.
- `created_from`, `created_to`: when Brubru first recorded the act (a bare date as `_to` covers the whole day).
- `order`: `updated_asc`, `updated_desc`, `created_asc`, `created_desc`; default newest publication first. Page an incremental window with `updated_asc`.
- `limit` (default 50, max 100), `page`.

**Try it**
```
GET /api/v1/delegated-acts?status=adopted
GET /api/v1/delegated-acts?parent_celex=32018R0858
GET /api/v1/delegated-acts?proposing_dg=FISMA&published_from=2026-01-01
GET /api/v1/delegated-acts?q=battery
```

**You get back**
A paginated envelope. Each act carries:
- `reference` (the Commission number, `C(2026)3147`), `celex` once published, `title`, `description` (the register's summary, where it has one), `status`, `urgency_procedure`, `proposing_dg`, `policy_areas` (the lead department's area).
- `parent_celex` and `parent_procedure_ref` (`2016/0014(COD)`), as the register records them.
- `adoption_date`, `publication_date`, and `planned_adoption_period` for an announced act (`Q3 2026`).
- `scrutiny_period` (`2 months`, `3 months`, or `1 or 3 months`), `ep_scrutiny` and `council_scrutiny`: the dates of each extension, objection, early non-objection and rejected motion, null where the register records none.
- `objection_deadline_earliest`: adoption date + scrutiny period + extension, the earliest the objection period can end. No source publishes the day the period starts (the notification to Parliament and the Council), so the deadline itself, `objection_deadline`, is null.
- `body_txt` and `body_html`: the full text. `body_source` says which: `official_journal` for a published act, `commission_document` for one adopted but not in the Official Journal (from the Commission's document register). An announced or cancelled act has no text.
- `public_url`, `document_date`, `creation_date`, `updated_date`, `self`.

**Coverage and freshness**
Every delegated act in RegDel, about 2,160 adopted or announced since September 2010, with the register's gaps filled from the Publications Office: an act the register still shows without a CELEX takes the one the Publications Office records for its Commission number. Checked on 14 October 2026: every delegated act published in the Official Journal since 15 July 2024 is held (Regulation 2025/1511 under its republication, 2025/2273). Updated three times a day, at about 08:00, 14:00 and 20:00 UTC; an act's text arrives in the same run.""",
)
async def list_delegated_acts(
    request: Request,
    parent_celex: Optional[str] = Query(None),
    celex: Optional[str] = Query(None, description="Exact CELEX of the act itself (not its parent)."),
    proposing_dg: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    created_from: Optional[datetime] = Query(None),
    created_to: Optional[UpperBoundDatetime] = Query(None),
    order: Optional[str] = Query(None, pattern="^(updated|created)_(asc|desc)$"),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    body_threshold: int = Depends(body_threshold_param),
    include_body: bool = Query(True, description="Include each act's full text (default true). An act can run to megabytes: pass false to read a list quickly."),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[SecondaryActItem]:
    return _list_secondary_acts(db, "delegated", parent_celex, proposing_dg, status, q, celex,
                                published_from, published_to, updated_from, limit, page,
                                body_threshold=body_threshold, updated_to=updated_to, include_body=include_body,
                                created_from=created_from, created_to=created_to, order=order)


def _secondary_act_detail(
    db: Session, reference: str, expected_type: str,
    body_threshold: int = DEFAULT_HAS_BODY_THRESHOLD,
) -> SecondaryActItem:
    # Its own type only: /delegated-acts/C(2026)1234 answered with an implementing act
    # (14 Oct 2026). By id, C-number or CELEX (a row labelled by its CELEX until 14 Oct
    # now carries its C-number), and by the id or reference of a row merged into it.
    act_type = "delegated" if expected_type == "delegated_act" else "implementing"
    r = resolve_row(db, SecondaryAct, reference, natural_keys=("reference", "celex"),
                    extra_filters=(SecondaryAct.act_type == act_type,))
    if not r and reference:
        raw = reference.strip()
        r = (db.query(SecondaryAct)
             .filter(SecondaryAct.act_type == act_type,
                     or_(SecondaryAct.merged_from.contains([{"id": raw}]),
                         SecondaryAct.merged_from.contains([{"reference": raw}])))
             .first())
    if not r:
        other = resolve_row(db, SecondaryAct, reference, natural_keys=("reference", "celex"))
        detail = {
            "error": f"Secondary act {reference} not found",
            "reason_code": "not_found",
            "resource": expected_type,
            "id": reference,
        }
        kind = _type_value(other.act_type) if other is not None else None
        if kind in ("delegated", "implementing"):
            from urllib.parse import quote
            detail["error"] = f"{reference} is a{'n' if kind == 'implementing' else ''} {kind} act"
            detail["see"] = f"/api/v2/legislative/{kind}-acts/{quote(other.reference, safe='()')}"
        raise HTTPException(status_code=404, detail=detail)
    return _secondary_act_to_item(r, body_threshold=body_threshold)


@delegated_router.get(
    "/{reference:path}",
    response_model=SecondaryActItem,
    summary="One delegated act, by its Commission number, EU law number or id",
    description="""**What it does**
Returns one delegated act, with everything the list gives: its scrutiny, its dates and its full text.

**When to use it**
To follow an item's `self` link, or to check one act's scrutiny before its objection period ends.

**Input**
- `reference` (path): the Commission number, with its parentheses as they are (`C(2026)3147`), the CELEX (`32026R1753`) or the `id`. The id or number of a row merged into this one still resolves. An implementing act's number is a 404 that names the implementing-acts route.

**Try it**
```
GET /api/v1/delegated-acts/C(2026)3147
GET /api/v1/delegated-acts/32026R1753
```

**You get back**
One act in the list's shape, or a 404 with `reason_code: not_found`.

**Data freshness**
As the list: three times a day.""",
)
async def get_delegated_detail(
    reference: str,
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> SecondaryActItem:
    return _secondary_act_detail(db, reference, "delegated_act", body_threshold=body_threshold)


@implementing_router.get(
    "/{reference:path}",
    response_model=SecondaryActItem,
    summary="One implementing act, by its Commission number, EU law number or id",
    description="""**What it does**
Returns one implementing act, with its dates and its full text.

**When to use it**
To follow an item's `self` link.

**Input**
- `reference` (path): the Commission number, with its parentheses as they are (`C(2026)6950`), the CELEX (`32026R2212`) or the `id`. The id or number of a row merged into this one still resolves. A delegated act's number is a 404 that names the delegated-acts route.

**Try it**
```
GET /api/v1/implementing-acts/C(2026)6950
GET /api/v1/implementing-acts/32026R2212
```

**You get back**
One act in the list's shape, or a 404 with `reason_code: not_found`.

**Data freshness**
As the list: three times a day.""",
)
async def get_implementing_detail(
    reference: str,
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> SecondaryActItem:
    return _secondary_act_detail(db, reference, "implementing_act", body_threshold=body_threshold)


@implementing_router.get(
    "",
    response_model=PaginatedResponse[SecondaryActItem],
    summary="EU implementing acts: Commission acts that set uniform rules for applying a law, with their full text",
    description="""**What it does**
Returns the Commission's implementing acts: acts that lay down uniform conditions for applying an EU law (Article 291 TFEU), usually after a vote in a committee of Member State experts. It holds every act the Register of Delegated Acts lists as an implementing act, at every stage (`planned`, `adopted`, `published`, `cancelled`, `on_hold`), and published implementing acts found in the Publications Office.

**When to use it**
To follow the implementing acts under a law you track (`parent_celex`), for example the approvals of active substances under the plant protection products regulation, or to keep a copy in sync (`updated_from` / `updated_to`).

**Input**
- `parent_celex`: CELEX of the law being implemented, e.g. `32009R1107` (plant protection products) or `32016R0679` (GDPR).
- `celex`: the act's own CELEX.
- `proposing_dg`: the lead Commission department, e.g. `SANTE`.
- `status`: `planned`, `adopted`, `published`, `cancelled` or `on_hold` (the other delegated-act values are accepted and match nothing). Any value outside the list is a 422.
- `q`: words in the title or summary.
- `published_from`, `published_to`: the Official Journal date (`publication_date`).
- `updated_from`, `updated_to`: incremental sync on `updated_date`. A bare date in `updated_to` covers the whole day.
- `created_from`, `created_to`: when Brubru first recorded the act (a bare date as `_to` covers the whole day).
- `order`: `updated_asc`, `updated_desc`, `created_asc`, `created_desc`; default newest publication first. Page an incremental window with `updated_asc`.
- `limit` (default 50, max 100), `page`.

**Try it**
```
GET /api/v1/implementing-acts?parent_celex=32009R1107
GET /api/v1/implementing-acts?parent_celex=32016R0679
GET /api/v1/implementing-acts?q=residue
```

**You get back**
A paginated envelope of acts in the same shape as `/delegated-acts`. The scrutiny fields (`scrutiny_period`, `ep_scrutiny`, `council_scrutiny`, `objection_deadline_earliest`) are empty: Parliament and the Council do not scrutinise implementing acts the way they scrutinise delegated ones. `body_source` says where the text comes from (`official_journal` or `commission_document`); an announced or cancelled act has none.

**Coverage and freshness**
The Commission's implementing acts in the Register of Delegated Acts (about 5,600 since 2009), about 600 published ones found in the Publications Office, and three measures adopted under the regulatory procedure with scrutiny that the register holds (for example amendments to REACH annexes, published as plain Commission Regulations). Also the Commission's implementing decisions adopted outside the committee procedure, which the register does not list, taken from the Publications Office once published. Not here: implementing acts of the Council. Updated three times a day, at about 08:00, 14:00 and 20:00 UTC; an act's text arrives in the same run.""",
)
async def list_implementing_acts(
    request: Request,
    parent_celex: Optional[str] = Query(None),
    celex: Optional[str] = Query(None, description="Exact CELEX of the act itself (not its parent)."),
    proposing_dg: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    created_from: Optional[datetime] = Query(None),
    created_to: Optional[UpperBoundDatetime] = Query(None),
    order: Optional[str] = Query(None, pattern="^(updated|created)_(asc|desc)$"),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    body_threshold: int = Depends(body_threshold_param),
    include_body: bool = Query(True, description="Include each act's full text (default true). An act can run to megabytes: pass false to read a list quickly."),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[SecondaryActItem]:
    return _list_secondary_acts(db, "implementing", parent_celex, proposing_dg, status, q, celex,
                                published_from, published_to, updated_from, limit, page,
                                body_threshold=body_threshold, updated_to=updated_to, include_body=include_body,
                                created_from=created_from, created_to=created_to, order=order)


# ============================================================================
# /tris-notifications
# ============================================================================


class TRISNotificationItem(BaseModel):
    id: str
    notification_number: str
    notifying_country: str
    title: str
    short_summary: Optional[str] = Field(None, description="Not filled: always empty here (15 Oct 2026).")
    full_text_summary: Optional[str] = None
    notification_date: date
    standstill_until: Optional[date] = None
    sector: Optional[str] = Field(None, description="Not filled: always empty here (15 Oct 2026).")
    products_or_services: Optional[str] = None
    main_content: Optional[str] = None
    commission_observations_url: Optional[str] = Field(None, description="Not filled: always empty here (15 Oct 2026).")
    member_state_observations: list = Field(default_factory=list)
    detailed_opinions: list = Field(default_factory=list)
    source_url: str
    pdf_url: Optional[str] = Field(None, description="Not filled: always empty here (15 Oct 2026).")
    policy_areas: list = Field(default_factory=list, description="Not filled: always empty here (15 Oct 2026).")
    related_celex: list = Field(default_factory=list, description="Not filled: always empty here (15 Oct 2026).")
    last_updated: Optional[datetime] = None
    # Body fields composed from main_content + full_text_summary +
    # short_summary (sections of the TRIS notification text). HTML-source
    # composer wraps each populated field as a labelled section.
    has_body: bool = False
    body_html: Optional[str] = None
    body_txt: Optional[str] = None
    # The 5 mandatory Brubru v1 datapoints. TRIS source_url is the canonical
    # citizen URL (technical-regulation-information-system.ec.europa.eu); when
    # all the source text fields are null the body composer falls back to a
    # title + country + notification-date + sector composition.
    public_url: Optional[str] = Field(None, description="Canonical citizen URL — TRIS notification page (source_url).")
    document_date: Optional[date] = Field(None, description="Notification date (alias of notification_date).")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first ingested this row (alias of last_updated).")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


def _tris_to_item(r, body_threshold: int = DEFAULT_HAS_BODY_THRESHOLD) -> TRISNotificationItem:
    from ._body import compose_html_from_sections
    body_html, body_text, has_body = compose_html_from_sections([
        ("Main content", r.main_content),
        ("Full text summary", r.full_text_summary),
        ("Short summary", r.short_summary),
    ], threshold=body_threshold)
    # Tier-2 fallback when source text is all null — at least surface the
    # structured row so partners see a meaningful body.
    if not body_text:
        import html as _html
        lines_txt = [r.title or "?"]
        parts_html = [f"<h2>{_html.escape(r.title or '?')}</h2>"]
        kv = []
        if r.notification_number: kv.append(("Notification", r.notification_number))
        if r.notifying_country: kv.append(("Country", r.notifying_country))
        if r.notification_date: kv.append(("Notified", str(r.notification_date)))
        if r.standstill_until: kv.append(("Standstill until", str(r.standstill_until)))
        if r.sector: kv.append(("Sector", r.sector))
        if r.products_or_services: kv.append(("Products / services", r.products_or_services))
        for k, v in kv:
            lines_txt.append(f"{k}: {v}")
            parts_html.append(f"<p><strong>{_html.escape(k)}:</strong> {_html.escape(str(v))}</p>")
        body_text = "\n".join(lines_txt) if lines_txt else None
        body_html = "<article>" + "".join(parts_html) + "</article>" if parts_html else None
    return TRISNotificationItem(
        id=str(r.id), notification_number=r.notification_number,
        notifying_country=r.notifying_country, title=r.title,
        short_summary=r.short_summary, full_text_summary=r.full_text_summary,
        notification_date=r.notification_date,
        standstill_until=r.standstill_until,
        sector=r.sector, products_or_services=r.products_or_services,
        main_content=r.main_content,
        commission_observations_url=r.commission_observations_url,
        member_state_observations=list(r.member_state_observations or []),
        detailed_opinions=list(r.detailed_opinions or []),
        source_url=r.source_url, pdf_url=r.pdf_url,
        policy_areas=list(r.policy_areas or []),
        related_celex=list(r.related_celex or []),
        last_updated=r.last_updated,
        has_body=has_body, body_html=body_html, body_txt=body_text,
        # 5 mandatory datapoints
        public_url=r.source_url or r.pdf_url,
        document_date=r.notification_date,
        creation_date=row_created(r),
        updated_date=row_updated(r),
    )


@tris_router.get(
    "",
    response_model=PaginatedResponse[TRISNotificationItem],
    summary="Member State notifications of national technical regulations (TRIS, Directive 2015/1535)",
    description="""**What it does**
Returns notifications submitted by EU Member States under Directive 2015/1535 — the obligation to notify the Commission of draft national technical regulations that could create barriers to the Single Market (in goods and information-society services). Each row carries the notification reference (e.g. `2026/0123/FR`), the notifying country, the sector, the title + short summary + main content, the standstill period, and the Commission's reaction (detailed opinion / comment / no-reaction). `title` is the English title TRIS publishes; a new notification shows its own language until TRIS publishes the translation (Brubru re-reads such notifications daily), and a confidential notification under the emergency procedure, published without a title, reads `TRIS notification <ref>: confidential, no title published`.

**When to use it**
Critical for anyone tracking single-market barriers — a French draft law on packaging waste, a German tax on plastic bags, a Polish ban on a specific chemical — all surface here BEFORE they become national law. The 3-month standstill window gives industry and other Member States time to flag incompatibilities. Trade associations, single-market advocates, and product-compliance teams should monitor this continuously.

**Input**
- `notifying_country` — ISO-3166-1 alpha-2 (e.g. `FR`, `DE`).
- `sector` — TRIS sector code (substring).
- `q` — substring search on title + short summary + main content.
- `published_from`, `published_to` — date filter on `notification_date`.
- `updated_from`, `updated_to`, `created_from`, `created_to`, `order` — incremental sync.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/tris-notifications?notifying_country=FR&q=packaging
GET /api/v1/tris-notifications?sector=N40&published_from=2026-01-01
```

**You get back**
A `PaginatedResponse[TRISNotificationItem]` envelope. Each item carries `notification_number`, `notifying_country`, `sector`, `title`, `short_summary`, `main_content`, `notification_date`, `standstill_period`, `commission_reaction`, `source_url`, `pdf_url`, `policy_areas`, `related_celex`, body fields, and the 5 envelope-level datapoints.

**Data freshness**
Synced once per day at 04:00 UTC (daily tier) from technical-regulation-information-system.ec.europa.eu/. Member States submit notifications throughout the day; daily sync catches them. Backed by `services/scrapers/dg_grow/dg_grow_sync_service.py::sync_tris()`.""",
)
async def list_tris_notifications(
    request: Request,
    notifying_country: Optional[str] = Query(None, description="ISO-3166-1 alpha-2, e.g. FR"),
    sector: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TRISNotificationItem]:
    query = db.query(TRISNotification)
    filters = []
    if notifying_country:
        filters.append(TRISNotification.notifying_country == notifying_country.upper())
    if sector:
        filters.append(TRISNotification.sector.ilike(f"%{sector}%"))
    if q:
        like = f"%{q}%"
        filters.append(or_(
            TRISNotification.title.ilike(like),
            TRISNotification.short_summary.ilike(like),
            TRISNotification.main_content.ilike(like),
        ))
    if published_from:
        filters.append(TRISNotification.notification_date >= published_from)
    if published_to:
        filters.append(TRISNotification.notification_date <= published_to)
    if updated_from:
        filters.append(TRISNotification.last_updated >= updated_from)
    if updated_to:
        filters.append(TRISNotification.last_updated <= updated_to)
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    rows = (
        stable(query.order_by(TRISNotification.notification_date.desc()))
        .offset((page - 1) * limit).limit(limit).all()
    )
    data = [_tris_to_item(r, body_threshold=body_threshold) for r in rows]
    return build_envelope(data, total=total, page=page, limit=limit,
                          published_from=published_from, published_to=published_to,
                          updated_from=updated_from, updated_to=updated_to)


@tris_router.get(
    "/{notification_number:path}",
    response_model=TRISNotificationItem,
    summary="Look up one TRIS notification by its number (e.g. 2026/0123/FR)",
    description="""**What it does**
Fetches a single TRIS notification by its reference. Returns the same shape as the list endpoint.

**When to use it**
After locating a TRIS notification via the list endpoint, use this to fetch the full record (including the main content of the draft national regulation) in a deeper-link context — useful for compliance teams analysing whether a specific national draft impacts their product.

**Input**
- `notification_number` (path) — the TRIS reference, format `YYYY/NNNN/CC` where CC is the ISO country code (e.g. `2026/0123/FR`).

**Try it**
```
GET /api/v1/tris-notifications/2026/0123/FR
```

**You get back**
A single `TRISNotificationItem` (same shape as the list endpoint's `data[i]`), or HTTP 404 with `reason_code: not_found`.

**Data freshness**
Same as the list endpoint — daily 04:00 UTC sync from TRIS.""",
)
async def get_tris_detail(
    notification_number: str,
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> TRISNotificationItem:
    r = resolve_row(db, TRISNotification, notification_number, natural_keys=("notification_number",))
    if not r:
        raise HTTPException(status_code=404, detail={
            "error": f"TRIS notification {notification_number} not found",
            "reason_code": "not_found",
            "resource": "tris_notification",
            "id": notification_number,
        })
    return _tris_to_item(r, body_threshold=body_threshold)
