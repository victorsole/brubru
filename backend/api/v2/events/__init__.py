"""
/api/v2/events — every EU body's events in one folder.

A cross-body AGGREGATOR (it ingests nothing): a query-time UNION of the two event
stores Brubru already keeps fresh —
  - economy_items (event, eic_event)    : agencies, JUs, ECB, EUIPO, Cedefop, ...
  - eu_calendar_events                 : Commission / Parliament / Council / ... institutional calendar
deduplicated by URL (the calendar copy wins, it is richer), mapped onto one event
envelope with the 5 mandatory datapoints.

"On demand" = the caller picks the scope: a list of bodies, a proprietary policy
`family` (e.g. defence-security-borders), or everything. No new table, no new cron;
freshness comes from each body's existing sync. Scope: read:economy.
"""
from __future__ import annotations

from core.identifiers import PK_MAX, is_uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.database import get_db
from models.user import User
from api.v1._deps import api_user_with_rate_limit
from api.v1._envelope import PaginatedResponse, build_envelope
from services.economy.body_families import (
    FAMILIES, bodies_for_family, unknown_families, families_for_body, family_label,
    BODY_TO_CAL_INSTITUTION, CAL_INSTITUTION_TO_BODY, CALENDAR_ONLY_BODY_NAMES, body_codes,
)
from api.v1._row_dates import row_updated
from api.v1._change_window import validate_window
from api.v1._date_bounds import UpperBoundDatetime
from api.v2._removed_column import (INCLUDE_REMOVED_DOC, RemovalMarks, changed_within, live_where,
                                    removal_cols)
from api.v1._search import in_title, like_all_words
from api.v1._body import plain_summary, body_from_html_or_text, compose_html_from_sections

router = APIRouter(prefix="/events", tags=["v2-events"])

_SOURCES = {"economy", "calendar", "all"}
_WHENS = {"upcoming", "past", "all"}
# `soonest` is an alias for `oldest`. With when=upcoming a caller almost always
# wants the NEAREST event first, and `recent` (date DESCENDING, correct for news)
# puts the most DISTANT event first: measured 8 September 2026, when=upcoming with
# order=recent returned 2036-09-01, 2032-09-01, 2031-09-01, while order=oldest
# returned three events dated that same day. Nothing was broken; the parameter name
# inverted what a caller expects. The alias makes the obvious word work.
_ORDERS = {"recent", "oldest", "title", "soonest"}
_ORDER_ALIASES = {"soonest": "oldest"}


# --------------------------------------------------------------------------- #
# Models                                                                       #
# --------------------------------------------------------------------------- #
class EventItem(RemovalMarks):
    id: str = Field(..., description="Stable aggregator id (use on the detail endpoint). Prefixed by source: 'e<n>' economy, 'c<uuid>' calendar.")
    body_code: str = Field(..., description="Canonical body code the event belongs to.")
    body_name: Optional[str] = Field(None, description="Human-readable body name.")
    families: List[str] = Field(default_factory=list, description="Brubru policy families this body belongs to.")
    source: str = Field(..., description="Which store the event came from: economy | calendar.")
    title: str
    summary: Optional[str] = None
    event_type: Optional[str] = Field(None, description="Event kind where known (calendar events).")
    venue: Optional[str] = Field(None, description="Venue / location where known.")
    public_url: Optional[str] = Field(None, description="URL of the event on the source website; an event with none stored gets its institution's calendar page. Never null.")
    body_txt: Optional[str] = Field(None, description="Plain-text body: the stored text, or composed from the event's own fields. Never null.")
    body_html: Optional[str] = Field(None, description="HTML body: the stored text, or composed from the event's own fields. Never null.")
    document_date: Optional[datetime] = Field(None, description="The event's own date (start datetime).")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first ingested the event.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


class EventBody(BaseModel):
    code: str
    name: Optional[str] = None
    families: List[str] = Field(default_factory=list)
    event_count: int = 0


class EventFamily(BaseModel):
    slug: str
    label: str
    bodies: List[str]
    event_count: int = 0


# --------------------------------------------------------------------------- #
# Body-name lookup (economy_bodies + calendar-only friendly names)             #
# --------------------------------------------------------------------------- #
def _body_names(db: Session) -> dict:
    names = dict(CALENDAR_ONLY_BODY_NAMES)
    for r in db.execute(text("SELECT code, name FROM economy_bodies")).fetchall():
        names.setdefault(r.code, r.name)
    return names


