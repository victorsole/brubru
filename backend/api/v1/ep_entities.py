"""
/api/v1/{amendments, votes, ep-documents, press-releases, reports, opinions}

W3 P2 — EP entity endpoints not yet exposed in v1.

- /amendments      → mep_amendments (scraped EP committee amendments)
- /votes           → ep_roll_call_votes (Parliament's roll-call minutes)
- /votes/{id}/records → ep_member_votes per-MEP positions
- /ep-documents    → cross-committee unified view (committee_work + amendment_documents).
                     NOT minutes, texts_adopted or mep_amendments: the module docstring
                     claimed those for months and no branch ever read them.
- /press-releases  → first-class wrapper over publications.category=press_release
- /reports / /opinions → committee_work filtered by document type
"""

import logging
import re
from datetime import date, datetime, time
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import String, and_, cast, false as sa_false, func, or_, text
from sqlalchemy.orm import Session

from core.database import get_db
from models.committee_work import CommitteeWorkItem, CommitteeWorkStatusEnum
from models.ep_voting import EPMemberVote, EPVote, VoteResult
from models.institutional_publication import InstitutionalPublication
from models.legislative_train import LegislativeCarriage
from models.mep_amendment import AmendmentDocument, MEPAmendment
from models.user import User

from ._body import body_from_html, body_from_html_or_text, body_threshold_param, deprecated_body
from core.body_sources import read_body
from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope
from api.v1._date_bounds import UpperBoundDatetime
from api.v1._pagination import stable
from ._row_dates import row_created, row_updated

logger = logging.getLogger(__name__)


def _build_lc_lookup(db: Session, refs: List[Optional[str]]) -> Dict[str, "LegislativeCarriage"]:
    """Bulk-fetch legislative_carriages for a list of OEIL procedure refs.

    Used to enrich amendment_documents responses (titles + rapporteur fallback)
    with the canonical proposal title and any rapporteur info OEIL has on the
    procedure. The amendment_documents table only carries the doc-level
    rapporteur (PR/RD); for AD/PA opinions we fall through to LC.
    """
    clean = sorted({r for r in refs if r})
    if not clean:
        return {}
    rows = (
        db.query(LegislativeCarriage)
        .filter(LegislativeCarriage.oeil_procedure_ref.in_(clean))
        .all()
    )
    return {row.oeil_procedure_ref: row for row in rows}


def _referral_date(lc) -> "Optional[date]":
    """The date OEIL records the committee referral, or None."""
    events = getattr(lc, "oeil_key_events", None) or []
    days = []
    for e in events if isinstance(events, list) else []:
        kind = str((e or {}).get("event_type") or "").lower()
        if "committee referral" in kind:
            try:
                days.append(date.fromisoformat(str(e.get("date"))[:10]))
            except ValueError:
                continue
    return min(days) if days else None


def _oeil_procedure_dates(db: Session, refs: List[Optional[str]]) -> Dict[str, date]:
    """Per procedure in `oeil_procedures`: its committee referral, else the first key event.

    A work item whose carriage holds no referral (immunity cases, objections: 123 on
    15 Oct 2026) is dated from the OEIL procedure file itself. OEIL lists no event at all
    for a procedure still awaiting its committee, which then stays undated.
    """
    clean = sorted({r for r in refs if r})
    if not clean:
        return {}
    out: Dict[str, date] = {}
    rows = db.execute(text(
        "SELECT procedure_ref, key_events FROM oeil_procedures WHERE procedure_ref = ANY(:refs)"),
        {"refs": clean}).fetchall()
    for ref, events in rows:
        referral, first = [], []
        for e in events if isinstance(events, list) else []:
            try:
                d = date.fromisoformat(str((e or {}).get("date"))[:10])
            except ValueError:
                continue
            first.append(d)
            if "committee referral" in str((e or {}).get("event") or "").lower():
                referral.append(d)
        if referral or first:
            out[ref] = min(referral or first)
    return out


# The cover of a committee document names it: "DRAFT REPORT on menopause beyond a health
# issue: turning menopause into an economic, working and social priority (2026/2055(INI))".
_DOC_HEADING = re.compile(
    r"\b(DRAFT (?:INTERIM |SECOND |)REPORT|DRAFT OPINION|DRAFT RECOMMENDATION(?: FOR SECOND READING)?|"
    r"AMENDMENTS?|REPORT|OPINION)\s+((?:on|of|containing|to)\b.{10,600}?|[A-Z][^()]{10,600}?)\s*\((?=[^)]*(?:\d{4}/|COM\(|\d{5}/))")


def doc_title_from_text(text_body: Optional[str]) -> Optional[str]:
    """'Draft report on menopause beyond a health issue: ...' from the document's cover."""
    head = " ".join((text_body or "")[:3000].split())
    m = _DOC_HEADING.search(head)
    if not m:
        return None
    kind = m.group(1).capitalize()
    rest = m.group(2).strip().rstrip(" –-")
    return f"{kind} {rest}" if len(rest) >= 10 else None


def _enrich_doc_title(
    raw_title_template: str,
    procedure_ref: Optional[str],
    lc_lookup: Dict[str, "LegislativeCarriage"],
    text_body: Optional[str] = None,
) -> str:
    """Use the canonical LC title when we have it, then the title the document's own cover
    gives, and the 'doc_type for ref (committee)' template only when neither exists (394 of
    1,908 ep-documents served that template on 16 Oct 2026, 43 with an empty slot)."""
    if procedure_ref and procedure_ref in lc_lookup and lc_lookup[procedure_ref].title:
        return lc_lookup[procedure_ref].title
    words = re.sub(r"\s{2,}", " ", raw_title_template.replace(" for  (", " (")).replace("draft_", "Draft ")
    return doc_title_from_text(text_body) or words[:1].upper() + words[1:]


amendments_router = APIRouter(prefix="/amendments", tags=["v1-amendments"])
votes_router = APIRouter(prefix="/votes", tags=["v1-votes"])
ep_documents_router = APIRouter(prefix="/ep-documents", tags=["v1-ep-documents"])
press_releases_router = APIRouter(prefix="/press-releases", tags=["v1-press-releases"])
reports_router = APIRouter(prefix="/reports", tags=["v1-reports"])
opinions_router = APIRouter(prefix="/opinions", tags=["v1-opinions"])


# ============================================================================
# /amendments — EP committee amendments
# ============================================================================


def _amendment_body_cache(r) -> tuple:
    """_compose_amendment_body once per row, not once per field.

    The list builds 100 items a page and each needs both halves of the composition;
    calling the composer twice doubles the string work for nothing.
    """
    cached = getattr(r, "_brubru_body", None)
    if cached is None:
        cached = _compose_amendment_body(r)
        try:
            object.__setattr__(r, "_brubru_body", cached)
        except Exception:
            pass          # a read-only row still gets a correct answer, just uncached
    return cached


def _compose_amendment_body(r) -> tuple:
    """(plain, html) built from the amendment's own three text fields.

    A section is omitted when its field is empty rather than printed as an empty
    heading, so a row with no justification does not read as a document that has one.
    Returns (None, None) when the amendment carries no text at all, because an empty
    composition is worse than an absent one: it passes a non-null check while saying
    nothing.
    """
    sections = [
        ("Original text", getattr(r, "original_text", None)),
        ("Amendment", getattr(r, "proposed_text", None)),
        ("Justification", getattr(r, "justification", None)),
    ]
    present = [(label, value.strip()) for label, value in sections
               if isinstance(value, str) and value.strip()]
    if not present:
        return None, None
    plain = "\n\n".join(f"{label}\n{value}" for label, value in present)
    html = "".join(f"<h3>{label}</h3><p>{value}</p>" for label, value in present)
    return plain, html


