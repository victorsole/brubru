"""
/api/v1/webstreams — EP webstreams (multimedia.europarl.europa.eu).

Exposes every committee meeting webstream URL discovered by the
sync_committee_transcripts.py scraper. Each row carries:
- multimedia_url: the multimedia.europarl.europa.eu landing page
- video_url: direct stream URL when extracted
- meeting_date + committee_code
- the transcript where one exists (none since June 2026: Parliament's video service
  does not allow its recordings to be downloaded), and otherwise the reason in words
  and the sitting's agenda

Partners can use this to build per-committee streaming dashboards.
"""

from core.identifiers import PkUuid
import logging
import re
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from api.v1._date_bounds import UpperBoundDatetime
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from core.database import get_db
from models.committee_meeting_transcript import CommitteeMeetingTranscript, TranscriptStatusEnum
from models.legislative_train import LegislativeCarriage
from models.user import User

from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope
from api.v1._pagination import stable
from ._row_dates import row_created, row_updated

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webstreams", tags=["v1-webstreams"])


class WebstreamItem(BaseModel):
    id: str
    committee_code: str
    title: str
    meeting_date: Optional[datetime] = None
    multimedia_url: Optional[str] = None
    video_url: Optional[str] = None
    event_id: Optional[str] = None
    language: Optional[str] = None
    duration_seconds: Optional[int] = None
    speaker_count: Optional[int] = None
    word_count: Optional[int] = None
    status: Optional[str] = None  # PENDING | DOWNLOADING | TRANSCRIBING | PROCESSING | COMPLETED | FAILED
    related_procedure_refs: list = Field(default_factory=list)
    transcript_available: bool = Field(
        False, description="True when the item's body carries the meeting's transcript.")
    transcript_note: Optional[str] = Field(
        None, description="Why there is no transcript, in words (not held yet; recording not downloadable; not transcribed). Null when there is one.")
    agenda_items: list = Field(
        default_factory=list,
        description="The agenda of the sitting this webstream shows, from Parliament's eMeeting: number, title, procedure_refs. Empty when Brubru could not tie one sitting to it.")
    transcribed_at: Optional[datetime] = None
    last_updated: Optional[datetime] = None
    # 5 mandatory Brubru v1 datapoints.
    public_url: Optional[str] = Field(
        None,
        description="Citizen URL — the multimedia.europarl.europa.eu page for the meeting (alias of multimedia_url).",
    )
    body_txt: Optional[str] = Field(
        None,
        description="The meeting's transcript where there is one. Otherwise: title, committee, meeting date, status, why there is no transcript, and the sitting's agenda.",
    )
    body_html: Optional[str] = Field(
        None,
        description="HTML composition of the same fields.",
    )
    document_date: Optional[date] = Field(
        None,
        description="Meeting date (date-only view of meeting_date).",
    )
    creation_date: Optional[datetime] = Field(
        None,
        description="When Brubru last refreshed this row (alias of last_updated).",
    )
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")
    meeting_start_date: Optional[datetime] = Field(
        None,
        description="Canonical meeting-start timestamp (alias of meeting_date) — the v1 contract uses this name for meeting-bearing endpoints.",
    )


