"""
The eight Council-of-the-EU register endpoints, backed by ``council_register_items``
(migration 109), populated by ``scripts/sync_council_register.py`` from
consilium.europa.eu (fresh-context Playwright) + the un-walled data.consilium PDF
store.

    /council-meetings            Council ministerial meetings (agenda + outcomes)
    /council-voting-results      voting-result sheets and the Member States' votes (_council_votes_from_register)
    /council-register            latest documents in the Council public register
    /council-oj-agendas          OJ-of-the-Council meeting agendas
    /council-preparatory-bodies  COREPER + working-party meetings
    /council-press-releases      Council press releases and statements
    /council-research-papers     Council ART research papers
    /council-treaties-agreements Council treaties & agreements database

Every row carries the five mandatory v1 datapoints — ``public_url``, ``body_txt``,
``body_html``, ``document_date``, ``creation_date`` — composed at scrape time and
stored, so the API never scrapes on the request path and the body is always present.

Since 15 Dec 2026 (B027) /council-meetings and /council-oj-agendas no longer read
``council_register_items``, which was filled once on 5 June 2026 and never again: they
read the Council's public register papers Brubru collects three times a day
(``_council_meetings_from_register``). /council-voting-results followed on 27 Dec 2026
(``_council_votes_from_register``). The other five routes still read the table.
"""

from __future__ import annotations

import uuid

from core.identifiers import PkUuid
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from api.v1._date_bounds import UpperBoundDatetime
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from core.database import get_db
from models.council_register_item import CouncilRegisterItem
from models.user import User

from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope
from api.v1._pagination import stable
from ._row_dates import row_updated
from . import _council_meetings_from_register as reg
from . import _council_votes_from_register as votes_reg


# --------------------------------------------------------------------------- #
# Routers                                                                     #
# --------------------------------------------------------------------------- #
meetings_router = APIRouter(prefix="/council-meetings", tags=["v1-council-meetings"])
votes_router = APIRouter(prefix="/council-voting-results", tags=["v1-council-voting-results"])
register_router = APIRouter(prefix="/council-register", tags=["v1-council-register"])
oj_router = APIRouter(prefix="/council-oj-agendas", tags=["v1-council-oj-agendas"])
prep_router = APIRouter(prefix="/council-preparatory-bodies", tags=["v1-council-preparatory-bodies"])
press_router = APIRouter(prefix="/council-press-releases", tags=["v1-council-press-releases"])
research_router = APIRouter(prefix="/council-research-papers", tags=["v1-council-research-papers"])
treaties_router = APIRouter(prefix="/council-treaties-agreements", tags=["v1-council-treaties-agreements"])


# --------------------------------------------------------------------------- #
# Schema                                                                      #
# --------------------------------------------------------------------------- #
class CouncilRegisterItemModel(BaseModel):
    id: str
    content_type: str
    title: str
    council_configuration: Optional[str] = None
    document_ref: Optional[str] = Field(None, description="Council document number, e.g. 'ST 9727 2026 INIT'.")
    interinstitutional_ref: Optional[str] = Field(None, description="Interinstitutional procedure file, e.g. '2021/0297(COD)' — joins to OEIL.")
    subject_matters: list = Field(default_factory=list)
    policy_areas: list = Field(default_factory=list)
    pdf_url: Optional[str] = Field(None, description="Direct PDF on the un-walled data.consilium store, where present.")
    source_url: Optional[str] = None
    meeting_date: Optional[date] = Field(None, description="Meetings and agendas: the day the meeting starts.")
    meeting_end_date: Optional[date] = Field(None, description="Meetings: the last day, when the meeting runs over more than one day; null for a one-day meeting.")
    documents: Optional[list] = Field(None, description="Meetings: the meeting's papers in the Council's public register (agenda versions, lists of 'A' items, draft minutes), each with its kind, reference, date and PDF link.")
    # The 5 mandatory Brubru v1 datapoints
    public_url: Optional[str] = Field(None, description="Canonical citizen URL — the consilium page or PDF.")
    body_txt: Optional[str] = Field(None, description="Plain-text body — always populated.")
    body_html: Optional[str] = Field(None, description="HTML body — composed from the real facts; null only for honest PDF-text rows.")
    document_date: Optional[date] = Field(None, description="Meeting / publication date.")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first ingested this row.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")
    removed_date: Optional[datetime] = Field(None, description="European Council and Eurogroup meetings: when the Council stopped listing the meeting (cancelled, or replaced by another page). Null while it is listed.")


