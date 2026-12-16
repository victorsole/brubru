"""
/api/v1/committee-agendas/* : the agenda of each European Parliament committee meeting.

Since 15 Dec 2026 (B028) both routes read `ep_emeeting_agendas`, the agendas Brubru
collects from the Parliament's eMeeting open JSON API twice a day
(`scripts/sync_ep_emeeting.py`, cron `/api/cron/sync/ep-emeeting`). Before, they read the
`eu_calendar_events` rows of source `ep_committee_agenda`, written by a scrape of the
committees' "latest documents" pages that stopped on 21 July 2026 (its last meeting
2 Sep), while eMeeting held every agenda. The calendar itself moved to eMeeting in
September under another source name (`ep_emeeting_agenda`); this route kept the old one.

The change date: `updated_at` (migration 329, O276), kept by the brubru_touch_if_changed trigger,
moves when a content column changes (a document or language version added); a re-read moves
nothing. Agendas older than 15 Dec 2026 start at the arrival of their newest document.

What the store does not give, and the descriptions say so:
- A joint meeting of two or more committees (`CJnn` references, 193 of 1,358 on
  15 Dec 2026) is filed under ONE of its committees. Since 16 Dec 2026 (migration 332, O277)
  `committee_codes` holds every committee whose eMeeting archive lists the agenda, and the
  committee filter matches any of them (336 agendas were missed by it before).
- The body is the item and document list eMeeting gives, composed at ingest, not the
  wording of the agenda PDF.

Ids served before 15 Dec 2026 were calendar-event ids; the item route still takes them and
answers with the agenda of the same committee and day (202 of the 226 have one).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from core.database import get_db
from models.ep_emeeting_agenda import EpEmeetingAgenda
from models.eu_calendar import EUCalendarEvent
from models.user import User

from ._body import body_threshold_param
from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope
from api.v1._date_bounds import UpperBoundDatetime
from api.v1._pagination import stable
from ._row_dates import row_updated

router = APIRouter(prefix="/committee-agendas", tags=["v1-committee-agendas"])

# The calendar source the route read until 15 Dec 2026: only to resolve the ids it gave.
_OLD_SOURCE = "ep_committee_agenda"


class CommitteeAgendaOut(BaseModel):
    id: str
    committee_code: Optional[str] = None
    committee_name: Optional[str] = Field(None, description="The committee's name as eMeeting gives it.")
    title: str
    meeting_date: date
    agenda_url: Optional[str] = Field(None, description="The agenda document (PDF) on the Parliament's site.")
    source_url: Optional[str] = Field(None, description="The meeting's page in eMeeting.")
    procedure_refs: list = Field(default_factory=list, description="The procedures on the agenda, as OEIL numbers them.")
    rapporteurs: list = Field(default_factory=list, description="The rapporteurs named on the agenda.")
    document_count: int = Field(0, description="How many documents are tabled on the agenda.")
    external_id: Optional[str] = Field(None, description="The Parliament's reference for this agenda, e.g. ITRE(2026)1214_1.")
    joint_meeting: bool = Field(False, description=(
        "True for a joint meeting of two or more committees (a CJ reference). Every committee taking part is in committee_codes."))
    committee_codes: list = Field(default_factory=list, description=(
        "Every committee taking part: each committee whose eMeeting archive lists this agenda, committee_code included."))
    has_body: bool = False

    # The 5 mandatory Brubru v1 datapoints (real data only).
    public_url: Optional[str] = Field(None, description="The agenda document, or the meeting in eMeeting.")
    body_txt: Optional[str] = Field(None, description=(
        "The agenda's items, each with the documents tabled for it and their links, as eMeeting lists them."))
    body_html: Optional[str] = Field(None, description="The same text as body_txt, in HTML.")
    document_date: Optional[date] = Field(None, description="The meeting's first day.")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first read this agenda.")
    updated_date: Optional[datetime] = Field(None, description=(
        "When the agenda last changed (a document or language version added, an item changed); a re-read is not a change."))


def _row_to_item(r: EpEmeetingAgenda, threshold: int) -> CommitteeAgendaOut:
    return CommitteeAgendaOut(
        id=str(r.id),
        committee_code=r.committee_code,
        committee_name=r.committee_name,
        title=r.title,
        meeting_date=r.meeting_date,
        agenda_url=r.agenda_pdf_url,
        source_url=r.source_url,
        procedure_refs=list(r.procedure_refs or []),
        rapporteurs=list(r.rapporteurs or []),
        document_count=r.document_count or 0,
        external_id=r.oj_reference,
        joint_meeting=(r.oj_reference or "").upper().startswith("CJ"),
        committee_codes=list(r.committee_codes or []) or ([r.committee_code] if r.committee_code else []),
        has_body=bool(r.body_txt and len(r.body_txt) >= threshold),
        public_url=r.public_url or r.agenda_pdf_url or r.source_url,
        body_txt=r.body_txt,
        body_html=r.body_html,
        document_date=r.meeting_date,
        creation_date=r.first_seen,
        updated_date=row_updated(r),
    )


_COVERAGE = """**Data freshness**
Read from the Parliament's eMeeting open data twice a day (08:00 and 14:00 Brussels time): the newest agendas of every committee, so an agenda appears once the committee publishes it, usually a few days before the meeting, and documents added later replace the earlier list. Every Sunday every agenda of the last 540 days is read again, so minutes and language versions added weeks later arrive too. Since 15 Dec 2026 this route reads those agendas; before, it read a scrape of the committees' web pages that stopped on 21 July 2026. A meeting's date is its first day, as the agenda itself gives it. From July 2025, 802 of the 804 agendas eMeeting lists are here (measured 15 Dec 2026; the other two, IMCO(2026)0416_1P and REGI(2026)0506_1P, eMeeting lists but answers empty), and part of the years before, from June 2021 (and one from September 2020): 1,358 in all.