def _row_to_item(r: CommitteeMeetingTranscript, today: Optional[date] = None) -> WebstreamItem:
    import html as _html
    from services.committee_meeting_agenda import transcript_note
    has_transcript = bool((r.transcript_text or "").strip())
    meeting_day = r.meeting_date.date() if hasattr(r.meeting_date, "date") and r.meeting_date else None
    note = transcript_note(has_transcript, getattr(r, "institution", None), meeting_day,
                           today or datetime.utcnow().date())
    agenda = [a for a in (getattr(r, "agenda_items", None) or []) if isinstance(a, dict) and (a.get("title") or "").strip()]
    title = r.title or f"{r.committee_code or 'Committee'} meeting"
    lines = [title]
    parts_html = [f"<h2>{_html.escape(title)}</h2>"]
    for k, v in [
        ("Committee", r.committee_code),
        ("Meeting date", r.meeting_date),
        ("Duration", f"{r.duration_seconds // 60} min" if r.duration_seconds else None),
        ("Speakers", r.speaker_count),
        ("Words", r.word_count),
        # The enum's value, not its repr: bodies read "Status: TranscriptStatusEnum.PENDING".
        ("Status", getattr(r.status, "value", r.status)),
        ("Language", r.language),
        ("Procedures", ", ".join(r.related_procedure_refs) if r.related_procedure_refs else None),
        ("Event id", r.event_id),
    ]:
        if v is None or v == "":
            continue
        lines.append(f"{k}: {v}")
        parts_html.append(f"<p><strong>{_html.escape(k)}:</strong> {_html.escape(str(v))}</p>")
    # The transcript IS the body of a meeting. 208 stored transcripts were never served:
    # every body was the metadata above alone (7 Oct 2026).
    # A meeting with no transcript says so, and why: until 11 Nov 2026 it read
    # "Status: PENDING" for ever, as if a transcript were on its way.
    if note:
        lines.append(note)
        parts_html.append(f"<p>{_html.escape(note)}</p>")
    if agenda:
        lines += ["", "Agenda of this sitting:"]
        parts_html.append("<h3>Agenda of this sitting</h3><ol>")
        for a in agenda:
            refs = ", ".join(x for x in (a.get("procedure_refs") or []) if x)
            entry = a["title"].strip() + (f" ({refs})" if refs else "")
            number = a.get("number")
            lines.append(f"{number}. {entry}" if number is not None else f"- {entry}")
            parts_html.append(f"<li>{_html.escape(entry)}</li>")
        parts_html.append("</ol>")
    transcript = (r.transcript_text or "").strip()
    if transcript:
        lines += ["", "Transcript:", transcript]
        parts_html.append("<h3>Transcript</h3>" + "".join(
            f"<p>{_html.escape(p.strip())}</p>" for p in transcript.split("\n") if p.strip()))
    return WebstreamItem(
        id=str(r.id),
        committee_code=r.committee_code,
        title=r.title or "",
        meeting_date=r.meeting_date,
        multimedia_url=r.multimedia_url,
        video_url=r.video_url,
        event_id=r.event_id,
        language=r.language,
        duration_seconds=r.duration_seconds,
        speaker_count=r.speaker_count,
        word_count=r.word_count,
        status=r.status,
        related_procedure_refs=list(r.related_procedure_refs or []),
        transcript_available=has_transcript,
        transcript_note=note,
        agenda_items=[{"number": a.get("number"), "title": a["title"].strip(),
                       "procedure_refs": list(a.get("procedure_refs") or [])} for a in agenda],
        transcribed_at=r.transcribed_at,
        last_updated=r.last_updated,
        # 5 mandatory datapoints
        public_url=r.multimedia_url,
        body_txt="\n".join(lines),
        body_html="<article>" + "".join(parts_html) + "</article>",
        document_date=r.meeting_date.date() if hasattr(r.meeting_date, "date") and r.meeting_date else None,
        creation_date=row_created(r),
        updated_date=row_updated(r),
        meeting_start_date=r.meeting_date,
    )


_PROCEDURE_RE = re.compile(r"^\d{4}/\d{4}[A-Z]?\([A-Z]{3}\)$")