def _to_item(r: CouncilRegisterItem) -> CouncilRegisterItemModel:
    return CouncilRegisterItemModel(
        id=str(r.id),
        content_type=r.content_type,
        title=r.title,
        council_configuration=r.council_configuration,
        document_ref=r.document_ref,
        interinstitutional_ref=r.interinstitutional_ref,
        subject_matters=list(r.subject_matters or []),
        policy_areas=list(r.policy_areas or []),
        pdf_url=r.pdf_url,
        source_url=r.source_url,
        public_url=r.public_url,
        body_txt=r.body_txt,
        body_html=r.body_html,
        document_date=r.document_date,
        creation_date=r.first_seen,
        updated_date=row_updated(r),
    )


# --------------------------------------------------------------------------- #
# Shared list / detail helpers                                                #
# --------------------------------------------------------------------------- #
def _list(
    db: Session,
    request: Request,
    content_type: str,
    *,
    q: Optional[str],
    council_configuration: Optional[str],
    interinstitutional_ref: Optional[str],
    published_from: Optional[date],
    published_to: Optional[date],
    updated_from: Optional[datetime],
    updated_to: Optional[datetime],
    limit: int,
    page: int,
    op_title: str,
    op_type: str,
    only: tuple = (),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    query = db.query(CouncilRegisterItem).filter(CouncilRegisterItem.content_type == content_type, *only)
    filters = []
    if q:
        like = f"%{q}%"
        filters.append(or_(
            CouncilRegisterItem.title.ilike(like),
            CouncilRegisterItem.body_txt.ilike(like),
            CouncilRegisterItem.document_ref.ilike(like),
        ))
    if council_configuration:
        filters.append(CouncilRegisterItem.council_configuration == council_configuration.upper())
    if interinstitutional_ref:
        filters.append(CouncilRegisterItem.interinstitutional_ref == interinstitutional_ref)
    if published_from:
        filters.append(CouncilRegisterItem.document_date >= published_from)
    if published_to:
        filters.append(CouncilRegisterItem.document_date <= published_to)
    if updated_from:
        filters.append(CouncilRegisterItem.fetched_at >= updated_from)
    if updated_to:
        filters.append(CouncilRegisterItem.fetched_at <= updated_to)
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    rows = (
        stable(query.order_by(CouncilRegisterItem.document_date.desc().nullslast(),
                       CouncilRegisterItem.first_seen.desc()))
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    data = [_to_item(r) for r in rows]
    return build_envelope(
        data, total=total, page=page, limit=limit,
        published_from=published_from, published_to=published_to,
        updated_from=updated_from, updated_to=updated_to,
        op_core_title=op_title, op_core_type=op_type,
        op_core_identifier=str(request.url),
    )


def _detail(db: Session, item_id: str, content_type: str) -> CouncilRegisterItemModel:
    row = (
        db.query(CouncilRegisterItem)
        .filter(CouncilRegisterItem.id == item_id,
                CouncilRegisterItem.content_type == content_type)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail={
            "reason_code": "not_found",
            "message": f"No {content_type.replace('_', ' ')} with id {item_id}",
        })
    return _to_item(row)


def _DESC(what: str, when: str, gives: str, example: str) -> str:
    return f"""**What it does**
{what}

**When to use it**
{when}

**Input**
- `q` — substring search over title / body / document number.
- `council_configuration` — GAC / FAC / ECOFIN / JHA / EPSCO / COMPET / TTE / AGRIFISH / ENVI / EYCS (where applicable).
- `interinstitutional_ref` — exact procedure file (e.g. `2021/0297(COD)`).
- `published_from`, `published_to` — bound on the document/meeting date.
- `updated_from`, `updated_to` — incremental sync on ingest time.
- `limit` (default 25, max 100), `page` (1-indexed).

**Try it**
```
{example}
```

**You get back**
{gives} Each item carries the five envelope datapoints: `public_url`, `body_txt`, `body_html`, `document_date`, `creation_date`.

**Data freshness**
Synced from consilium.europa.eu (fresh-context browser fetch) + the un-walled data.consilium PDF store. Bodies are composed at scrape time and stored, so the body is always present and the API never scrapes on the request path."""


# --------------------------------------------------------------------------- #
# Meetings and agendas from the Council's public register (15 Dec 2026, B027) #
# --------------------------------------------------------------------------- #
_REGISTER_COVERAGE = """**What it covers, and what it does not**
- Read from the papers the Council publishes in its public register (data.consilium.europa.eu), which Brubru collects three times a day, from 15 July 2024 onwards. A paper is here once the Council has released it and Brubru has read it: final agendas often appear only a few days before a meeting, and the register numbers of about the last three weeks are asked for again once a day, so a paper released late usually arrives the next day.
- Informal ministerial meetings publish no register papers and are not listed, nor is the "Main results" page on the Council's website. For the dates of every Council meeting, informal ones included, use `/api/v2/calendar/events?institution=COUNCIL`."""

_INPUT = """- `council_configuration`: GAC, FAC, ECOFIN, JHA, EPSCO, COMPET, TTE, AGRIFISH, ENVI, EYCS.
- `q`: words in a paper's title, Council reference or text.
- `interinstitutional_ref`: a procedure file (format `YYYY/NNNN(COD)`); keeps the items whose papers name it.
- `published_from`, `published_to`: {bound}.
- `updated_from`, `updated_to`: when a paper last changed in Brubru, for incremental sync.
- `limit` (default 25, max 100), `page` (1-indexed)."""

def _meetings_desc(example: str) -> str:
    return f"""**What it does**
Returns the meetings of the Council of the EU's ten configurations (and their formations, such as Foreign Affairs/Trade), one item per meeting, newest first. Each is built from the papers the Council published for it: the provisional agenda and its revisions, the provisional and final lists of 'A' items, the list of 'A' items adopted and the draft minutes. The text is the latest agenda, followed by the list of 'A' items adopted where the Council has published it.

{_REGISTER_COVERAGE}

**When to use it**
To see what a Council configuration met to decide and what it adopted without discussion, for one formation or period, or to find the meetings where a legislative file was on the agenda.

**Input**
{_INPUT.format(bound='bound on the day the meeting starts')}

**Try it**
```
{example}
```

**You get back**
A `PaginatedResponse[CouncilRegisterItemModel]` of meetings. `id` is the meeting's key, its configuration and first day (for example `gac-2026-12-15`); `meeting_date` is its first day; `documents` lists its papers with their kind, Council reference, date and PDF link; `document_ref` and `pdf_url` are the latest agenda. Each item carries `public_url`, `body_txt`, `body_html`, `document_date` (the meeting date) and `creation_date`."""

def _agendas_desc(example: str, documents_route: str) -> str:
    return f"""**What it does**
Returns the provisional agendas of Council of the EU meetings as the Council publishes them in its public register, one item per paper and version, newest first, each with the whole text of the agenda read from its PDF.

{_REGISTER_COVERAGE}
- The Council usually sends a first agenda about two weeks before a meeting (a CM paper) and the final one a few days before (an ST paper, sometimes revised): each is its own item. Coreper and working-party agendas are in `{documents_route}`.

**When to use it**
To read what a Council configuration will discuss and decide, before the meeting, and which legislative files are on its agenda.

**Input**
{_INPUT.format(bound='bound on the date printed on the agenda')}

**Try it**
```
{example}
```

**You get back**
A `PaginatedResponse[CouncilRegisterItemModel]` of agendas. `document_ref` is the Council reference (for example `ST 16922 2026 INIT`), `meeting_date` the day the meeting starts, `pdf_url` the agenda's PDF. Each item carries `public_url`, `body_txt` (the agenda's whole text), `body_html`, `document_date` (the date printed on the agenda) and `creation_date`."""


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _code(council_configuration: Optional[str]) -> Optional[str]:
    if not council_configuration or not council_configuration.strip():
        return None
    c = council_configuration.strip().upper()
    return reg.CODE_ALIASES.get(c, c)


def _within(day: Optional[date], lo: Optional[date], hi: Optional[date]) -> bool:
    if lo is None and hi is None:
        return True
    if day is None:
        return False
    return (lo is None or day >= lo) and (hi is None or day <= hi)


def _changed_within(stamp: Optional[datetime], lo: Optional[datetime], hi: Optional[datetime]) -> bool:
    if lo is None and hi is None:
        return True
    stamp = _utc(stamp)
    if stamp is None:
        return False
    return (lo is None or stamp >= _utc(lo)) and (hi is None or stamp <= _utc(hi))


def _meeting_item(m, texts: dict) -> CouncilRegisterItemModel:
    body_txt, body_html = reg.compose_meeting_body(m, texts)
    papers = m.sorted_papers()
    agenda = m.latest(reg.AGENDA)
    link = (agenda or papers[0]).url
    return CouncilRegisterItemModel(
        id=m.key,
        content_type="meeting",
        title=m.title,
        council_configuration=m.code,
        document_ref=reg.reference(agenda.external_id) if agenda else None,
        pdf_url=agenda.url if agenda else None,
        source_url=link,
        public_url=link,
        meeting_date=m.start,
        meeting_end_date=m.end if m.end != m.start else None,
        documents=[p.as_listed() for p in papers],
        body_txt=body_txt,
        body_html=body_html,
        document_date=m.start,
        creation_date=m.created,
        updated_date=m.updated,
    )


def _agenda_item(p, texts: dict) -> CouncilRegisterItemModel:
    body_txt, body_html = texts.get(p.id, (None, None))
    return CouncilRegisterItemModel(
        id=p.id,
        content_type="oj_agenda",
        title=p.title,
        council_configuration=p.code,
        document_ref=reg.reference(p.external_id),
        pdf_url=p.url,
        source_url=p.url,
        public_url=p.url,
        meeting_date=p.meeting_date,
        body_txt=body_txt,
        body_html=body_html,
        document_date=p.document_date,
        creation_date=p.created_at,
        updated_date=p.updated,
    )


def _filter_by_text(db: Session, items: list, papers_of, q: Optional[str], procedure: Optional[str], extra=None) -> list:
    """Keep the items one of whose papers holds `q` (and `procedure`) in its title,
    reference or text. `extra` lets a meeting also match on its composed title."""
    if not q and not procedure:
        return items
    ids = [p.id for it in items for p in papers_of(it)]
    hit = reg.matching_ids(db, ids, q, procedure)
    keep = []
    for it in items:
        if any(p.id in hit for p in papers_of(it)):
            keep.append(it)
        elif extra is not None and q and not procedure and q.lower() in extra(it).lower():
            keep.append(it)
    return keep


def _register_envelope(data, total, request, *, limit, page, published_from, published_to,
                       updated_from, updated_to, op_title, op_type):
    return build_envelope(
        data, total=total, page=page, limit=limit,
        published_from=published_from, published_to=published_to,
        updated_from=updated_from, updated_to=updated_to,
        op_core_title=op_title, op_core_type=op_type,
        op_core_identifier=str(request.url),
    )


def _list_register_meetings(db, request, *, q, council_configuration, interinstitutional_ref,
                            published_from, published_to, updated_from, updated_to, limit, page):
    meetings = reg.group_meetings(reg.load_papers(db))
    code = _code(council_configuration)
    meetings = [m for m in meetings
                if (code is None or m.code == code)
                and _within(m.start, published_from, published_to)
                and _changed_within(m.updated, updated_from, updated_to)]
    meetings = _filter_by_text(db, meetings, lambda m: m.papers, q, interinstitutional_ref,
                               extra=lambda m: m.title)
    window = meetings[(page - 1) * limit: page * limit]
    texts = reg.read_texts(db, reg.texts_needed(window))
    return _register_envelope(
        [_meeting_item(m, texts) for m in window], len(meetings), request, limit=limit, page=page,
        published_from=published_from, published_to=published_to, updated_from=updated_from,
        updated_to=updated_to, op_title="Council of the EU meetings", op_type="Council meeting")


def _list_register_agendas(db, request, *, q, council_configuration, interinstitutional_ref,
                           published_from, published_to, updated_from, updated_to, limit, page):
    papers = reg.load_papers(db, kinds=(reg.AGENDA,))
    code = _code(council_configuration)
    papers = [p for p in papers
              if (code is None or p.code == code)
              and _within(p.document_date, published_from, published_to)
              and _changed_within(p.updated, updated_from, updated_to)]
    papers = _filter_by_text(db, papers, lambda p: (p,), q, interinstitutional_ref)
    papers.sort(key=lambda p: (p.document_date or date.min, p.meeting_date, p.order()), reverse=True)
    window = papers[(page - 1) * limit: page * limit]
    texts = reg.read_texts(db, [p.id for p in window])
    return _register_envelope(
        [_agenda_item(p, texts) for p in window], len(papers), request, limit=limit, page=page,
        published_from=published_from, published_to=published_to, updated_from=updated_from,
        updated_to=updated_to, op_title="Council of the EU meeting agendas", op_type="Council meeting agenda")


def _not_found(what: str, item_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail={
        "reason_code": "not_found", "message": f"No {what} with id {item_id}"})


def _old_row(db: Session, item_id: str, content_type: str):
    """A row of the table these routes read until 15 Dec 2026, so an id a client kept
    from then still finds the same meeting or agenda."""
    try:
        return (db.query(CouncilRegisterItem)
                .filter(CouncilRegisterItem.id == item_id, CouncilRegisterItem.content_type == content_type)
                .first())
    except Exception:  # noqa: BLE001 - not a UUID: the old table cannot hold it
        db.rollback()
        return None


def _register_meeting(db: Session, item_id: str) -> CouncilRegisterItemModel:
    """By the meeting's key; by the id of one of its papers; or by an id from the old table."""
    key = (item_id or "").strip().lower()
    meetings = reg.group_meetings(reg.load_papers(db))
    found = next((m for m in meetings if m.key == key), None)
    if found is None:
        found = next((m for m in meetings if any(p.id == key for p in m.papers)), None)
    if found is None:
        old = _old_row(db, item_id, "meeting")
        if old is not None and old.document_date:
            code = _code(old.council_configuration)
            same = [m for m in meetings if m.code == code and m.start <= old.document_date <= m.end]
            found = next((m for m in same if m.part is None), same[0] if same else None)
    if found is None:
        raise _not_found("Council meeting", item_id)
    return _meeting_item(found, reg.read_texts(db, reg.texts_needed([found])))


def _register_agenda(db: Session, item_id: str) -> CouncilRegisterItemModel:
    """By the paper's id; by its Council reference ('ST 16922 2026 INIT' or with
    hyphens); or by an id from the old table, through the reference it held."""
    raw = (item_id or "").strip()
    wanted = {raw.lower(), raw.upper().replace(" ", "-")}
    papers = reg.load_papers(db, kinds=(reg.AGENDA,))
    found = next((p for p in papers if p.id in wanted or p.external_id in wanted), None)
    if found is None:
        old = _old_row(db, raw, "oj_agenda")
        if old is not None and old.document_ref:
            ref = old.document_ref.strip().upper().replace(" ", "-")
            found = next((p for p in papers if p.external_id == ref), None)
    if found is None:
        raise _not_found("Council meeting agenda", item_id)
    return _agenda_item(found, reg.read_texts(db, [found.id]))


# --------------------------------------------------------------------------- #
# 1. Council meetings                                                         #
# --------------------------------------------------------------------------- #
@meetings_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="Council of the EU meetings: each ministerial meeting with its agenda and the items adopted",
    description=_meetings_desc("GET /api/v1/council-meetings?council_configuration=GAC&published_from=2026-11-01"),
)
def list_council_meetings(
    request: Request,
    q: Optional[str] = Query(None),
    council_configuration: Optional[str] = Query(None),
    interinstitutional_ref: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return _list_register_meetings(db, request, q=q, council_configuration=council_configuration,
                                   interinstitutional_ref=interinstitutional_ref, published_from=published_from,
                                   published_to=published_to, updated_from=updated_from, updated_to=updated_to,
                                   limit=limit, page=page)


@meetings_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One Council meeting by id: its agenda, the items adopted and its papers",
    description="Fetch one Council meeting by the `id` the list gives it (its configuration and first day, for example `gac-2026-12-15`), or by the id of one of its papers. Returns the same shape as the list, with the latest agenda's text and the list of 'A' items adopted. 404 with `reason_code: not_found` if absent.",
)
def get_council_meeting(
    item_id: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _register_meeting(db, item_id)


# --------------------------------------------------------------------------- #
# 2. Council voting results: the voting-result sheets (27 Dec 2026)          #
# --------------------------------------------------------------------------- #
class CouncilVotingResultModel(CouncilRegisterItemModel):
    votes_for: Optional[int] = Field(None, description="Member States in favour. Null until the sheet's picture has been read.")
    votes_against: Optional[int] = None
    votes_abstention: Optional[int] = None
    country_votes: Optional[dict] = Field(None, description="Country code to 'for', 'against', 'abstain' or 'not_participating'. Read by machine from the picture on the sheet; null when the reading did not match the sheet.")
    tally_confidence: Optional[str] = Field(None, description="'high': the votes by State add up to the Yes, No, Abstain and Not participating totals printed on the sheet. 'low': they did not, and no vote is given. Older readings may still say 'medium' or 'unchecked': not compared with the totals.")
    title: str = Field(..., description="The name of the act voted on: the short name Brubru's legislative tracker gives the file where it agrees with the sheet, else the name printed on the sheet (budget votes always the sheet's).")
    document_date: Optional[date] = Field(None, description="The day the sheet was published in the Council's register. `published_from` and `published_to` filter on it. It can be days or weeks after the vote.")
    meeting_date: Optional[date] = Field(None, description="The day of the vote: the day of the Council meeting (the first day of a two-day meeting) or the day a written procedure ended. Null when the sheet does not say.")
    superseded_by: Optional[str] = Field(None, description="Id of the later revision of this sheet. Null for the current one. The list leaves superseded sheets out unless include_removed=true.")


def _vote_item(s: "votes_reg.Sheet") -> CouncilVotingResultModel:
    return CouncilVotingResultModel(
        id=s.id, content_type="voting_result", title=s.title, council_configuration=s.configuration,
        document_ref=s.reference, interinstitutional_ref=s.procedure, pdf_url=s.url, source_url=s.url,
        public_url=s.url, body_txt=s.body_txt, body_html=s.body_html, document_date=s.day,
        meeting_date=s.meeting_day,
        creation_date=s.created, updated_date=s.updated, votes_for=s.votes_for,
        votes_against=s.votes_against, votes_abstention=s.votes_abstention,
        country_votes=s.country_votes, tally_confidence=s.tally_confidence,
        superseded_by=s.superseded_by)


@votes_router.get(
    "",
    response_model=PaginatedResponse[CouncilVotingResultModel],
    summary="Council of the EU voting results: how each Member State voted on a legislative act",
    description="""**What it does**
Returns the voting-result sheets of the Council of the EU, newest first: the act voted on, the procedure file, the Council configuration, the sheet's text and PDF, and, where Brubru has read it, how each Member State voted.

**What it covers, and what it does not**
- One item for every voting-result sheet Brubru holds from the Council's public register, which it collects three times a day.
- The vote of each Member State is a picture on the sheet. Brubru reads it by machine for some sheets only and gives it only when it matches the totals printed on the sheet (`tally_confidence` 'high'); the others give null and say so. Older readings not yet compared with the totals are marked 'medium' or 'unchecked': check the PDF.
- When the Council re-issues a sheet (REV), only the latest revision is listed.
- Explanations of vote and statements are not included.

**When to use it**
To see which acts the Council voted on, find the vote on one procedure file, or check how a Member State voted.

**Input**
- `q`: words in the act's title, the Council reference or the sheet's text.
- `council_configuration`: GAC, FAC, ECOFIN, JHA, EPSCO, COMPET, TTE, AGRIFISH, ENVI, EYCS.
- `interinstitutional_ref`: a procedure file (format `YYYY/NNNN(COD)`).
- `published_from`, `published_to`: the date of the sheet, not of the meeting.
- `updated_from`, `updated_to`: when the item last changed in Brubru, for incremental sync.
- `limit` (default 25, max 100), `page` (1-indexed).
- `include_removed`: also list sheets a later revision replaced; each names its replacement in `superseded_by`.

**Try it**
```
GET /api/v2/council/council-voting-results?limit=5
```

**You get back**
A `PaginatedResponse` of items with `id`, `title`, `document_ref`, `interinstitutional_ref`, `council_configuration`, `votes_for`, `votes_against`, `votes_abstention`, `country_votes`, `pdf_url`, `public_url`, `body_txt`, `body_html`, `document_date`, `meeting_date`, `creation_date` and `updated_date`.

`title` is the name of the act alone: the short name Brubru's legislative tracker gives the file where it agrees with the sheet, else the name printed on the sheet (budget votes always the sheet's). Titles were improved on 29 December 2026 without moving `updated_date`: if you sync with `updated_from`, read the whole list again once. `meeting_date` is the day of the vote: the day of the Council meeting (the first day of a two-day meeting) or the day a written procedure ended; null when the sheet does not say. `document_date` is the day the sheet was published in the register, which can be days or weeks later.""",
)
async def list_council_voting_results(
    request: Request,
    q: Optional[str] = Query(None),
    council_configuration: Optional[str] = Query(None),
    interinstitutional_ref: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
    include_removed: bool = Query(False),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilVotingResultModel]:
    code, needle = _code(council_configuration), (q or "").strip().lower()
    found = [s for s in votes_reg.load(db)
             if (include_removed or not s.superseded_by)
             and (not code or s.configuration == code)
             and (not interinstitutional_ref or s.procedure == interinstitutional_ref.strip())
             and (not needle or needle in f"{s.title} {s.reference} {s.body_txt}".lower())
             and _within(s.day, published_from, published_to)
             and _changed_within(s.updated, updated_from, updated_to)]
    data = [_vote_item(s) for s in found[(page - 1) * limit: page * limit]]
    return build_envelope(
        data, total=len(found), page=page, limit=limit,
        published_from=published_from, published_to=published_to,
        updated_from=updated_from, updated_to=updated_to,
        op_core_title="Council of the EU voting results", op_core_type="Council voting result",
        op_core_identifier=str(request.url),
    )


@votes_router.get(
    "/{item_id}",
    response_model=CouncilVotingResultModel,
    summary="One Council voting result by id: full text and the votes",
    description="""**What it does**
Returns one voting-result sheet with its text and, where Brubru has read it, the vote of each Member State.

**When to use it**
To open a result found in the list, or to refresh one you saved.

**Input**
- `item_id`: the `id` the list gives. An id saved before 27 December 2026 still works.

**Try it**
```
GET /api/v2/council/council-voting-results/{id from the list}
```

**You get back**
One item with the fields the list returns. 404 if there is no such result.""",
)
async def get_council_voting_result(
    item_id: PkUuid,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> CouncilVotingResultModel:
    sheets = votes_reg.load(db)
    found = next((s for s in sheets if s.id == item_id), None)
    if found is None:
        try:
            uuid.UUID(item_id)
            old = (db.query(CouncilRegisterItem)
                   .filter(CouncilRegisterItem.id == item_id,
                           CouncilRegisterItem.content_type == "voting_result").first())
        except ValueError:
            old = None
        if old is not None and old.document_ref:
            found = next((s for s in sheets if s.reference == old.document_ref), None)
    if found is None:
        raise HTTPException(status_code=404, detail={
            "reason_code": "not_found", "message": f"No voting result with id {item_id}"})
    return _vote_item(found)


# --------------------------------------------------------------------------- #
# 3. Council register (latest documents)                                      #
# --------------------------------------------------------------------------- #
@register_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="Council of the EU public register — latest documents",
    description=_DESC(
        "Returns the latest documents from the Council of the EU public document register — working-party notes, meeting documents (CM), Council notes (ST) — each with its document number, date, and a link to the PDF on the un-walled data.consilium store.",
        "To monitor what the Council's working parties and COREPER are circulating in near-real-time — the earliest signal of Council-side legislative activity.",
        "A `PaginatedResponse[CouncilRegisterItemModel]` of register documents.",
        "GET /api/v1/council-register?q=working+party",
    ),
)
async def list_council_register(
    request: Request,
    q: Optional[str] = Query(None),
    council_configuration: Optional[str] = Query(None),
    interinstitutional_ref: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return _list(db, request, "register_doc", q=q, council_configuration=council_configuration,
                 interinstitutional_ref=interinstitutional_ref, published_from=published_from,
                 published_to=published_to, updated_from=updated_from, updated_to=updated_to,
                 limit=limit, page=page, op_title="Council of the EU public register", op_type="Council register document")


@register_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One Council register document by id — full text",
    description="Fetch a single Council public-register document by the reference the list gives it. Returns the five datapoints. 404 if absent.",
)
async def get_council_register_document(
    item_id: PkUuid,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _detail(db, item_id, "register_doc")


# --------------------------------------------------------------------------- #
# 4. Council OJ agendas                                                        #
# --------------------------------------------------------------------------- #
@oj_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="Council of the EU meeting agendas: each provisional agenda, with its whole text",
    description=_agendas_desc("GET /api/v1/council-oj-agendas?council_configuration=ECOFIN", "/api/v1/council-documents"),
)
def list_council_oj_agendas(
    request: Request,
    q: Optional[str] = Query(None),
    council_configuration: Optional[str] = Query(None),
    interinstitutional_ref: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return _list_register_agendas(db, request, q=q, council_configuration=council_configuration,
                                  interinstitutional_ref=interinstitutional_ref, published_from=published_from,
                                  published_to=published_to, updated_from=updated_from, updated_to=updated_to,
                                  limit=limit, page=page)


@oj_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One Council meeting agenda by id: its whole text",
    description="Fetch one Council meeting agenda by the `id` the list gives it, or by its Council reference (`ST 16922 2026 INIT` or `ST-16922-2026-INIT`). Returns the agenda's whole text and the five datapoints. 404 with `reason_code: not_found` if absent.",
)
def get_council_oj_agenda(
    item_id: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _register_agenda(db, item_id)


# --------------------------------------------------------------------------- #
# 5. Council preparatory bodies                                               #
# --------------------------------------------------------------------------- #
@prep_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="Council of the EU preparatory bodies — COREPER and working-party meetings",
    description=_DESC(
        "Returns meetings of the Council's preparatory bodies — COREPER I/II and the working parties that do the technical groundwork before ministerial Council meetings.",
        "To track where on the Council ladder a file currently sits (working party -> COREPER -> Council), the most granular view of Council-side progress on a dossier.",
        "A `PaginatedResponse[CouncilRegisterItemModel]` of preparatory-body meetings.",
        "GET /api/v1/council-preparatory-bodies?q=land+transport",
    ),
)
async def list_council_preparatory_bodies(
    request: Request,
    q: Optional[str] = Query(None),
    council_configuration: Optional[str] = Query(None),
    interinstitutional_ref: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return _list(db, request, "preparatory_body", q=q, council_configuration=council_configuration,
                 interinstitutional_ref=interinstitutional_ref, published_from=published_from,
                 published_to=published_to, updated_from=updated_from, updated_to=updated_to,
                 limit=limit, page=page, op_title="Council of the EU preparatory bodies", op_type="Council preparatory body meeting")


@prep_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One Council preparatory-body meeting by id — full text",
    description="Fetch a single Council preparatory-body (COREPER / working party) meeting by the reference the list gives it. Returns the five datapoints. 404 if absent.",
)
async def get_council_preparatory_body(
    item_id: PkUuid,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _detail(db, item_id, "preparatory_body")


# --------------------------------------------------------------------------- #
# 6. Council press releases                                                    #
# --------------------------------------------------------------------------- #
@press_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="Council of the EU press releases — press releases and statements",
    description=_DESC(
        "Returns Council of the EU press releases and statements with their full text body — the official communication of Council decisions, agreements and ministerial remarks.",
        "To read the Council's own account of what it decided, in plain language, the moment it is published — the fastest authoritative narrative of Council outcomes.",
        "A `PaginatedResponse[CouncilRegisterItemModel]` of press releases.",
        "GET /api/v1/council-press-releases?q=defence",
    ),
)
async def list_council_press_releases(
    request: Request,
    q: Optional[str] = Query(None),
    council_configuration: Optional[str] = Query(None),
    interinstitutional_ref: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return _list(db, request, "press_release", q=q, council_configuration=council_configuration,
                 interinstitutional_ref=interinstitutional_ref, published_from=published_from,
                 published_to=published_to, updated_from=updated_from, updated_to=updated_to,
                 limit=limit, page=page, op_title="Council of the EU press releases", op_type="Council press release")


@press_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One Council press release by id — full text",
    description="Fetch a single Council press release by the reference the list gives it. The body is the full press-release text. Returns the five datapoints. 404 if absent.",
)
async def get_council_press_release(
    item_id: PkUuid,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _detail(db, item_id, "press_release")


# --------------------------------------------------------------------------- #
# 7. Council research papers                                                   #
# --------------------------------------------------------------------------- #
@research_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="Council of the EU research papers — ART (Analysis and Research Team) papers",
    description=_DESC(
        "Returns Council research papers published by the General Secretariat's Analysis and Research Team (ART) — foresight and analytical papers feeding Council strategic discussions. Each row links to the paper PDF.",
        "To mine the Council's in-house strategic analysis — an under-used source of where Council thinking is heading on cross-cutting themes.",
        "A `PaginatedResponse[CouncilRegisterItemModel]` of research papers. `public_url`/`pdf_url` point to the paper PDF.",
        "GET /api/v1/council-research-papers",
    ),
)
async def list_council_research_papers(
    request: Request,
    q: Optional[str] = Query(None),
    council_configuration: Optional[str] = Query(None),
    interinstitutional_ref: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return _list(db, request, "research_paper", q=q, council_configuration=council_configuration,
                 interinstitutional_ref=interinstitutional_ref, published_from=published_from,
                 published_to=published_to, updated_from=updated_from, updated_to=updated_to,
                 limit=limit, page=page, op_title="Council of the EU research papers", op_type="Council research paper")


@research_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One Council research paper by id — full text",
    description="Fetch a single Council ART research paper by the reference the list gives it. Returns the five datapoints; `pdf_url` is the paper PDF. 404 if absent.",
)
async def get_council_research_paper(
    item_id: PkUuid,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _detail(db, item_id, "research_paper")


# --------------------------------------------------------------------------- #
# 8. Council treaties & agreements                                            #
# --------------------------------------------------------------------------- #
@treaties_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="International agreements of the EU",
    description=_DESC(
        "Lists the international agreements of the European Union as published (from the Publications Office), newest first, plus one entry that links to the Council's treaties database.",
        "To find an agreement by name, date or CELEX number and read its text. Signature, ratification and entry-into-force details are in the Council's database, not here.",
        "A `PaginatedResponse[CouncilRegisterItemModel]`: `document_ref` is the CELEX number, `document_date` the date of the act, `public_url` the EUR-Lex page, `body_txt` the text (title and number only until the text has been read, or where no readable file exists).",
        "GET /api/v1/council-treaties-agreements",
    ),
)
async def list_council_treaties_agreements(
    request: Request,
    q: Optional[str] = Query(None),
    council_configuration: Optional[str] = Query(None),
    interinstitutional_ref: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return _list(db, request, "treaty_agreement", q=q, council_configuration=council_configuration,
                 interinstitutional_ref=interinstitutional_ref, published_from=published_from,
                 published_to=published_to, updated_from=updated_from, updated_to=updated_to,
                 limit=limit, page=page, op_title="Council of the EU treaties and agreements", op_type="Council treaty/agreement")


@treaties_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One Council treaties/agreements entry by id — full text",
    description="Fetch a single Council treaties-&-agreements entry by the reference the list gives it. Returns the five datapoints. 404 if absent.",
)
async def get_council_treaty_agreement(
    item_id: PkUuid,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _detail(db, item_id, "treaty_agreement")