# 48 calendar events (manual entries, some plenary and committee rows) store no URL.
# Each falls back to its institution's own calendar page, every one opened in a real
# browser on 5 Oct 2026 and titled as named (Consilium answers curl with 403).
_CAL_FALLBACK_URL = {
    "EP_PLENARY": "https://www.europarl.europa.eu/plenary/en/agendas.html",
    "EP": "https://www.europarl.europa.eu/committees/en/meetings",
    "COUNCIL": "https://www.consilium.europa.eu/en/meetings/calendar/",
    "EUROPEAN_COUNCIL": "https://www.consilium.europa.eu/en/european-council/",
}
_CAL_DEFAULT_URL = "https://commission.europa.eu/events_en"


def _cal_url(r) -> str:
    if r.source_url or r.agenda_url:
        return r.source_url or r.agenda_url
    if r.institution == "EP" and r.event_type == "plenary_session":
        return _CAL_FALLBACK_URL["EP_PLENARY"]
    return _CAL_FALLBACK_URL.get(r.institution, _CAL_DEFAULT_URL)


def _cal_dt(start_date, start_time) -> Optional[datetime]:
    if start_date is None:
        return None
    t = start_time or time(0, 0)
    return datetime.combine(start_date, t, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# Core fetch: union both stores into a list of unified dicts                   #
# --------------------------------------------------------------------------- #
def _resolve_scope(bodies: Optional[str], family: Optional[str]):
    """Return the canonical body-code set to scope to, or None for 'all bodies'."""
    codes: set[str] = set()
    if family:
        for slug in [s.strip() for s in family.split(",") if s.strip()]:
            codes |= bodies_for_family(slug)
    if bodies:
        codes |= body_codes(bodies)
    return codes or None


def _fetch(db, *, codes, since, until, when, q, sources, with_body=False, include_removed=False):
    now = datetime.now(timezone.utc)
    today = now.date()
    out = []

    if "economy" in sources:
        where = ["item_type IN ('event', 'eic_event')"] + live_where(db, include_removed=include_removed)
        params = {}
        if codes is not None:
            where.append("body_code = ANY(:codes)")
            params["codes"] = list(codes)
        if since:
            where.append("document_date >= :since"); params["since"] = since
        if until:
            where.append("document_date < CAST(:until AS date) + 1"); params["until"] = until
        if when == "upcoming":
            where.append("document_date >= :now"); params["now"] = now
        elif when == "past":
            where.append("document_date < :now"); params["now"] = now
        if q:
            where.append("search_vector @@ plainto_tsquery('english', :q)"); params["q"] = q
        cols = "id, body_code, title, summary, public_url, document_date, creation_date, updated_at" + (
            ", body_txt, body_html" if with_body else "") + removal_cols(db)
        rows = db.execute(text(
            f"SELECT {cols} FROM economy_items WHERE {' AND '.join(where)}"), params).fetchall()
        for r in rows:
            out.append({
                "id": f"e{r.id}", "body_code": r.body_code, "source": "economy",
                "title": r.title, "summary": r.summary, "event_type": None, "venue": None,
                "public_url": r.public_url, "document_date": r.document_date,
                "creation_date": r.creation_date, "updated_at": r.updated_at,
                "body_txt": getattr(r, "body_txt", None), "body_html": getattr(r, "body_html", None),
                "removed_at": getattr(r, "removed_at", None),
                "superseded_by": f"e{r.superseded_by}" if getattr(r, "superseded_by", None) else None,
            })

    if "calendar" in sources:
        # A cancelled event is kept for the audit trail, never served (25 Sep 2026).
        # The app's calendar routes already filtered it; this feed did not, and it
        # carries no status field, so a cancelled row read as a live meeting: two
        # College meetings in the weeks of 2 Nov and 7 Dec 2026.
        where = ["status::text <> 'cancelled'"]
        params = {}
        if codes is not None:
            insts = [BODY_TO_CAL_INSTITUTION[c] for c in codes if c in BODY_TO_CAL_INSTITUTION]
            if not insts:
                insts = ["__none__"]
            where.append("institution::text = ANY(:insts)"); params["insts"] = insts
        if since:
            where.append("start_date >= :since"); params["since"] = since
        if until:
            where.append("start_date <= :until"); params["until"] = until
        if when == "upcoming":
            where.append("start_date >= :today"); params["today"] = today
        elif when == "past":
            where.append("start_date < :today"); params["today"] = today
        if q:
            where.append(like_all_words(q, ["title", "description"], params, "cq"))
        rows = db.execute(text(
            "SELECT id, institution::text AS institution, title, description, source_url, agenda_url, "
            "start_date, start_time, first_seen, last_updated, event_type::text AS event_type, venue "
            f"FROM eu_calendar_events WHERE {' AND '.join(where)}"), params).fetchall()
        for r in rows:
            body = CAL_INSTITUTION_TO_BODY.get(r.institution, (r.institution or "").lower())
            out.append({
                "id": f"c{r.id}", "body_code": body, "source": "calendar",
                "title": r.title, "summary": r.description, "event_type": r.event_type, "venue": r.venue,
                "public_url": _cal_url(r), "document_date": _cal_dt(r.start_date, r.start_time),
                "creation_date": r.first_seen, "last_updated": r.last_updated,
                "body_txt": (r.description if with_body else None), "body_html": None,
            })

    # Dedup carefully. The calendar's source_url is frequently a shared LISTING page
    # (e.g. 210 EP committee events point at one committees URL), so URL is NOT a
    # calendar event identity. Economy URLs, by contrast, are unique per event.
    # So: keep all calendar events; dedup economy internally by URL; and drop an
    # economy event only when its URL matches a UNIQUE calendar URL (a real
    # per-event page = the same event in both stores, calendar wins).
    from collections import Counter
    cal = [it for it in out if it["source"] == "calendar"]
    econ = [it for it in out if it["source"] == "economy"]
    cal_counts = Counter((it["public_url"] or "").rstrip("/").lower() for it in cal if it["public_url"])
    cal_unique = {u for u, n in cal_counts.items() if n == 1}
    deduped = list(cal)
    seen_econ: set = set()
    for it in econ:
        if it.get("removed_at") or it.get("superseded_by"):
            # asked for by name: it is there to be dropped or swapped, so it neither hides a live
            # copy at the same URL nor is hidden by one
            deduped.append(it)
            continue
        u = (it["public_url"] or "").rstrip("/").lower()
        if u and u in cal_unique:
            continue  # same event already present from the calendar
        if u and u in seen_econ:
            continue  # exact economy-internal duplicate
        if u:
            seen_econ.add(u)
        deduped.append(it)
    return deduped


def _load_economy_bodies(db, window):
    """Economy event bodies total ~30 MB, so they are read for the served page only."""
    ids = [int(it["id"][1:]) for it in window if it["source"] == "economy"]
    if not ids:
        return
    rows = {r.id: r for r in db.execute(text(
        "SELECT id, body_txt, body_html FROM economy_items WHERE id = ANY(:ids)"), {"ids": ids})}
    for it in window:
        r = rows.get(int(it["id"][1:])) if it["source"] == "economy" else None
        if r:
            it["body_txt"], it["body_html"] = r.body_txt, r.body_html


def _sort_key(order):
    far_past = datetime(1, 1, 1, tzinfo=timezone.utc)
    far_future = datetime(9999, 1, 1, tzinfo=timezone.utc)
    if order == "title":
        return (lambda it: (it["title"] or "").lower()), False
    if order == "oldest":
        return (lambda it: it["document_date"] or far_future), False
    return (lambda it: it["document_date"] or far_past), True  # recent


def _event_body(it, body_name):
    """(body_txt, body_html), never null (Victor's rule, 5 Oct 2026).

    The stored text wins. An event with none (3,622 calendar rows hold no description,
    185 economy events no body) is composed from the record's own fields, so nothing
    is invented: title, summary, date, venue, organiser, type and the source page.
    """
    html, txt, _ = body_from_html_or_text(it.get("body_html") or it.get("body_txt"))
    if txt and len(txt) > len(it["title"] or "") + 20:
        return txt, html
    d = it.get("document_date")
    html, txt, _ = compose_html_from_sections([
        ("Event", it["title"]),
        ("Summary", it.get("summary")),
        ("Date", d.strftime("%d %B %Y") if d else None),
        ("Venue", it.get("venue")),
        ("Organised by", body_name),
        ("Type", (it.get("event_type") or "").replace("_", " ") or None),
        ("Source", it.get("public_url")),
    ])
    return txt, html


def _to_item(it, names, *, with_body):
    body_txt, body_html = _event_body(it, names.get(it["body_code"])) if with_body else (None, None)
    return EventItem(
        id=it["id"], body_code=it["body_code"], body_name=names.get(it["body_code"]),
        families=families_for_body(it["body_code"]), source=it["source"],
        title=it["title"], summary=plain_summary(it["summary"]), event_type=it["event_type"], venue=it["venue"],
        public_url=it["public_url"], document_date=it["document_date"], creation_date=it["creation_date"],
        updated_date=row_updated(it),
        body_txt=body_txt, body_html=body_html,
        removed_date=it.get("removed_at"), superseded_by=it.get("superseded_by"),
    )


# --------------------------------------------------------------------------- #
# Endpoints                                                                    #
# --------------------------------------------------------------------------- #
class EventsDirectory(BaseModel):
    total_events: int
    upcoming: int
    past: int
    undated: int
    bodies_with_events: int
    families: int
    earliest: Optional[datetime] = None
    latest: Optional[datetime] = None


@router.get("", response_model=EventsDirectory, tags=["v2-events"],
            summary="Events folder directory — every EU body's events, aggregated",
            description=(
                "**What it does**\nOne-call overview of the cross-body events feed: total events, how "
                "many are upcoming vs past vs undated, how many bodies and policy families are covered, "
                "and the date span.\n\n**When to use it**\nBefore querying the feed, to see the shape of "
                "what is there.\n\n**Input**\nNo parameters.\n\n**Try it**\n```\nGET /api/v2/events\n```\n\n"
                "**You get back**\nA summary object. Then call `/api/v2/events/all` to read the feed, "
                "`/api/v2/events/bodies` to see the pick-list, or `/api/v2/events/{id}` for one event.\n\n"
                "**Data freshness**\nLive from economy_items + eu_calendar_events."))
async def directory(request: Request, db: Session = Depends(get_db),
                    user: User = Depends(api_user_with_rate_limit)):
    items = _fetch(db, codes=None, since=None, until=None, when="all", q=None, sources={"economy", "calendar"})
    now = datetime.now(timezone.utc)
    dated = [it["document_date"] for it in items if it["document_date"]]
    return EventsDirectory(
        total_events=len(items),
        upcoming=sum(1 for d in dated if d >= now),
        past=sum(1 for d in dated if d < now),
        undated=len(items) - len(dated),
        bodies_with_events=len({it["body_code"] for it in items}),
        families=len(FAMILIES),
        earliest=min(dated) if dated else None,
        latest=max(dated) if dated else None,
    )


@router.get("/all", response_model=PaginatedResponse[EventItem], tags=["v2-events"],
            summary="All events, all bodies (pick your scope)",
            description=(
                "**What it does**\nThe unified events feed across every EU body, newest first.\n\n"
                "**When to use it**\nOne call for 'all events from the bodies I care about'. Scope it "
                "with `body` (comma-separated codes) and/or `family` (a Brubru policy family, e.g. "
                "`defence-security-borders`); omit both for every body.\n\n**Input**\n`body` "
                "(comma list of body codes), `family` (comma list of family slugs), `when` "
                "(upcoming | past | all), `from` / `to` (YYYY-MM-DD on the event date), `days` (shorthand "
                "window: the next N days when `when=upcoming`, otherwise the last N days), `q` (free text), "
                "`source` (economy | calendar | all), `order` (recent | oldest | title), `page`, `limit` "
                "(max 100), `updated_from` / `updated_to` (only what changed in that window), `include_removed` "
                "(default false: an event its source no longer publishes, or one another event has replaced, is "
                "left out; true lists it, marked).\n\n**Try it**\n```\nGET /api/v2/events/all?when=upcoming&days=14\n"
                "GET /api/v2/events/all?family=defence-security-borders&when=upcoming\n"
                "GET /api/v2/events/all?body=commission,parliament,ecb&order=recent\n"
                "GET /api/v2/events/all?updated_from=2026-12-01T00:00:00Z&include_removed=true\n```\n\n**You get back**\n"
                "A paginated envelope of events. Each carries the 5 datapoints (`body_txt` / `body_html` "
                "null on the list — fetch the detail endpoint), plus body_code, body_name, the policy "
                "families, source and (for calendar events) event_type and venue. `published_from` / "
                "`published_to` echo the date window actually applied. Undated events sort "
                "last. With `include_removed=true`, a marked item also carries `removed_date` (when Brubru found it gone from its source) or `superseded_by` (the id of the item that replaces it). To keep a copy in step, pull `updated_from` with `include_removed=true` and drop or swap what comes back marked.\n\n**Data freshness**\nLive union of economy_items + eu_calendar_events."))
async def list_events(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(api_user_with_rate_limit),
    body: Optional[str] = Query(None, description="Comma-separated body codes (e.g. commission,parliament,ecb,sesar)."),
    family: Optional[str] = Query(None, description="Comma-separated Brubru policy family slugs (see /api/v2/events/bodies)."),
    when: str = Query("all", description="upcoming | past | all."),
    from_: Optional[date] = Query(None, alias="from", description="Only events on/after this date (YYYY-MM-DD)."),
    to: Optional[date] = Query(None, description="Only events on/before this date (YYYY-MM-DD)."),
    days: Optional[int] = Query(None, ge=1, le=3650, description="Shorthand window: with when=upcoming, the next N days; otherwise the last N days. Ignored if `from`/`to` already bound that side."),
    q: Optional[str] = Query(None, description="Free-text search over title and summary."),
    source: str = Query("all", description="economy | calendar | all."),
    include_body: bool = Query(True, description="Serve body_txt and body_html on every item (default). false gives a lighter page."),
    order: str = Query("recent", description="recent | oldest | title | soonest. With when=upcoming use `soonest` (or `oldest`): `recent` sorts date DESCENDING and returns the most DISTANT event first."),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    # See api/v2/economy_endpoints.py: v2 is split between `since`/`until` and
    # `from`/`to`, and an unknown query param is dropped silently with HTTP 200.
    since: Optional[date] = Query(None, alias="since", include_in_schema=False),
    until: Optional[date] = Query(None, alias="until", include_in_schema=False),
    updated_from: Optional[datetime] = Query(
        None, description="Only items whose record changed on/after this timestamp (incremental sync)."),
    updated_to: Optional[UpperBoundDatetime] = Query(
        None, description="Only items whose record changed on/before this timestamp."),
    include_removed: bool = Query(False, description=INCLUDE_REMOVED_DOC),
):
    if when not in _WHENS:
        raise HTTPException(400, f"when must be one of {sorted(_WHENS)}")
    if source not in _SOURCES:
        raise HTTPException(400, f"source must be one of {sorted(_SOURCES)}")
    if order not in _ORDERS:
        raise HTTPException(400, f"order must be one of {sorted(_ORDERS)}")
    order = _ORDER_ALIASES.get(order, order)
    if from_ is None and since is not None:
        from_ = since
    if to is None and until is not None:
        to = until
    sources = {"economy", "calendar"} if source == "all" else {source}
    # `days` was never declared, so FastAPI dropped it silently and the caller
    # got the entire 7,300-event corpus back believing it was windowed
    # (28 July 2026). For a forward-looking query the window runs forwards;
    # otherwise backwards. An explicit from/to always wins on its own side.
    if days is not None:
        if when == "upcoming":
            if to is None:
                to = date.today() + timedelta(days=days)
        elif from_ is None:
            from_ = date.today() - timedelta(days=days)
    if unknown_families(family):
        raise HTTPException(400, f"family must be one of {sorted(FAMILIES)}")
    codes = _resolve_scope(body, family)
    # a route called directly (not over HTTP) binds the Query object for an argument left out
    window_ = validate_window(updated_from=updated_from if isinstance(updated_from, datetime) else None,
                              updated_to=updated_to if isinstance(updated_to, datetime) else None)
    items = _fetch(db, codes=codes, since=from_, until=to, when=when, q=q, sources=sources,
                   include_removed=include_removed is True)
    items = [it for it in items if changed_within(it, window_["updated_from"], window_["updated_to"])]
    keyf, rev = _sort_key(order)
    items.sort(key=keyf, reverse=rev)
    if q and order != "title":
        # A search shows what has the words in its title before what only mentions them; the sort above stays within each.
        items.sort(key=lambda it: 0 if in_title(q, it.get("title")) else 1)
    total = len(items)
    window = items[(page - 1) * limit: (page - 1) * limit + limit]
    if include_body:
        _load_economy_bodies(db, window)
    names = _body_names(db)
    return build_envelope(
        [_to_item(it, names, with_body=include_body) for it in window], total, page, limit,
        published_from=from_, published_to=to,
        updated_from=window_["updated_from"], updated_to=window_["updated_to"],
    )


@router.get("/ft-portal", response_model=PaginatedResponse[EventItem], tags=["v2-events"],
            summary="EU Funding & Tenders Portal events",
            description=(
                "**What it does**\nThe events the EU Funding & Tenders Portal lists (info days, brokerage events, "
                "webinars, trainings): `/api/v2/events/all` with `body=ftportal`, in the same shape as every other "
                "event, each typed (`event_type`: conference, webinar, workshop, training) by Brubru's calendar.\n\n"
                "**When to use it**\nTo see the portal's coming info days and webinars beside the other EU events, "
                "without knowing its body code. Until 29 Oct 2026 these were served at `/api/v2/funding/ft-events` "
                "only (a funding list's shape, untyped, other ids); that route still answers, as a legacy route.\n\n"
                "**Input**\n`when` (upcoming | past | all), `from` / `to` (YYYY-MM-DD on the event date), `days` "
                "(the next N days with when=upcoming, otherwise the last N), `q` (free text), `source` (economy | "
                "calendar | all), `order` (recent | oldest | title | soonest), `page`, `limit` (default 20, max 100), "
                "`include_body` (default true).\n\n"
                "**Try it**\n```\nGET /api/v2/events/ft-portal?when=upcoming&order=soonest\n```\n\n"
                "**You get back**\nA paginated envelope of EventItem: the 5 datapoints, `body_code` (`ftportal`), "
                "`body_name`, `families` (`funding`), `source`, `event_type`. `venue` is null: the portal's event "
                "index states none (read 29 Oct 2026: its records carry title, dates, programmes, audiences, the "
                "details and recording links, no place).\n\n**Data freshness**\nDaily, from the portal's events "
                "index (SEDIA-EVENTS), typed in Brubru's calendar."))
async def list_ft_portal_events(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(api_user_with_rate_limit),
    when: str = Query("all", description="upcoming | past | all."),
    from_: Optional[date] = Query(None, alias="from", description="Only events on/after this date (YYYY-MM-DD)."),
    to: Optional[date] = Query(None, description="Only events on/before this date (YYYY-MM-DD)."),
    days: Optional[int] = Query(None, ge=1, le=3650, description="Shorthand window: with when=upcoming, the next N days; otherwise the last N days."),
    q: Optional[str] = Query(None, description="Free-text search over title and summary."),
    source: str = Query("all", description="economy | calendar | all."),
    include_body: bool = Query(True, description="Serve body_txt and body_html on every item (default)."),
    order: str = Query("recent", description="recent | oldest | title | soonest."),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    since: Optional[date] = Query(None, alias="since", include_in_schema=False),
    until: Optional[date] = Query(None, alias="until", include_in_schema=False),
    updated_from: Optional[datetime] = Query(
        None, description="Only items whose record changed on/after this timestamp (incremental sync)."),
    updated_to: Optional[UpperBoundDatetime] = Query(
        None, description="Only items whose record changed on/before this timestamp."),
    include_removed: bool = Query(False, description=INCLUDE_REMOVED_DOC),
):
    """/events/all with body=ftportal (Phase 3, proposal of 23 Oct 2026 §2). Every argument is passed: a
    route function called directly binds its Query default for any argument left out."""
    return await list_events(request=request, db=db, user=user, body="ftportal", family=None, when=when,
                             from_=from_, to=to, days=days, q=q, source=source, include_body=include_body,
                             order=order, page=page, limit=limit, since=since, until=until,
                             updated_from=updated_from, updated_to=updated_to, include_removed=include_removed)


@router.get("/bodies", response_model=dict, tags=["v2-events"],
            summary="Pick-list: bodies and policy families with event counts",
            description=(
                "**What it does**\nThe discovery endpoint for the `body` and `family` filters: every body "
                "that has events (with its count and families) and every Brubru policy family (with its "
                "bodies and total event count).\n\n**When to use it**\nTo build a body/family picker, or "
                "to see what `family=` expands to.\n\n**Input**\nNo parameters.\n\n**Try it**\n```\n"
                "GET /api/v2/events/bodies\n```\n\n**You get back**\n`{bodies: [...], families: [...]}`.\n\n"
                "**Data freshness**\nLive."))
def bodies_facet(request: Request, db: Session = Depends(get_db),
                       user: User = Depends(api_user_with_rate_limit)):
    items = _fetch(db, codes=None, since=None, until=None, when="all", q=None, sources={"economy", "calendar"})
    names = _body_names(db)
    by_body: dict = {}
    for it in items:
        by_body[it["body_code"]] = by_body.get(it["body_code"], 0) + 1
    bodies = [EventBody(code=c, name=names.get(c), families=families_for_body(c), event_count=n)
              for c, n in sorted(by_body.items(), key=lambda kv: -kv[1])]
    fams = []
    for slug, f in FAMILIES.items():
        member = set(f["bodies"])
        fams.append(EventFamily(slug=slug, label=f["label"], bodies=f["bodies"],
                                event_count=sum(n for c, n in by_body.items() if c in member)))
    fams.sort(key=lambda x: -x.event_count)
    return {"bodies": [b.model_dump() for b in bodies], "families": [f.model_dump() for f in fams]}


@router.get("/{event_id}", response_model=EventItem, tags=["v2-events"],
            summary="One event (full text)",
            description=(
                "**What it does**\nReturns one event in full, including `body_txt` / `body_html` where "
                "the source provides them.\n\n**When to use it**\nAfter finding an event id on "
                "`/api/v2/events/all`.\n\n**Input**\n`event_id` — the prefixed aggregator id (e.g. "
                "`e12345` or `c<uuid>`).\n\n**Try it**\n```\nGET /api/v2/events/e12345\n```\n\n"
                "**You get back**\nA single event with the full 5-datapoint contract.\n\n"
                "**Data freshness**\nLive."))
def get_event(request: Request,
                    event_id: str = PathParam(..., description="Prefixed aggregator id: 'e<n>' or 'c<uuid>'."),
                    db: Session = Depends(get_db),
                    user: User = Depends(api_user_with_rate_limit)):
    names = _body_names(db)
    if event_id.startswith("e") and event_id[1:].isdigit() and int(event_id[1:]) <= PK_MAX:
        r = db.execute(text(
            "SELECT id, body_code, title, summary, public_url, body_txt, body_html, document_date, creation_date, "
            f"updated_at{removal_cols(db)} FROM economy_items WHERE id = :id AND item_type IN ('event', 'eic_event')"), {"id": int(event_id[1:])}).fetchone()
        if r:
            it = {"id": event_id, "body_code": r.body_code, "source": "economy", "title": r.title,
                  "summary": r.summary, "event_type": None, "venue": None, "public_url": r.public_url,
                  "document_date": r.document_date, "creation_date": r.creation_date,
                  "updated_at": r.updated_at, "body_txt": r.body_txt, "body_html": r.body_html,
                  "removed_at": getattr(r, "removed_at", None),
                  "superseded_by": f"e{r.superseded_by}" if getattr(r, "superseded_by", None) else None}
            return _to_item(it, names, with_body=True)
    elif event_id.startswith("c") and is_uuid(event_id[1:]):
        r = db.execute(text(
            "SELECT id, institution::text AS institution, title, description, source_url, agenda_url, "
            "start_date, start_time, first_seen, last_updated, event_type::text AS event_type, venue "
            "FROM eu_calendar_events WHERE id = :id"), {"id": event_id[1:]}).fetchone()
        if r:
            body = CAL_INSTITUTION_TO_BODY.get(r.institution, (r.institution or "").lower())
            it = {"id": event_id, "body_code": body, "source": "calendar", "title": r.title,
                  "summary": r.description, "event_type": r.event_type, "venue": r.venue,
                  "public_url": _cal_url(r), "document_date": _cal_dt(r.start_date, r.start_time),
                  "creation_date": r.first_seen, "last_updated": r.last_updated,
                  "body_txt": r.description, "body_html": None}
            return _to_item(it, names, with_body=True)
    raise HTTPException(404, f"No event with id {event_id}")