class AmendmentItem(BaseModel):
    id: str
    procedure_reference: str
    committee_code: str
    pe_reference: str
    amendment_number: int
    author_names: list = Field(default_factory=list)
    political_group: Optional[str] = None
    on_behalf_of_group: bool = False
    element_type: str
    element_number: Optional[str] = None
    element_reference: str
    amendment_type: str
    original_text: Optional[str] = None
    proposed_text: Optional[str] = None
    justification: Optional[str] = None
    source_url: str
    document_date: Optional[date] = None
    scraped_at: Optional[datetime] = None
    # public_url is contracted on every item. It was absent here, so
    # /api/v2/parliament/amendments returned it null on all 64,077 rows while the
    # doceo link sat on the same item as source_url.
    public_url: Optional[str] = Field(
        None, description="The amendment document on doceo (its source_url).")
    # body_txt / body_html were ABSENT from this item entirely -- not null, missing --
    # on all 64,077 rows, so the endpoint did not meet the five-datapoint contract,
    # while the table held the amendment text all along (64,030 rows carry
    # original_text and 64,066 proposed_text). Composed from the amendment's own
    # fields: what the text says now, what the amendment proposes, and why.
    body_txt: Optional[str] = Field(
        None, description="Plain-text composition: the original text, the proposed text and the justification.")
    body_html: Optional[str] = Field(
        None, description="HTML composition of the same three fields.")
    creation_date: Optional[datetime] = Field(
        None, description="When Brubru first captured this amendment.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


@amendments_router.get(
    "/{amendment_id}",
    response_model=AmendmentItem,
    summary="Look up one EP committee amendment by its internal UUID",
    description="""**What it does**
Fetches a single EP committee amendment by its Brubru-internal UUID. Returns the original text being amended, the proposed text, the justification, the author MEPs, the political group context (or whether tabled on behalf of a group), and the doceo URL.

**When to use it**
After locating an amendment via the list endpoint, use this to fetch the full record (with original + proposed text for diff rendering) — particularly useful for embedding in a comparison view in Amendator or in an advocacy briefing.

**Input**
- `amendment_id` (path) — Brubru UUID (returned in `id` from the list endpoint).

**Try it**
```
GET /api/v1/amendments/<uuid>
```

**You get back**
A single `AmendmentItem` (same shape as the list endpoint's `data[i]`), or HTTP 404 with `reason_code: not_found`.

**Data freshness**
Same as the list endpoint — synced every 12 hours (02:00 / 14:00 UTC, warm tier) from EP doceo committee meeting documents.""",
)
async def get_amendment_detail(
    amendment_id: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> AmendmentItem:
    r = db.query(MEPAmendment).filter(MEPAmendment.id == amendment_id).first()
    if not r:
        raise HTTPException(status_code=404, detail={
            "error": f"Amendment {amendment_id} not found",
            "reason_code": "not_found",
            "resource": "amendment",
            "id": amendment_id,
        })
    return AmendmentItem(
        id=str(r.id), procedure_reference=r.procedure_reference,
        committee_code=r.committee_code, pe_reference=r.pe_reference,
        amendment_number=r.amendment_number,
        author_names=list(r.author_names or []),
        political_group=r.political_group, on_behalf_of_group=bool(r.on_behalf_of_group),
        element_type=r.element_type, element_number=r.element_number,
        element_reference=r.element_reference, amendment_type=r.amendment_type,
        original_text=r.original_text, proposed_text=r.proposed_text,
        justification=r.justification, source_url=r.source_url,
        body_txt=_amendment_body_cache(r)[0], body_html=_amendment_body_cache(r)[1],
        document_date=r.document_date, scraped_at=r.scraped_at,
        public_url=r.source_url,
        creation_date=getattr(r, "first_seen", None) or r.scraped_at,
        updated_date=row_updated(r),
    )


@amendments_router.get(
    "",
    response_model=PaginatedResponse[AmendmentItem],
    summary="EP committee amendments — what MEPs propose to change in a draft regulation",
    description="""**What it does**
Returns the individual amendments tabled by MEPs in EP committee meetings — the building blocks of co-decision negotiation. Each amendment carries the procedure reference, the committee, the document PE reference, the amendment number, the author MEPs + political group context, the element being amended (recital/article/paragraph), and crucially the side-by-side text: `original_text` (what's currently proposed) + `proposed_text` (the MEPs' alternative) + `justification`.

**When to use it**
This is the canonical surface for amendment-tracking advocacy. Common patterns: filter by `procedure_reference` to see all amendments on the AI Act, by `political_group` + `procedure_reference` to see what the Greens want to change, or by `committee` to follow ENVI's amendment activity. The `amendment_type` filter (`modification` / `suppression` / `addition`) lets you isolate where MEPs want to delete text vs add new provisions.

**Input**
- `procedure_reference` — OEIL reference (e.g. `2025/0419(COD)`).
- `committee` — 4-letter committee code (e.g. `ENVI`).
- `political_group` — code (e.g. `EPP`, `S&D`).
- `pe_reference` — EP document PE reference.
- `amendment_type` — `modification` / `suppression` / `addition`.
- `element_type` — `recital` / `article` / `paragraph` / `subparagraph`.
- `q` — substring search on element_reference + proposed_text.
- `published_from`, `published_to` — date filter on `document_date`.
- `updated_from`, `updated_to` — incremental sync.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/amendments?procedure_reference=2025/0419(COD)&committee=ENVI&limit=50
GET /api/v1/amendments?political_group=S%26D&q=CBAM
```

**You get back**
A `PaginatedResponse[AmendmentItem]` envelope. Each item carries `procedure_reference`, `committee_code`, `pe_reference`, `amendment_number`, `author_names`, `political_group`, `on_behalf_of_group`, `element_type`, `element_number`, `element_reference`, `amendment_type`, `original_text`, `proposed_text`, `justification`, `source_url`, `document_date`.

**Data freshness**
Synced every 12 hours (02:00 / 14:00 UTC, warm tier) from EP doceo committee meeting documents. Amendments appear on doceo within hours of committee tabling deadlines; 12h sync catches them inside the half-day window.""",
)
async def list_amendments(
    request: Request,
    procedure_reference: Optional[str] = Query(None),
    committee: Optional[str] = Query(None),
    political_group: Optional[str] = Query(None),
    pe_reference: Optional[str] = Query(None),
    amendment_type: Optional[str] = Query(None, description="modification | suppression | addition"),
    element_type: Optional[str] = Query(None),
    q: Optional[str] = Query(None, description="Substring on element_reference + proposed_text"),
    published_from: Optional[date] = Query(None, description="document_date >= value"),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AmendmentItem]:
    query = db.query(MEPAmendment)
    filters = []
    if procedure_reference:
        filters.append(MEPAmendment.procedure_reference == procedure_reference)
    if committee:
        filters.append(MEPAmendment.committee_code == committee.upper())
    if political_group:
        filters.append(MEPAmendment.political_group == political_group.upper())
    if pe_reference:
        filters.append(MEPAmendment.pe_reference == pe_reference)
    if amendment_type:
        filters.append(MEPAmendment.amendment_type == amendment_type.lower())
    if element_type:
        filters.append(MEPAmendment.element_type == element_type.lower())
    if published_from:
        filters.append(MEPAmendment.document_date >= published_from)
    if published_to:
        filters.append(MEPAmendment.document_date <= datetime.combine(published_to, time.max))
    if updated_from:
        # scraped_at answers "when did we last look at it", so a re-scrape that found
        # nothing new would report the whole corpus as changed. updated_at is the
        # change signal, populated on every row and guarded by the trigger in
        # migration 248 so it moves only when a field actually differs.
        filters.append(MEPAmendment.updated_at >= updated_from)
    if updated_to:
        filters.append(MEPAmendment.updated_at <= updated_to)
    if q:
        like = f"%{q}%"
        filters.append(or_(
            MEPAmendment.element_reference.ilike(like),
            MEPAmendment.proposed_text.ilike(like),
        ))
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    rows = (
        stable(query.order_by(MEPAmendment.document_date.desc().nullslast(), MEPAmendment.amendment_number.asc()))
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    data = [
        AmendmentItem(
            id=str(r.id),
            procedure_reference=r.procedure_reference,
            committee_code=r.committee_code,
            pe_reference=r.pe_reference,
            amendment_number=r.amendment_number,
            author_names=list(r.author_names or []),
            political_group=r.political_group,
            on_behalf_of_group=bool(r.on_behalf_of_group),
            element_type=r.element_type,
            element_number=r.element_number,
            element_reference=r.element_reference,
            amendment_type=r.amendment_type,
            original_text=r.original_text,
            proposed_text=r.proposed_text,
            justification=r.justification,
            source_url=r.source_url,
            document_date=r.document_date,
            scraped_at=r.scraped_at,
            public_url=r.source_url,
            body_txt=_amendment_body_cache(r)[0], body_html=_amendment_body_cache(r)[1],
            creation_date=getattr(r, "first_seen", None) or r.scraped_at,
            updated_date=row_updated(r),
        )
        for r in rows
    ]
    return build_envelope(
        data, total=total, page=page, limit=limit,
        published_from=published_from, published_to=published_to,
        updated_from=updated_from, updated_to=updated_to,
    )


# ============================================================================
# /votes — EP roll-call votes
# ============================================================================


class VoteItem(BaseModel):
    id: str
    htv_id: Optional[int] = Field(
        None,
        description=(
            "HowTheyVote's id. NULL since 30 Sep 2026: votes now come from the EP's own "
            "doceo roll-call register, which has no HowTheyVote id. Kept in the response "
            "so the field a client already reads does not disappear. Use `id`."
        ),
    )
    timestamp: datetime
    display_title: str
    reference: Optional[str] = None
    description: Optional[str] = None
    procedure_reference: Optional[str] = None
    procedure_type: Optional[str] = None
    procedure_stage: Optional[str] = None
    amendment_number: Optional[str] = None
    is_main: bool = False
    count_for: Optional[int] = Field(0, description="Votes for. Null when Parliament decided by show of hands: no count is taken.")
    count_against: Optional[int] = Field(0, description="Votes against. Null for a show of hands.")
    count_abstention: Optional[int] = Field(0, description="Abstentions. Null for a show of hands.")
    count_did_not_vote: int = 0
    result: Optional[str] = None
    texts_adopted_reference: Optional[str] = None
    updated_at: Optional[datetime] = None
    # 5 mandatory Brubru v1 datapoints.
    public_url: Optional[str] = Field(
        None,
        description="The sitting's roll-call minutes on europarl.europa.eu (a committee vote: the committee report).",
    )
    body_txt: Optional[str] = Field(
        None,
        description="Plain-text composition: title + reference + procedure + tallies + result.",
    )
    body_html: Optional[str] = Field(
        None,
        description="HTML composition of the same fields.",
    )
    document_date: Optional[date] = Field(
        None,
        description="Vote date (date-only view of timestamp).",
    )
    creation_date: Optional[datetime] = Field(
        None,
        description="When Brubru last refreshed this vote (alias of updated_at).",
    )
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Same value as updated_at; updated_date is the name every Brubru item uses.")


def _rollcall_to_item(r) -> "VoteItem":
    """An ep_roll_call_votes row in the SHAPE A CLIENT ALREADY POLLS.

    The endpoint served `ep_votes` from 13 May 2026. Migration 098 created the doceo
    roll-call store on 4 June and said "we deliberately do NOT touch" ep_votes -- a
    decision taken from the writer's side, with nobody asking who was reading it. Four
    months later the endpoint was still serving 15 hardcoded seed rows while 465 real
    votes and 178,542 per-MEP records sat one table away.

    The field NAMES are kept rather than corrected, because GovClipping polls them daily
    and a rename is the same harm we spent this week removing. `htv_id` has no meaning
    here and is null; the new facts (level, committee, breakdowns) are additions.
    """
    import html as _html
    title = r.title or (r.report_ref or "")
    # The roll-call store writes "adopted"/"rejected"; the published contract has always
    # said ADOPTED | REJECTED | UNKNOWN, and a client filtering on it would silently
    # match nothing if the case changed under them.
    result = (r.result or "").upper() or None
    public_url = r.source_url
    # vote_date is a DATE here and the contract's `timestamp` is a datetime. Midnight on
    # the vote day is the honest widening: we do not know the time, and inventing one
    # would put a precision in the field that the source never gave us.
    # sitting_date is the source's own fallback, not an invented one. One row in 465
    # carries neither, and it is a Council vote, which this endpoint no longer serves.
    raw_when = r.vote_date or r.sitting_date
    when = (datetime.combine(raw_when, datetime.min.time())
            if isinstance(raw_when, date) and not isinstance(raw_when, datetime)
            else raw_when)
    lines = [title]
    parts_html = [f"<h2>{_html.escape(title)}</h2>"]
    for k, v in [
        ("Level", r.level),
        ("Subject", r.subject),
        ("Vote type", r.vote_type),
        ("Committee", r.committee_code),
        ("Report", r.report_ref),
        ("Procedure", r.procedure_ref),
        ("Texts adopted", r.ta_reference),
        ("For", r.votes_for),
        ("Against", r.votes_against),
        ("Abstention", r.votes_abstention),
        ("Result", result),
        ("Vote date", r.vote_date),
    ]:
        # A count of 0 is a fact and is shown; a missing count (show of hands) is not.
        if v in (None, ""):
            continue
        lines.append(f"{k}: {v}")
        parts_html.append(f"<p><strong>{_html.escape(k)}:</strong> {_html.escape(str(v))}</p>")
    # The row already holds how each political group and each country voted. The body
    # carried only the totals, so a vote read as "For 330, Against 300" with none of the
    # content that makes a roll-call useful, and the walk showed 431 of 433 bodies under
    # 400 characters (median 265). A vote has no document text; this is the fullest
    # honest body it has.
    def _tally(label, breakdown):
        if not isinstance(breakdown, dict) or not breakdown:
            return
        cells = []
        for who in sorted(breakdown):
            t = breakdown[who]
            if isinstance(t, dict):
                cells.append(f"{who} {t.get('+', 0)}/{t.get('-', 0)}/{t.get('0', 0)}")
            elif t not in (None, ""):
                # A shape other than for/against/abstain counts: say what the source
                # holds rather than guess at it or crash the whole page.
                cells.append(f"{who} {t}")
        text_line = f"{label} (for/against/abstain): " + "; ".join(cells)
        lines.append(text_line)
        parts_html.append(f"<p><strong>{_html.escape(label)} (for/against/abstain):</strong> "
                          f"{_html.escape('; '.join(cells))}</p>")
    _tally("By political group", r.group_breakdown)
    _tally("By country", r.country_breakdown)
    return VoteItem(
        id=str(r.id),
        htv_id=None,
        timestamp=when,
        display_title=title,
        reference=r.report_ref,
        description=r.subject,
        procedure_reference=r.procedure_ref,
        # The procedure reference names its type: 2024/0123(COD) -> COD.
        procedure_type=(re.search(r"\(([A-Z]{3})\)\s*$", r.procedure_ref or "") or [None, None])[1],
        procedure_stage=r.level,
        amendment_number=None,
        is_main=(r.level == "plenary"),
        # A show of hands has no count: null, never 0 (a 0/0/0 vote reads as nobody voting).
        count_for=None if r.votes_for is None else int(r.votes_for),
        count_against=None if r.votes_against is None else int(r.votes_against),
        count_abstention=None if r.votes_abstention is None else int(r.votes_abstention),
        count_did_not_vote=0,
        result=result,
        texts_adopted_reference=r.ta_reference,
        updated_at=r.updated_at,
        public_url=public_url,
        body_txt="\n".join(lines),
        body_html="".join(parts_html),
        document_date=(raw_when if isinstance(raw_when, date)
                       and not isinstance(raw_when, datetime)
                       else (raw_when.date() if raw_when else None)),
        creation_date=row_created(r),
        updated_date=row_updated(r),
    )


def _vote_row_to_item(r: "EPVote") -> "VoteItem":
    """Build a VoteItem with the 5 mandatory v1 datapoints populated."""
    import html as _html
    title = r.display_title or (r.reference or "")
    lines = [title]
    parts_html = [f"<h2>{_html.escape(title)}</h2>"]
    for k, v in [
        ("HowTheyVote ID", r.htv_id),
        ("Reference", r.reference),
        ("Procedure", r.procedure_reference),
        ("Stage", r.procedure_stage),
        ("Amendment", r.amendment_number),
        ("For", r.count_for),
        ("Against", r.count_against),
        ("Abstention", r.count_abstention),
        ("Did not vote", r.count_did_not_vote),
        ("Result", r.result.value if hasattr(r.result, "value") else r.result),
        ("Texts adopted", r.texts_adopted_reference),
        ("Vote timestamp", r.timestamp),
    ]:
        if v in (None, "", 0) and k not in ("For", "Against", "Abstention", "Did not vote"):
            continue
        lines.append(f"{k}: {v}")
        parts_html.append(f"<p><strong>{_html.escape(k)}:</strong> {_html.escape(str(v))}</p>")
    public_url = f"https://howtheyvote.eu/votes/{r.htv_id}" if r.htv_id else None
    return VoteItem(
        id=str(r.id),
        htv_id=r.htv_id,
        timestamp=r.timestamp,
        display_title=r.display_title,
        reference=r.reference,
        description=r.description,
        procedure_reference=r.procedure_reference,
        procedure_type=r.procedure_type.value if hasattr(r.procedure_type, "value") else (str(r.procedure_type) if r.procedure_type else None),
        procedure_stage=r.procedure_stage,
        amendment_number=r.amendment_number,
        is_main=bool(r.is_main),
        count_for=int(r.count_for or 0),
        count_against=int(r.count_against or 0),
        count_abstention=int(r.count_abstention or 0),
        count_did_not_vote=int(r.count_did_not_vote or 0),
        result=r.result.value if hasattr(r.result, "value") else (str(r.result) if r.result else None),
        texts_adopted_reference=r.texts_adopted_reference,
        updated_at=r.updated_at,
        # 5 mandatory datapoints
        public_url=public_url,
        body_txt="\n".join(lines),
        body_html="<article>" + "".join(parts_html) + "</article>",
        document_date=r.timestamp.date() if hasattr(r.timestamp, "date") and r.timestamp else None,
        creation_date=row_created(r),
        updated_date=row_updated(r),
    )


def _require_vote_uuid(vote_id: str) -> None:
    """An id that is not a UUID names no vote: the database would raise on it (500)."""
    try:
        UUID(vote_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={
            "error": f"Vote {vote_id} not found", "reason_code": "not_found",
            "resource": "vote", "id": vote_id,
        })


@votes_router.get(
    "",
    response_model=PaginatedResponse[VoteItem],
    summary="EP roll-call votes — the decisive plenary and committee votes, with tallies",
    description="""**What it does**
The final plenary vote on each text Parliament adopted, as EP Open Data records it, with each MEP's choice read from Parliament's own roll-call minutes (the sitting's PV-...-RCV document, its HTML page or, where that page is interactive, its XML) when the vote was a roll call, and the committee's final vote on the report where the committee report records one. Each row carries the text's title, the procedure, the report reference, the for / against / abstention counts, ADOPTED or REJECTED, the vote date, and in `body_txt` the breakdown by political group and by country. Plenary votes are held from 17 July 2024, the start of the 10th term. One row per decisive vote, never a vote on an amendment or a paragraph: when Parliament adopted the text by show of hands, no count is taken and the three counts are null (`description` reads `Final vote (show of hands)`); when the final vote was taken on one amendment (a provisional agreement voted as `Am 46`), `description` reads `Final vote (Am 46)`. `amendment_number` is null; `count_did_not_vote` is 0 because the minutes list no such count; `htv_id` is null (see the field). `procedure_stage` says whether the vote is `plenary` or `committee`; `procedure_type` is read from the procedure reference.

Filterable by procedure, vote reference, main-vote-only, result, full-text search, and incremental sync.

**When to use it**
- Track how a specific legislative file was voted in plenary.
- Aggregate vote tallies by procedure or rapporteur.
- Build dashboards of EP plenary activity.
- Link to per-MEP voting positions via `/api/v1/votes/{vote_id}/records`.

**Input**
- `procedure_reference` — e.g. `2024/0123(COD)`.
- `reference` — e.g. `A10-0142/2026` (the EP committee report being voted on).
- `is_main` — true to exclude amendment-level votes.
- `result` — `ADOPTED | REJECTED | UNKNOWN`.
- `q` — substring on `display_title`.
- `published_from` / `published_to` — timestamp range.
- `updated_from`, `updated_to` — incremental-sync window.
- `limit` (1–100, default 50), `page` (default 1).

**Try it**
```
GET /api/v1/votes?procedure_reference=2024%2F0106(COD)
GET /api/v1/votes?is_main=true&result=ADOPTED&limit=20
```

**You get back**
Paginated `VoteItem` envelope. `public_url` is the sitting's roll-call minutes on europarl.europa.eu (a committee vote: the committee report). All 5 mandatory datapoints present per row.

**Data freshness**
Synced in the fast tier (01:00, 09:00, 15:00 and 21:00 Brussels time) from Parliament's roll-call minutes, the six newest sittings each run; a sitting's votes appear once its minutes are published.
""",
)
async def list_votes(
    request: Request,
    procedure_reference: Optional[str] = Query(None),
    reference: Optional[str] = Query(None, description="Vote reference (e.g. A10-XXXX/2026)"),
    is_main: Optional[bool] = Query(None),
    result: Optional[str] = Query(None, description="ADOPTED | REJECTED | UNKNOWN"),
    q: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None, description="timestamp >= value"),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[VoteItem]:
    # ep_roll_call_votes, not ep_votes: the doceo store is the one the sync writes and
    # the one MEUB reads. ep_votes held 15 hardcoded seed rows and nothing since April.
    from models.ep_vote import EpVote as RollCallVote

    # EP votes only. ep_roll_call_votes also holds 32 Council QMV votes, written by the
    # separate votes_council sync; serving those here would attribute a Council decision
    # to the Parliament. They need their own route under /council, which does not exist
    # yet and is filed rather than bolted on here.
    query = db.query(RollCallVote).filter(RollCallVote.level.in_(("plenary", "committee")))
    # A row with neither a vote date nor a sitting date cannot fill the required `timestamp`:
    # one such committee vote turned every page into a 500 on 15 Oct 2026 (17:20-17:45 UTC).
    # The sync no longer writes one; this keeps a stray row from breaking the endpoint.
    query = query.filter(or_(RollCallVote.vote_date.isnot(None), RollCallVote.sitting_date.isnot(None)))
    filters = []
    if procedure_reference:
        filters.append(RollCallVote.procedure_ref == procedure_reference)
    if reference:
        filters.append(RollCallVote.report_ref == reference)
    if is_main is not None:
        # "main" meant the plenary vote rather than a sub-amendment; the doceo store
        # says the same thing with `level`.
        filters.append(RollCallVote.level == ("plenary" if is_main else "committee"))
    if result:
        filters.append(func.upper(RollCallVote.result) == result.upper())
    if q:
        filters.append(RollCallVote.title.ilike(f"%{q}%"))
    if published_from:
        filters.append(RollCallVote.vote_date >= published_from)
    if published_to:
        filters.append(RollCallVote.vote_date <= datetime.combine(published_to, datetime.max.time()))
    if updated_from:
        filters.append(RollCallVote.updated_at >= updated_from)
    if updated_to:
        filters.append(RollCallVote.updated_at <= updated_to)
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    rows = stable(query.order_by(RollCallVote.vote_date.desc())).offset((page - 1) * limit).limit(limit).all()
    data = [_rollcall_to_item(r) for r in rows]
    return build_envelope(
        data, total=total, page=page, limit=limit,
        published_from=published_from, published_to=published_to,
        updated_from=updated_from, updated_to=updated_to,
    )


class MemberVoteItem(BaseModel):
    member_id: str = Field(
        ...,
        description=(
            "The MEP as the source names them. Since 30 Sep 2026 this is the name printed "
            "in the EP's own doceo roll-call, not a HowTheyVote numeric id."
        ),
    )
    position: str = Field(..., description="FOR | AGAINST | ABSTENTION.")
    country_code: Optional[str] = Field(
        None,
        description=(
            "NULL where the roll-call does not print it: 177,705 of 178,542 records carry "
            "no country, because doceo groups MEPs by political group and only some "
            "pages give the delegation. Null means not published, never 'unknown EU'."
        ),
    )
    group_code: Optional[str] = Field(
        None, description="Political group as doceo prints it (ECR, S&D, Verts/ALE, The Left, NI)."
    )
    # 5 mandatory Brubru v1 datapoints. /votes/{vote_id}/records is a per-MEP
    # subview of a single vote; the vote-level URL applies to every row.
    public_url: Optional[str] = Field(
        None,
        description="The parent vote's roll-call minutes on europarl.europa.eu (so each row links back to the vote).",
    )
    body_txt: Optional[str] = Field(
        None,
        description="Plain-text composition: MEP id + position + country + group.",
    )
    body_html: Optional[str] = Field(
        None,
        description="HTML composition.",
    )
    document_date: Optional[date] = Field(
        None,
        description="Date of the parent vote.",
    )
    creation_date: Optional[datetime] = Field(
        None,
        description="When the parent vote was last refreshed.",
    )
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


@votes_router.get(
    "/{vote_id}/records",
    response_model=PaginatedResponse[MemberVoteItem],
    summary="Per-MEP voting records for a single roll-call vote",
    description="""**What it does**
Per-MEP vote positions (FOR / AGAINST / ABSTENTION / DID_NOT_VOTE) for one specific roll-call vote. Joins `ep_member_votes` to `ep_votes` so callers can see exactly how each named MEP voted, with their country and political-group code at the moment of the vote.

**When to use it**
- Build a "how did my MEP vote?" widget for any specific roll-call.
- Aggregate per-group or per-country breakdowns.
- Feed group-cohesion analysis or position-prediction models.

**Input**
- `vote_id` (path) — the vote's `id` (UUID) from the list.
- `group` — EP group code (e.g. `EPP`, `S&D`, `Renew`).
- `country` — ISO-2 (e.g. `DE`, `FR`).
- `position` — `FOR | AGAINST | ABSTENTION | DID_NOT_VOTE`.
- `limit` (1–500, default 100), `page` (default 1).

**Try it**
```
GET /api/v1/votes/{vote_id}/records?group=EPP
GET /api/v1/votes/{vote_id}/records?country=DE&position=AGAINST
```

**You get back**
Paginated `MemberVoteItem` envelope. `public_url` on each row is the parent vote's roll-call minutes on europarl.europa.eu. All 5 mandatory datapoints present per row.

**Data freshness**
Synced in the fast tier (01:00, 09:00, 15:00 and 21:00 Brussels time) from Parliament's roll-call minutes, the six newest sittings each run; a sitting's votes appear once its minutes are published.
""",
)
async def list_member_votes(
    vote_id: str,
    group: Optional[str] = Query(None),
    country: Optional[str] = Query(None),
    position: Optional[str] = Query(None, description="FOR | AGAINST | ABSTENTION | DID_NOT_VOTE"),
    limit: int = Query(100, ge=1, le=500),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[MemberVoteItem]:
    # ep_member_votes holds 0 rows and always has; the per-MEP data lives in
    # ep_roll_call_records (178,542 rows), written by the same doceo sync as the votes.
    from models.ep_vote import EpVote as RollCallVote, EpVoteRecord as RollCallRecord

    _require_vote_uuid(vote_id)
    vote = (db.query(RollCallVote)
              .filter(RollCallVote.id == vote_id,
                      RollCallVote.level.in_(("plenary", "committee")))
              .first())
    if not vote:
        raise HTTPException(status_code=404, detail={
            "error": f"Vote {vote_id} not found", "reason_code": "not_found",
            "resource": "vote", "id": vote_id,
        })
    # The doceo record keeps the EP's own vocabulary: political_group, country and a
    # vote_choice of '+' / '-' / '0'. The published contract speaks group_code,
    # country_code and FOR / AGAINST / ABSTENTION, so the mapping happens here rather
    # than changing words a client already filters on.
    _CHOICE_TO_POSITION = {"+": "FOR", "-": "AGAINST", "0": "ABSTENTION"}
    _POSITION_TO_CHOICE = {v: k for k, v in _CHOICE_TO_POSITION.items()}

    query = db.query(RollCallRecord).filter(RollCallRecord.vote_id == vote_id)
    if group:
        query = query.filter(func.upper(RollCallRecord.political_group) == group.upper())
    if country:
        query = query.filter(func.upper(RollCallRecord.country) == country.upper())
    if position:
        choice = _POSITION_TO_CHOICE.get(position.upper())
        if choice is None:
            raise HTTPException(status_code=422, detail={
                "error": f"position must be one of {sorted(_POSITION_TO_CHOICE)}",
                "reason_code": "invalid_parameter", "resource": "vote_record",
                "id": position,
            })
        query = query.filter(RollCallRecord.vote_choice == choice)
    total = query.count()
    rows = stable(query).offset((page - 1) * limit).limit(limit).all()
    parent_url = vote.source_url
    _pd = vote.vote_date or vote.sitting_date
    parent_date = _pd.date() if hasattr(_pd, "date") else _pd
    import html as _html
    data = []
    for r in rows:
        position = _CHOICE_TO_POSITION.get(r.vote_choice, str(r.vote_choice))
        member = r.mep_name
        lines = [
            f"MEP {member}",
            f"Position: {position}",
            f"Country: {r.country}",
            f"Group: {r.political_group}",
        ]
        parts_html = [
            f"<p><strong>MEP:</strong> {_html.escape(str(member))}</p>",
            f"<p><strong>Position:</strong> {_html.escape(position)}</p>",
            f"<p><strong>Country:</strong> {_html.escape(r.country or '')}</p>",
            f"<p><strong>Group:</strong> {_html.escape(r.political_group or '')}</p>",
        ]
        data.append(MemberVoteItem(
            member_id=str(member),
            position=position,
            country_code=r.country,
            group_code=r.political_group,
            public_url=parent_url,
            body_txt="\n".join(lines),
            body_html="<article>" + "".join(parts_html) + "</article>",
            document_date=parent_date,
            creation_date=row_created(vote),
            updated_date=row_updated(vote),
        ))
    return build_envelope(data, total=total, page=page, limit=limit)


@votes_router.get(
    "/{vote_id}",
    response_model=VoteItem,
    summary="Look up one EP roll-call vote by its id — full tallies and the roll-call minutes",
    description="""**What it does**
Returns one EP roll-call vote: title, procedure, report, tallies, result, the breakdown by group and country, and the link to Parliament's roll-call minutes.

**When to use it**
After locating a vote via the list endpoint, use this to fetch the full record (with all tallies + ADOPTED/REJECTED result) for embedding in an analysis or a chat answer. To get the per-MEP breakdown of the same vote, follow up with `/api/v1/votes/{vote_id}/records`.

**Input**
- `vote_id` (path) — the vote's `id` (UUID) from the list.

**Try it**
```
GET /api/v1/votes/{vote_id}
```

**You get back**
A `VoteItem` with all 5 mandatory datapoints. `public_url` is the sitting's roll-call minutes on europarl.europa.eu.

**Data freshness**
Synced in the fast tier (01:00, 09:00, 15:00 and 21:00 Brussels time) from Parliament's roll-call minutes, the six newest sittings each run; a sitting's votes appear once its minutes are published.
""",
)
async def get_vote_detail(
    vote_id: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> VoteItem:
    # Same store as the list, or every id the list hands out would 404 here.
    from models.ep_vote import EpVote as RollCallVote

    _require_vote_uuid(vote_id)
    r = (db.query(RollCallVote)
           .filter(RollCallVote.id == vote_id,
                   RollCallVote.level.in_(("plenary", "committee")))
           .first())
    if not r:
        raise HTTPException(status_code=404, detail={
            "error": f"Vote {vote_id} not found", "reason_code": "not_found",
            "resource": "vote", "id": vote_id,
        })
    return _rollcall_to_item(r)


# ============================================================================
# /ep-documents — Unified cross-committee EP documents view
# ============================================================================

# `document_type` is normalised across two very different source tables, and a value the
# endpoint cannot serve used to filter NEITHER branch, so `document_type=report` (and any
# typo) came back with the whole corpus. Both branches are filtered now, and a value no
# branch can serve is a 422 rather than a silent full result or a silent empty one: an
# integrator needs to know that `report` is not a type this view has, not to guess whether
# the corpus is empty.
_AD_DOC_TYPES = ("draft_report", "amendments", "draft_recommendation", "opinion", "draft_opinion")


def _cw_document_type_sql():
    """SQL for what branch 2 EMITS as document_type: (stage or status or 'work_item').

    It must track the Python expression that builds the item below; if the two drift, the
    filter silently stops matching rows the endpoint is showing.
    """
    return func.coalesce(
        func.nullif(CommitteeWorkItem.stage, ""),
        cast(CommitteeWorkItem.status, String),
        "work_item",
    )


def _servable_document_types() -> tuple:
    """Types with a source. The committee-work side reports its STATUS as document_type,
    so those values are servable too, and are listed rather than hidden."""
    return tuple(_AD_DOC_TYPES) + tuple(
        e.value.lower() for e in CommitteeWorkStatusEnum
    ) + ("work_item",)


def _ep_doc_body(title, pairs):
    """(plain, html) composed from the row's own fields, skipping empty ones."""
    import html as _h
    rows = [(k, str(v).strip()) for k, v in pairs if v not in (None, "") and str(v).strip()]
    plain = "\n".join([title] + [f"{k}: {v}" for k, v in rows])
    html = f"<h2>{_h.escape(title)}</h2>" + "".join(
        f"<p><strong>{_h.escape(k)}:</strong> {_h.escape(v)}</p>" for k, v in rows)
    return plain, html


class EPDocumentItem(BaseModel):
    id: str
    source: str  # "committee_work" | "amendment_document" | "mep_amendment_set" | "text_adopted"
    document_type: str  # "draft_report" | "amendments" | "opinion" | a committee-work stage
    committee_code: Optional[str] = None
    procedure_reference: Optional[str] = None
    pe_reference: Optional[str] = None
    title: str
    rapporteur_name: Optional[str] = None
    document_date: Optional[date] = None
    document_url: Optional[str] = None
    total_amendments: Optional[int] = None
    last_updated: Optional[datetime] = None
    # The 5 mandatory Brubru v1 datapoints
    public_url: Optional[str] = Field(None, description="Canonical citizen URL (alias of document_url).")
    body_txt: Optional[str] = Field(None, description="The document's own text where Brubru holds it (the amendment .docx), otherwise a composition of the row's fields (committee, procedure, rapporteur, stage, PE reference).")
    body_html: Optional[str] = Field(None, description="HTML of the same body.")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first ingested this row (alias of last_updated for this union view).")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


@ep_documents_router.get(
    "",
    response_model=PaginatedResponse[EPDocumentItem],
    summary="Unified view of all EP committee output — work items + amendments + adopted texts",
    description="""**What it does**
Returns a unified, cross-committee view that merges two document streams into one envelope: (1) `committee_work` items (high-level work programme entries with stage + rapporteur) and (2) `amendment_documents` (PR=draft report, AM=amendments, RD=draft recommendation, AD=opinion, PA=draft opinion). Adopted plenary texts are NOT in this view: use `/texts-adopted` for those. Each row carries a `source` field telling you which stream it came from and a `document_type` normalised across both.

**When to use it**
When you want "everything that happened on file X across all stages" without making three separate queries. Useful for assembling a procedure timeline, building a committee activity dashboard, or answering "what is the LIBE committee working on this week?".

**Input**
- `committee` — 4-letter code (e.g. `LIBE`).
- `procedure_reference` — OEIL reference.
- `document_type` — normalised across the two streams. From amendment documents: `draft_report`, `amendments`, `draft_recommendation`, `opinion`, `draft_opinion`. From committee work items, whose stage doubles as their type: `in_committee`, `awaiting_vote`, `tabled`, `adopted`, `rejected`, `withdrawn`, `pending`, `completed`, `unknown`, `work_item`. Anything else is a 422 listing these: it used to be accepted and answered with the whole corpus.
- `q` — substring search across titles.
- `published_from`, `published_to` — date filter.
- `updated_from`, `updated_to` — incremental sync.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/ep-documents?committee=LIBE&document_type=draft_report
GET /api/v1/ep-documents?procedure_reference=2025/0419(COD)
```

**You get back**
A `PaginatedResponse[EPDocumentItem]` envelope. Each item carries `id`, `source` (which stream this row came from), `document_type`, `committee_code`, `procedure_reference`, `pe_reference`, `title` (the procedure's title where Brubru holds the procedure, else the title on the document's own cover, `Draft report on ...`; a short `draft_report (FEMM)` label only when neither exists), `rapporteur_name`, `document_date`, `document_url`, `total_amendments` (for amendment docs), `public_url`, and the 5 envelope-level datapoints.

**Data freshness**
Synced every 12 hours (02:00 / 14:00 UTC, warm tier) via the committee_work sync. Underlying tables (`committee_work_items`, `amendment_documents`, `texts_adopted`) are updated by separate syncs on hot/warm cadences.""",
)
async def list_ep_documents(
    request: Request,
    committee: Optional[str] = Query(None),
    procedure_reference: Optional[str] = Query(None),
    document_type: Optional[str] = Query(None, description="Normalised across both streams: draft_report | amendments | draft_recommendation | opinion | draft_opinion (amendment documents), or the committee-work stage (in_committee | awaiting_vote | tabled | adopted | rejected | withdrawn | pending | completed | unknown | work_item). An unserved value is a 422, not the whole corpus."),
    q: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[EPDocumentItem]:
    items: List[EPDocumentItem] = []

    # Normalised once, here: the branches below look their value up in different ways, so
    # a mixed-case value could pass validation and then match neither branch, which is a
    # 200 with an empty page -- the other half of the bug being fixed.
    document_type = document_type.lower() if document_type else None
    if document_type and document_type not in _servable_document_types():
        raise HTTPException(status_code=422, detail={
            "error": "unknown document_type",
            "reason_code": "unknown_document_type",
            "message": (
                f"'{document_type}' is not a document type this view serves. It used to be "
                "accepted and answered with the whole corpus, which is why per-type totals "
                "did not add up."
            ),
            "valid_values": list(_servable_document_types()),
        })

    # Branch 1: amendment_documents (PR=draft report, AM=amendments, RD=draft recommendation, AD=opinion, PA=draft opinion)
    AD_TYPE_MAP = {
        "PR": "draft_report",
        "AM": "amendments",
        "RD": "draft_recommendation",
        "AD": "opinion",
        "PA": "draft_opinion",
    }
    REVERSE_AD_MAP = {v: k for k, v in AD_TYPE_MAP.items()}
    aq = db.query(AmendmentDocument)
    if committee:
        aq = aq.filter(AmendmentDocument.committee_code == committee.upper())
    if procedure_reference:
        aq = aq.filter(AmendmentDocument.procedure_reference == procedure_reference)
    if document_type:
        if document_type in REVERSE_AD_MAP:
            aq = aq.filter(AmendmentDocument.document_type == REVERSE_AD_MAP[document_type])
        else:
            # This branch does not serve that type. Leaving the filter off entirely is how
            # `document_type=report` came back with all 1,356 amendment documents.
            aq = aq.filter(sa_false())
    if published_from:
        aq = aq.filter(AmendmentDocument.document_date >= published_from)
    if published_to:
        aq = aq.filter(AmendmentDocument.document_date <= datetime.combine(published_to, time.max))
    if updated_from:
        # scraped_at is when we last looked, not when it changed; see the note on
        # MEPAmendment above. Guarded by the trigger in migration 249.
        aq = aq.filter(AmendmentDocument.updated_at >= updated_from)
    if updated_to:
        aq = aq.filter(AmendmentDocument.updated_at <= updated_to)

    a_total = aq.count()
    # Take page*limit from EACH branch, not a fixed multiple of limit. The union is merged
    # and sorted in Python, so the slice at the end can only see what was fetched: with
    # `limit * 4` per branch the merged list held at most 8*limit rows, so page 9 onwards
    # came back EMPTY at every page size while `total` still advertised 1,931 and
    # `has_more` stayed true. Only 800 of the records were reachable. The same bug was
    # fixed in /council-documents on 27 Aug 2026; this endpoint never got the fix.
    depth = page * limit
    # The merge runs on (id, date) only, and only the page's rows are then read in full
    # (17 Oct 2026). Reading page*limit WHOLE rows, each with its amendment text (129 KB),
    # sent 35 GB from the database in four days; /council-documents read the same way and
    # took Supabase over its egress quota (fixed there on 15 Oct).
    a_keys = (aq.with_entities(AmendmentDocument.id, AmendmentDocument.document_date)
              .order_by(AmendmentDocument.document_date.desc().nullslast(), AmendmentDocument.id)
              .limit(depth).all())

    # Branch 2: committee_work items
    cq = db.query(CommitteeWorkItem)
    if committee:
        cq = cq.filter(CommitteeWorkItem.committee_code == committee.upper())
    if procedure_reference:
        cq = cq.filter(CommitteeWorkItem.procedure_ref == procedure_reference)
    if q:
        cq = cq.filter(CommitteeWorkItem.title.ilike(f"%{q}%"))
    if updated_from:
        cq = cq.filter(CommitteeWorkItem.last_updated >= updated_from)
    if updated_to:
        cq = cq.filter(CommitteeWorkItem.last_updated <= updated_to)
    if document_type:
        # This branch never applied the filter, so every document_type query returned all
        # 575 work items on top of whatever branch 1 matched: that is why the per-type
        # totals added up to 8,858 against a corpus of 1,931 (GovClipping, 24 Sep 2026).
        # The expression has to match what this branch EMITS as document_type below.
        cq = cq.filter(func.lower(_cw_document_type_sql()) == document_type)
    # The window applies to the date this branch serves as document_date. It was
    # missing, so every published_from/published_to call returned all 575 work items.
    if published_from:
        cq = cq.filter(CommitteeWorkItem.vote_date >= published_from)
    if published_to:
        cq = cq.filter(CommitteeWorkItem.vote_date <= datetime.combine(published_to, time.max))
    c_total = cq.count()
    # Ordered by last_updated, not vote_date: every committee_work row has a NULL
    # vote_date, so they all tie at the bottom of the merge key below and last_updated is
    # the only order that makes the page deterministic.
    c_keys = (cq.with_entities(CommitteeWorkItem.id, CommitteeWorkItem.vote_date)
              .order_by(CommitteeWorkItem.vote_date.desc().nullslast(), CommitteeWorkItem.id)
              .limit(depth).all())

    # Sort union by document_date desc and apply page slice.
    # `total` reflects the FULL DB count across both source tables (honest).
    # A TOTAL order: date descending, then id ascending. Sorting on the date alone left
    # thousands of rows tied (every committee-work row is undated) and each branch cut its
    # own tied rows differently from the merge, so a full walk repeated 2 ids and skipped
    # others in BOTH windows, which rules out a concurrent write. The branches above use
    # the same (date desc, id asc) order, so the merged slice and the branch cutoffs agree.
    # A work item sorts on its vote date even where the date it serves comes from OEIL. Both
    # columns are timestamps in the database (amendment_documents.document_date at midnight,
    # though the model says Date): the key is the date each item serves.
    keys = ([("a", str(i), d.date() if isinstance(d, datetime) else d) for i, d in a_keys]
            + [("c", str(i), v.date() if v else None) for i, v in c_keys])
    keys.sort(key=lambda k: k[1])
    keys.sort(key=lambda k: k[2] or date.min, reverse=True)
    window = keys[(page - 1) * limit: page * limit]
    a_ids = [i for kind, i, _ in window if kind == "a"]
    c_ids = [i for kind, i, _ in window if kind == "c"]
    a_rows = aq.filter(AmendmentDocument.id.in_(a_ids)).all() if a_ids else []
    c_rows = cq.filter(CommitteeWorkItem.id.in_(c_ids)).all() if c_ids else []

    lc_lookup = _build_lc_lookup(db, [r.procedure_reference for r in a_rows])
    for r in a_rows:
        fallback = f"{AD_TYPE_MAP.get(r.document_type, r.document_type or 'doc')} for {r.procedure_reference} ({r.committee_code})"
        items.append(EPDocumentItem(
            id=str(r.id),
            source="amendment_document",
            document_type=AD_TYPE_MAP.get(r.document_type, r.document_type or "unknown"),
            committee_code=r.committee_code,
            procedure_reference=r.procedure_reference,
            pe_reference=r.pe_reference,
            title=_enrich_doc_title(fallback, r.procedure_reference, lc_lookup, getattr(r, "text_body", None)),
            rapporteur_name=r.rapporteur_name,
            document_date=r.document_date,
            document_url=r.doceo_url,
            total_amendments=r.total_amendments,
            last_updated=r.scraped_at,
            public_url=r.doceo_url,
            body_txt=(r.text_body or _ep_doc_body(fallback, [
                ("Committee", r.committee_code), ("Procedure", r.procedure_reference),
                ("PE reference", r.pe_reference), ("Rapporteur", r.rapporteur_name),
                ("Date", r.document_date), ("Amendments", r.total_amendments)])[0]),
            body_html=(r.body_html or _ep_doc_body(fallback, [
                ("Committee", r.committee_code), ("Procedure", r.procedure_reference),
                ("PE reference", r.pe_reference), ("Rapporteur", r.rapporteur_name),
                ("Date", r.document_date), ("Amendments", r.total_amendments)])[1]),
            creation_date=r.scraped_at,
            updated_date=row_updated(r),
        ))

    # Victor's decision (2 Oct 2026), built 15 Oct: a work item with no committee vote is
    # dated by the procedure's committee referral, read from its OEIL key events; 574 of
    # 575 served document_date null. The merge above still orders on vote_date, so pages
    # keep their boundaries; only the served date changes.
    lc_work = _build_lc_lookup(db, [r.procedure_ref for r in c_rows])
    oeil_dates = _oeil_procedure_dates(db, [r.procedure_ref for r in c_rows if not r.vote_date
                                            and not _referral_date(lc_work.get(r.procedure_ref))])
    for r in c_rows:
        lc = lc_work.get(r.procedure_ref)
        items.append(EPDocumentItem(
            id=str(r.id),
            source="committee_work",
            document_type=(r.stage or r.status or "work_item") if isinstance(r.stage, str) else "work_item",
            committee_code=r.committee_code,
            procedure_reference=r.procedure_ref,
            title=(lc.title if lc and lc.title and (r.title or "").startswith("Procedure File:") else (r.title or "")),
            rapporteur_name=r.rapporteur_name or (getattr(lc, "rapporteur_name", None) if lc else None),
            document_date=(r.vote_date.date() if r.vote_date
                           else _referral_date(lc) or oeil_dates.get(r.procedure_ref)),
            document_url=r.ep_page_url or r.source_url or r.eurlex_url,
            last_updated=r.last_updated,
            public_url=r.ep_page_url or r.source_url or r.eurlex_url,
            body_txt=_ep_doc_body(r.title or "", [
                ("Committee", r.committee_code), ("Role", r.committee_role),
                ("Procedure", r.procedure_ref), ("Rapporteur", r.rapporteur_name),
                ("Stage", r.stage), ("Status", r.status_text or r.status),
                ("Description", r.full_description or r.description)])[0],
            body_html=_ep_doc_body(r.title or "", [
                ("Committee", r.committee_code), ("Role", r.committee_role),
                ("Procedure", r.procedure_ref), ("Rapporteur", r.rapporteur_name),
                ("Stage", r.stage), ("Status", r.status_text or r.status),
                ("Description", r.full_description or r.description)])[1],
            creation_date=row_created(r),
            updated_date=row_updated(r),
        ))

    total = a_total + c_total
    by_id = {it.id: it for it in items}
    page_data = [by_id[i] for _, i, _ in window if i in by_id]
    return build_envelope(
        page_data, total=total, page=page, limit=limit,
        published_from=published_from, published_to=published_to,
        updated_from=updated_from, updated_to=updated_to,
    )


# ============================================================================
# /press-releases — first-class wrapper over publications.category=press_release
# ============================================================================


class PressReleaseItem(BaseModel):
    id: str
    institution_slug: str
    source_slug: str
    title: str
    summary: Optional[str] = None
    url: str
    language: str = "en"
    published_date: Optional[datetime] = None
    policy_areas: list = Field(default_factory=list)
    tags: list = Field(default_factory=list)
    # Body fields populated from html_content (the source HTML stripped of
    # nav/footer/scripts during ingestion).
    has_body: bool = False
    body_html: Optional[str] = None
    body_txt: Optional[str] = None
    # Deprecated: always null since 16 Oct 2026 (it repeated body_txt or body_html).
    body: Optional[str] = None
    # The 5 mandatory Brubru v1 datapoints.
    public_url: Optional[str] = Field(None, description="Canonical citizen URL — alias of url (the press-release page on the institutional site).")
    document_date: Optional[date] = Field(None, description="Publication date of the press release (date-only view of published_date).")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first ingested this row.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


@press_releases_router.get(
    "",
    response_model=PaginatedResponse[PressReleaseItem],
    summary="EU institutional press releases (Commission, EP, Council, ECB, agencies)",
    description="""**What it does**
Returns press releases + news items from across the EU institutional ecosystem — Commission press corner + DG newsrooms, EP press service, Council, ECB, decentralised agencies. Each row carries the institution, the source feed slug, the title + summary, the publication URL, the policy-area tags, and (when ingested) the full body in both HTML and plain text.

**When to use it**
A first-class semantic alias over `/api/v1/publications?category=press_release`. Use this when you want the "what's the EU saying today" stream without thinking about the underlying publication taxonomy. Common pattern: poll `updated_from=<last_check>` every 6 hours to ingest deltas.

**Input**
- `institution_slug` — e.g. `european_commission`, `european_parliament`, `ecb`, `ema`.
- `q` — substring search on title + summary.
- `policy_area` — single policy area tag.
- `published_from`, `published_to` — date filter.
- `updated_from` — incremental sync: rows whose content changed at or after this time (their `updated_date`).
- `limit` (default 50, max 100), `page` (1-indexed).
- `body_threshold` — int, minimum body chars for `has_body=true` (defaults to module default).

**Try it**
```
GET /api/v1/press-releases?institution_slug=european_commission&limit=20
GET /api/v1/press-releases?q=AI%20Act&updated_from=2026-05-14T00:00:00
```

**You get back**
A `PaginatedResponse[PressReleaseItem]` envelope. Each item carries `institution_slug`, `source_slug`, `title`, `summary`, `url`, `language`, `published_date`, `policy_areas`, `tags`, `has_body`, `body_html`, `body_txt`, `body` (legacy alias), plus the 5 envelope-level datapoints (`public_url = url`).

**Data freshness**
Synced every 6 hours (00:00 / 06:00 / 12:00 / 18:00 UTC, hot tier) from 26+ institutional RSS feeds. Same backing data as `/api/v1/publications`; this endpoint is just a filtered view restricted to category ∈ {press_release, news, press}.""",
)
def list_press_releases(
    request: Request,
    institution_slug: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    policy_area: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[PressReleaseItem]:
    query = db.query(InstitutionalPublication).filter(
        or_(
            InstitutionalPublication.category == "press_release",
            InstitutionalPublication.category == "news",
            InstitutionalPublication.category == "press",
        )
    )
    if institution_slug:
        query = query.filter(InstitutionalPublication.institution_slug == institution_slug)
    if policy_area:
        query = query.filter(InstitutionalPublication.policy_areas.any(policy_area))
    if published_from:
        query = query.filter(InstitutionalPublication.published_date >= published_from)
    if published_to:
        query = query.filter(InstitutionalPublication.published_date <= datetime.combine(published_to, datetime.max.time()))
    if updated_from:
        query = query.filter(InstitutionalPublication.updated_at >= updated_from)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(
            InstitutionalPublication.title.ilike(like),
            InstitutionalPublication.summary.ilike(like),
        ))

    total = query.count()
    rows = (
        stable(query.order_by(InstitutionalPublication.published_date.desc().nullslast()))
        .offset((page - 1) * limit).limit(limit).all()
    )
    data = []
    for r in rows:
    # Which column holds this table's text is declared once in
    # core/body_sources.py; institutional_publications keeps HTML only, so
    # body_txt is derived from it rather than read from a column.
        _, _html_src = read_body("institutional_publications", r)
        body_html, body_text, has_body = body_from_html_or_text(_html_src, threshold=body_threshold)
        data.append(PressReleaseItem(
            id=str(r.id),
            institution_slug=r.institution_slug,
            source_slug=r.source_slug,
            title=r.title,
            summary=r.summary,
            url=r.url,
            language=r.language or "en",
            published_date=r.published_date,
            policy_areas=list(r.policy_areas or []),
            tags=list(r.tags or []),
            has_body=has_body,
            body_html=body_html,
            body_txt=body_text,
            body=deprecated_body(body_text, body_html),
            # 5 mandatory datapoints
            public_url=r.url,
            document_date=r.published_date.date() if hasattr(r.published_date, "date") and r.published_date else None,
            creation_date=r.created_at,
            updated_date=row_updated(r),
        ))
    return build_envelope(
        data, total=total, page=page, limit=limit,
        published_from=published_from, published_to=published_to,
        updated_from=updated_from,
    )


# ============================================================================
# /reports & /opinions — semantic aliases over the unified ep_documents view
# ============================================================================


@reports_router.get(
    "",
    response_model=PaginatedResponse[EPDocumentItem],
    summary="EP committee reports — draft reports + draft recommendations",
    description="""**What it does**
Returns EP committee reports — both `draft_report` (document type PR) and `draft_recommendation` (RD). These are the rapporteur's first written articulation of the EP's position on a legislative file, before amendments are tabled. Each row carries the procedure reference, the lead committee, the PE document reference, the rapporteur's name, the document date, and the doceo URL.

**When to use it**
Reports are the most quoted EP documents in advocacy work — they set the framing for the committee's negotiation. Use this endpoint to find "the latest report on the AI Act", "all draft reports by rapporteur X", or "all ENVI reports this year". The title is the procedure's title where Brubru holds the procedure, else the title on the report's own cover ("Draft report on ...").

**Input**
- `committee` — 4-letter committee code.
- `procedure_reference` — OEIL reference.
- `published_from`, `published_to` — date filter on `document_date`.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/reports?committee=ENVI&published_from=2026-01-01
GET /api/v1/reports?procedure_reference=2025/0419(COD)
```

**You get back**
A `PaginatedResponse[EPDocumentItem]` envelope, semantic-aliased subset of `/api/v1/ep-documents` filtered to `document_type ∈ {PR, RD}`. Each item carries `source="amendment_document"`, `document_type` (`draft_report` or `draft_recommendation`), `committee_code`, `procedure_reference`, `pe_reference`, enriched `title`, `rapporteur_name`, `document_date`, `document_url`, `total_amendments`, `last_updated`.

**Data freshness**
Synced every 12 hours (02:00 / 14:00 UTC, warm tier) via the committee_work + amendment_documents syncs from EP doceo.""",
)
async def list_reports(
    request: Request,
    committee: Optional[str] = Query(None),
    procedure_reference: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[EPDocumentItem]:
    aq = db.query(AmendmentDocument).filter(AmendmentDocument.document_type.in_(["PR", "RD"]))
    if committee:
        aq = aq.filter(AmendmentDocument.committee_code == committee.upper())
    if procedure_reference:
        aq = aq.filter(AmendmentDocument.procedure_reference == procedure_reference)
    if published_from:
        aq = aq.filter(AmendmentDocument.document_date >= published_from)
    if published_to:
        aq = aq.filter(AmendmentDocument.document_date <= datetime.combine(published_to, time.max))

    total = aq.count()
    rows = stable(aq.order_by(AmendmentDocument.document_date.desc().nullslast())).offset((page - 1) * limit).limit(limit).all()

    AD_TYPE_MAP = {"PR": "draft_report", "RD": "draft_recommendation"}
    lc_lookup = _build_lc_lookup(db, [r.procedure_reference for r in rows])
    data = []
    for r in rows:
        fallback = f"{AD_TYPE_MAP.get(r.document_type, 'report')} for {r.procedure_reference} ({r.committee_code})"
        data.append(EPDocumentItem(
            id=str(r.id),
            source="amendment_document",
            document_type=AD_TYPE_MAP.get(r.document_type, "report"),
            committee_code=r.committee_code,
            procedure_reference=r.procedure_reference,
            pe_reference=r.pe_reference,
            title=_enrich_doc_title(fallback, r.procedure_reference, lc_lookup, getattr(r, "text_body", None)),
            rapporteur_name=r.rapporteur_name,
            document_date=r.document_date,
            document_url=r.doceo_url,
            total_amendments=r.total_amendments,
            last_updated=r.scraped_at,
            public_url=r.doceo_url,
            body_txt=(getattr(r, "text_body", None) or _ep_doc_body(fallback, [
                ("Committee", r.committee_code), ("Procedure", r.procedure_reference),
                ("PE reference", r.pe_reference), ("Rapporteur", r.rapporteur_name),
                ("Date", r.document_date), ("Amendments", r.total_amendments)])[0]),
            body_html=(getattr(r, "body_html", None) or _ep_doc_body(fallback, [
                ("Committee", r.committee_code), ("Procedure", r.procedure_reference),
                ("PE reference", r.pe_reference), ("Rapporteur", r.rapporteur_name),
                ("Date", r.document_date), ("Amendments", r.total_amendments)])[1]),
            creation_date=r.scraped_at,
            updated_date=row_updated(r),
        ))
    return build_envelope(data, total=total, page=page, limit=limit,
                          published_from=published_from, published_to=published_to)


@opinions_router.get(
    "",
    response_model=PaginatedResponse[EPDocumentItem],
    summary="EP associated-committee opinions — what other committees say about a lead committee's file",
    description="""**What it does**
Returns EP committee opinions — both `opinion` (document type AD, the formal adopted opinion) and `draft_opinion` (PA, the rapporteur for opinion's first draft). An opinion is what an associated committee says to the lead committee on a legislative file: e.g. ITRE's opinion to ENVI on the CBAM file. They are non-binding but influence the lead committee's report.

**When to use it**
To find which side-committees are weighing in on a file (e.g. all opinions on the AI Act → CULT, IMCO, JURI, LIBE), to track a specific committee's opinion-rapporteur output, or to assemble a procedure's full inter-committee picture. The `procedure_reference` filter scopes to one file.

**Input**
- `committee` — 4-letter committee code (the OPINIONING committee, not the lead).
- `procedure_reference` — OEIL reference.
- `published_from`, `published_to` — date filter on `document_date`.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/opinions?procedure_reference=2024/0079(COD)
GET /api/v1/opinions?committee=ITRE&published_from=2026-01-01
```

**You get back**
A `PaginatedResponse[EPDocumentItem]` envelope, semantic-aliased subset of `/api/v1/ep-documents` filtered to `document_type ∈ {AD, PA}`. Same shape as `/api/v1/reports`.

**Data freshness**
Synced every 12 hours (02:00 / 14:00 UTC, warm tier) via the committee_work + amendment_documents syncs from EP doceo.""",
)
async def list_opinions(
    request: Request,
    committee: Optional[str] = Query(None),
    procedure_reference: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[EPDocumentItem]:
    aq = db.query(AmendmentDocument).filter(AmendmentDocument.document_type.in_(["AD", "PA"]))
    if committee:
        aq = aq.filter(AmendmentDocument.committee_code == committee.upper())
    if procedure_reference:
        aq = aq.filter(AmendmentDocument.procedure_reference == procedure_reference)
    if published_from:
        aq = aq.filter(AmendmentDocument.document_date >= published_from)
    if published_to:
        aq = aq.filter(AmendmentDocument.document_date <= datetime.combine(published_to, time.max))

    total = aq.count()
    rows = stable(aq.order_by(AmendmentDocument.document_date.desc().nullslast())).offset((page - 1) * limit).limit(limit).all()

    AD_TYPE_MAP = {"AD": "opinion", "PA": "draft_opinion"}
    lc_lookup = _build_lc_lookup(db, [r.procedure_reference for r in rows])
    data = []
    for r in rows:
        fallback = f"{AD_TYPE_MAP.get(r.document_type, 'opinion')} for {r.procedure_reference} ({r.committee_code})"
        title = _enrich_doc_title(fallback, r.procedure_reference, lc_lookup, getattr(r, "text_body", None))
        # Compose body from the structured row. The full PDF body lives on
        # the amendment_documents/{id} detail surface — partners hitting
        # /opinions get the metadata view with a readable summary.
        body_lines = [title]
        if r.committee_code:
            body_lines.append(f"Committee: {r.committee_code}")
        if r.rapporteur_name:
            body_lines.append(f"Rapporteur: {r.rapporteur_name}")
        if r.procedure_reference:
            body_lines.append(f"Procedure: {r.procedure_reference}")
        if r.pe_reference:
            body_lines.append(f"PE reference: {r.pe_reference}")
        if r.document_date:
            body_lines.append(f"Document date: {r.document_date}")
        if r.total_amendments is not None:
            body_lines.append(f"Total amendments: {r.total_amendments}")
        if r.doceo_url:
            body_lines.append(f"Source: {r.doceo_url}")
        body_txt = "\n".join(body_lines)
        body_html = (
            "<article><h2>" + title + "</h2>"
            + "".join(f"<p><strong>{k}:</strong> {v}</p>" for line in body_lines[1:]
                      for k, v in [line.split(": ", 1)] if ": " in line)
            + "</article>"
        )
        data.append(EPDocumentItem(
            id=str(r.id),
            source="amendment_document",
            document_type=AD_TYPE_MAP.get(r.document_type, "opinion"),
            committee_code=r.committee_code,
            procedure_reference=r.procedure_reference,
            pe_reference=r.pe_reference,
            title=title,
            rapporteur_name=r.rapporteur_name,
            document_date=r.document_date,
            document_url=r.doceo_url,
            total_amendments=r.total_amendments,
            last_updated=r.scraped_at,
            # 5 mandatory datapoints
            public_url=r.doceo_url,
            body_txt=body_txt,
            body_html=body_html,
            creation_date=r.scraped_at,
            updated_date=row_updated(r),
        ))
    return build_envelope(data, total=total, page=page, limit=limit,
                          published_from=published_from, published_to=published_to)