**What it does not cover**
- A joint meeting of two or more committees is filed under one of them (`committee_code`); `committee_codes` lists them all, and asking for any of them lists it.
- The text is eMeeting's list of items and documents, not the wording of the agenda PDF: open `agenda_url` for that.
- `updated_date` is recorded from 15 Dec 2026, when a document, a language version or an item changes. For an agenda last changed before that day it is the arrival of its newest document: an earlier change that added no document is not dated."""


@router.get(
    "",
    response_model=PaginatedResponse[CommitteeAgendaOut],
    summary="EP committee meeting agendas: what each committee meeting will take up, with its documents",
    description="""**What it does**
Returns the agenda of each European Parliament committee meeting, as the Parliament publishes it in eMeeting: the committee, the meeting date, the agenda document, the procedures on the agenda with their rapporteurs, and the agenda's whole text (`body_txt`, `body_html`): every item with the documents tabled for it (draft reports, amendments, voting lists) and their links.

**When to use it**
To see what a committee will take up before it meets: which files are on the agenda for a debate or a vote, and which documents go with them. Pair with `/api/v1/committees/{code}/minutes` (what happened) and `/api/v1/committee-transcripts` (what was said). For each tabled document as its own row, in every language, use `/api/v1/emeeting-documents`.

**Input**
- `committee`: committee or subcommittee code (`LIBE`, `ENVI`, `SEDE`). A joint meeting is listed under each of its committees.
- `procedure_reference`: only agendas with this procedure on them (`2025/0400(COD)`).
- `q`: words in the agenda's title or text (item titles, document names) or its reference.
- `upcoming`: `true` for meetings from today on; default `false`, every meeting.
- `date_from`, `date_to`: meeting dates.
- `updated_from`, `updated_to`: when the agenda last changed, for an incremental sync.
- `body_threshold`: the shortest text, in characters, that counts as a body for `has_body`. Default 500.
- `limit` (default 10, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/committee-agendas?committee=ENVI&upcoming=true
GET /api/v1/committee-agendas?procedure_reference=2025/0400(COD)
```

**You get back**
Pages of agendas, newest meeting first. Each carries `committee_code`, `committee_name`, `meeting_date`, `title`, `agenda_url` (the agenda document), `source_url` (the meeting in eMeeting), `procedure_refs`, `rapporteurs`, `document_count`, `external_id` (the Parliament's reference, `ITRE(2026)1214_1`), `joint_meeting`, `committee_codes` (every committee taking part), `has_body`, the five datapoints: `public_url`, `body_txt`, `body_html`, `document_date` (the meeting's first day) and `creation_date` (when Brubru first read it), and `updated_date` (when the agenda last changed).

""" + _COVERAGE,
)
def list_committee_agendas(
    request: Request,
    committee: Optional[str] = Query(None, description="EP committee or subcommittee code (e.g. LIBE)."),
    procedure_reference: Optional[str] = Query(None, description="Only agendas with this procedure on them."),
    q: Optional[str] = Query(None, description="Words in the agenda's title, text or reference."),
    upcoming: bool = Query(False, description="True = only meetings from today on."),
    published_from: Optional[date] = Query(None, alias="date_from"),
    published_to: Optional[date] = Query(None, alias="date_to"),
    updated_from: Optional[datetime] = Query(None, description="When the agenda last changed, from."),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the same window as updated_from. A bare date covers that whole day."),
    body_threshold: int = Depends(body_threshold_param),
    limit: int = Query(10, ge=1, le=100, description="Items per page (default 10, max 100)."),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CommitteeAgendaOut]:
    A = EpEmeetingAgenda
    base = db.query(A)

    if committee:
        code = committee.strip().upper()
        base = base.filter(or_(A.committee_code == code, A.committee_codes.any(code)))
    if procedure_reference:
        base = base.filter(A.procedure_refs.any(procedure_reference.strip()))
    if q:
        like = f"%{q.strip()}%"
        base = base.filter(or_(A.title.ilike(like), A.body_txt.ilike(like), A.oj_reference.ilike(like)))
    if upcoming:
        base = base.filter(A.meeting_date >= date.today())
    if published_from:
        base = base.filter(A.meeting_date >= published_from)
    if published_to:
        base = base.filter(A.meeting_date <= published_to)
    if updated_from:
        base = base.filter(A.updated_at >= updated_from)
    if updated_to:
        base = base.filter(A.updated_at <= updated_to)

    total = base.count()
    rows = (stable(base.order_by(A.meeting_date.desc(), A.oj_reference))
            .offset((page - 1) * limit).limit(limit).all())

    return build_envelope(
        [_row_to_item(r, body_threshold) for r in rows],
        total=total,
        page=page,
        limit=limit,
        published_from=published_from,
        published_to=published_to,
        updated_from=updated_from, updated_to=updated_to,
        coverage_complete=True,
        op_core_title="EP committee meeting agendas",
        op_core_type="EP committee meeting agenda",
        op_core_identifier=str(request.url),
        op_core_referenced_by=[
            "/api/v1/committees/{code}/minutes",
            "/api/v1/committee-transcripts",
            "/api/v1/emeeting-documents",
        ],
    )


def _as_uuid(raw: str) -> Optional[uuid.UUID]:
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        return None


def _find_agenda(db: Session, raw: str) -> Optional[EpEmeetingAgenda]:
    A = EpEmeetingAgenda
    raw = (raw or "").strip()
    as_id = _as_uuid(raw)
    if as_id is not None:
        row = db.query(A).filter(A.id == as_id).first()
        if row is not None:
            return row
        # An id this route gave before 15 Dec 2026: a calendar event of the old source.
        old = (db.query(EUCalendarEvent)
               .filter(EUCalendarEvent.id == as_id, EUCalendarEvent.source == _OLD_SOURCE).first())
        if old is None or not old.ep_committee_code or not old.start_date:
            return None
        # The committee's own agenda first, then its first of the day (a committee that met twice).
        candidates = (db.query(A)
                      .filter(A.committee_code == old.ep_committee_code.upper(), A.meeting_date == old.start_date)
                      .order_by(A.oj_reference).all())
        own = [c for c in candidates if (c.oj_reference or "").upper().startswith(old.ep_committee_code.upper())]
        return (own or candidates or [None])[0]
    return db.query(A).filter(A.oj_reference == raw.upper()).first()


@router.get(
    "/{event_id}",
    response_model=CommitteeAgendaOut,
    summary="One EP committee meeting agenda by id: its items and documents",
    description="""**What it does**
Fetches one Parliament committee meeting agenda with its whole text: every item, the procedure and rapporteur it concerns, and the documents tabled for it with their links.

**When to use it**
After finding an agenda in the list, or when you hold the Parliament's own reference for it.

**Input**
- `event_id` (path): the `id` from the list; the Parliament's reference (`external_id`, `ITRE(2026)1214_1`); or an id this route gave before 15 Dec 2026, which answers with the agenda of the same committee and day (the first, when it met twice that day).

**Try it**
```
GET /api/v1/committee-agendas/ITRE(2026)1214_1
```

**You get back**
One agenda, the same fields as the list's rows, or HTTP 404 with `reason_code: not_found`. An id from before 15 Dec 2026 whose committee has no agenda that day in eMeeting (24 of 226, mostly joint meetings filed under another committee) is a 404.

""" + _COVERAGE,
)
def get_committee_agenda_detail(
    event_id: str,
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> CommitteeAgendaOut:
    row = _find_agenda(db, event_id)
    if row is None:
        raise HTTPException(status_code=404, detail={
            "reason_code": "not_found", "message": f"No committee agenda with id or reference {event_id}"})
    return _row_to_item(row, body_threshold)