@router.get(
    "",
    response_model=PaginatedResponse[WebstreamItem],
    summary="EP committee webstreams — meeting URLs + transcripts (multimedia.europarl.europa.eu)",
    description="""**What it does**
Every EP committee meeting webstream URL discovered by Brubru's daily scrape of `multimedia.europarl.europa.eu/en/webstreaming`. Each row carries the multimedia landing-page URL (`public_url`), the direct video URL when extracted, the meeting date, the committee code (LIBE, ENVI, ECON, …), and — when Whisper has run — the transcript metadata (duration, speaker count, word count).

**When to use it**
- Build per-committee streaming dashboards.
- Track which committee meetings already have a Brubru transcript.
- Filter to meetings linked to a specific OEIL procedure file.
- Drive incremental sync with `updated_from`.

**Input**
- `committee` — EP committee code (LIBE, ENVI, ECON, IMCO, …).
- `status` — `PENDING | DOWNLOADING | TRANSCRIBING | PROCESSING | COMPLETED | FAILED` (transcription status, not the meeting itself).
- `has_transcript` — true to filter to rows with a transcript already extracted.
- `procedure_ref` — OEIL reference (e.g. `2024/0123(COD)`) to filter to meetings discussing that file.
- `q` — substring on title.
- `published_from` / `published_to` — meeting-date range.
- `updated_from` / `updated_to` — incremental sync.
- `limit` (1–100, default 50), `page` (default 1).

**Try it**
```
GET /api/v1/webstreams?committee=LIBE&has_transcript=true
GET /api/v1/webstreams?procedure_ref=2024%2F0123(COD)
GET /api/v1/webstreams?updated_from=2026-05-01
```

**You get back**
Paginated `WebstreamItem` envelope. `public_url` is the meeting's `multimedia.europarl.europa.eu` landing page (real, specific). `meeting_start_date` carries the meeting timestamp. All 5 mandatory v1 datapoints present per row.

**Data freshness**
Synced every 12 hours (02:00 / 14:00 UTC) from EP committee + plenary webstreams (europarl.europa.eu/committees/.../webstreaming). No committee meeting has been transcribed since June 2026: the European Parliament's video service does not allow its recordings to be downloaded. `transcript_available` says whether an item has a transcript and `transcript_note` says why not; the sitting's agenda is in `agenda_items` and in the body where Brubru holds it.
""",
)
async def list_webstreams(
    request: Request,
    committee: Optional[str] = Query(None, description="EP committee code (LIBE, ENVI, ECON, ...)"),
    status: Optional[str] = Query(None, description="PENDING | DOWNLOADING | TRANSCRIBING | PROCESSING | COMPLETED | FAILED"),
    has_transcript: Optional[bool] = Query(None, description="If true, only rows with transcript_text"),
    procedure_ref: Optional[str] = Query(None, description="Filter to streams linked to a procedure"),
    q: Optional[str] = Query(None, description="Substring on title"),
    published_from: Optional[date] = Query(None, description="meeting_date >= value"),
    published_to: Optional[date] = Query(None),
    published_end: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    updated_end: Optional[UpperBoundDatetime] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[WebstreamItem]:
    if published_end and published_to and published_end != published_to:
        raise HTTPException(status_code=422, detail={
            "error": f"Conflicting upper-bound parameters: published_to={published_to} and published_end={published_end}.",
            "reason_code": "conflicting_params",
        })
    if published_end and not published_to:
        published_to = published_end
    if updated_end and updated_to and updated_end != updated_to:
        raise HTTPException(status_code=422, detail={
            "error": f"Conflicting upper-bound parameters: updated_to={updated_to} and updated_end={updated_end}.",
            "reason_code": "conflicting_params",
        })
    if updated_end and not updated_to:
        updated_to = updated_end

    # A value outside the enum reached PostgreSQL and answered 500, and the documentation listed one.
    if status and status.strip().upper() not in TranscriptStatusEnum.__members__:
        raise HTTPException(status_code=400, detail=f"status must be one of {sorted(TranscriptStatusEnum.__members__)}")

    query = db.query(CommitteeMeetingTranscript)
    filters = []
    if committee:
        filters.append(CommitteeMeetingTranscript.committee_code == committee.upper())
    if status:
        filters.append(CommitteeMeetingTranscript.status == status.strip().upper())
    if has_transcript is True:
        filters.append(CommitteeMeetingTranscript.transcript_text.isnot(None))
    elif has_transcript is False:
        filters.append(CommitteeMeetingTranscript.transcript_text.is_(None))
    if procedure_ref:
        filters.append(CommitteeMeetingTranscript.related_procedure_refs.any(procedure_ref))
    if published_from:
        filters.append(CommitteeMeetingTranscript.meeting_date >= published_from)
    if published_to:
        filters.append(CommitteeMeetingTranscript.meeting_date <= datetime.combine(published_to, datetime.max.time()))
    if updated_from:
        filters.append(CommitteeMeetingTranscript.last_updated >= updated_from)
    if updated_to:
        filters.append(CommitteeMeetingTranscript.last_updated <= updated_to)
    if q:
        filters.append(CommitteeMeetingTranscript.title.ilike(f"%{q}%"))
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    if updated_from or updated_to:
        order_col = CommitteeMeetingTranscript.last_updated.desc().nullslast()
    else:
        order_col = CommitteeMeetingTranscript.meeting_date.desc().nullslast()
    rows = stable(query.order_by(order_col)).offset((page - 1) * limit).limit(limit).all()

    return build_envelope(
        [_row_to_item(r) for r in rows],
        total=total, page=page, limit=limit,
        published_from=published_from, published_to=published_to,
        updated_from=updated_from, updated_to=updated_to,
    )


@router.get(
    "/{stream_id}",
    response_model=WebstreamItem,
    summary="Look up one EP committee webstream by its internal id — metadata + transcript status",
    description="""**What it does**
Returns full metadata for one committee-meeting webstream, including the multimedia landing page (`public_url`), direct video URL, meeting date, transcript status, and (when COMPLETED) duration / speaker / word counts.

**When to use it**
After locating a webstream via the list endpoint, use this for the full record — particularly to check transcript status before requesting transcription, or to deep-link into a specific committee meeting in an analysis.

**Input**
- `stream_id` (path) — `committee_meeting_transcripts.id` (UUID).

**Try it**
```
GET /api/v1/webstreams/{stream_id}
```

**You get back**
A `WebstreamItem` with all 5 mandatory v1 datapoints. Follow `public_url` to view/replay the meeting on multimedia.europarl.europa.eu.

**Data freshness**
Synced every 12 hours (02:00 / 14:00 UTC) from EP committee + plenary webstreams (europarl.europa.eu/committees/.../webstreaming). No committee meeting has been transcribed since June 2026: the European Parliament's video service does not allow its recordings to be downloaded. `transcript_available` says whether an item has a transcript and `transcript_note` says why not; the sitting's agenda is in `agenda_items` and in the body where Brubru holds it.
""",
)
async def get_webstream_detail(
    stream_id: PkUuid,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> WebstreamItem:
    r = db.query(CommitteeMeetingTranscript).filter(CommitteeMeetingTranscript.id == stream_id).first()
    if not r:
        raise HTTPException(status_code=404, detail={
            "error": f"Webstream id={stream_id} not found",
            "reason_code": "not_found",
            "resource": "webstream",
            "id": stream_id,
        })
    return _row_to_item(r)


@router.get(
    "/by-procedure/{procedure_ref:path}/transcript",
    response_model=PaginatedResponse[WebstreamItem],
    summary="Webstreams linked to a specific legislative procedure — every committee debate end-to-end",
    description="""**What it does**
Returns every committee-meeting webstream whose `related_procedure_refs` array contains the given procedure reference (OEIL identifier). Useful for tracking every committee debate of a specific legislative file end-to-end.

**When to use it**
To assemble a "complete debate timeline" for an advocacy brief on a specific file — pull every meeting where the file appeared, sorted by date, with deep-links to the multimedia replays. Combine with `/api/v1/amendments?procedure_reference=X` for the amendments tabled at each meeting.

**Input**
- `procedure_ref` (path) — procedure reference, e.g. `2024/0123(COD)`. URL-encode the slash as `%2F` or use the `:path` matcher which accepts it verbatim.
- `limit` (1–100, default 50), `page` (default 1).

**Try it**
```
GET /api/v1/webstreams/by-procedure/2024%2F0123(COD)/transcript
```

**You get back**
Paginated `WebstreamItem` envelope ordered by meeting_date desc. Each row's `public_url` resolves to the specific multimedia.europarl.europa.eu meeting page. All 5 mandatory v1 datapoints present per row.

**Data freshness**
Synced every 12 hours (02:00 / 14:00 UTC) from EP committee + plenary webstreams (europarl.europa.eu/committees/.../webstreaming). No committee meeting has been transcribed since June 2026: the European Parliament's video service does not allow its recordings to be downloaded. `transcript_available` says whether an item has a transcript and `transcript_note` says why not; the sitting's agenda is in `agenda_items` and in the body where Brubru holds it.
""",
)
async def get_webstreams_for_procedure(
    procedure_ref: str,
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[WebstreamItem]:
    if not _PROCEDURE_RE.match(procedure_ref):
        raise HTTPException(status_code=422, detail={
            "error": "procedure_ref must look like 2024/0123(COD)", "reason_code": "invalid_query",
            "field": "procedure_ref"})
    query = db.query(CommitteeMeetingTranscript).filter(
        CommitteeMeetingTranscript.related_procedure_refs.any(procedure_ref)
    )
    total = query.count()
    if not total and not db.query(LegislativeCarriage.id).filter(
            LegislativeCarriage.oeil_procedure_ref == procedure_ref).first():
        raise HTTPException(status_code=404, detail={
            "error": f"Procedure {procedure_ref} not found", "reason_code": "not_found",
            "resource": "procedure", "id": procedure_ref})
    rows = stable(query.order_by(CommitteeMeetingTranscript.meeting_date.desc())).offset((page - 1) * limit).limit(limit).all()
    return build_envelope([_row_to_item(r) for r in rows], total=total, page=page, limit=limit)
