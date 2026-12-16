"""European Council and Eurogroup meetings, read from the Council's own meeting feeds.

Why (16 Dec 2026): /euco-meetings and /eurogroup-meetings read ``council_register_items``, which a
browser scrape filled once, on 5 June 2026: 4 and 5 meetings, the European Council of 16 December
2026 still on the 17th, the Special European Council of 26-27 November missing.

``scripts/sync_council_meeting_feeds.py`` now reads the Council's meetings feeds every day into
``council_feed_meetings``: one row per meeting page, keyed on the Council's page id, which stays when
a meeting moves. A European Council meeting also carries the papers the Council published for it in
its public register (the annotated draft agenda, draft guidelines, draft conclusions), which Brubru
already reads three times a day into ``institutional_publications`` (source ``consilium_register``):
matched here, when asked, so the register stays their one store.

What this does NOT cover: meetings older than the feeds reached on 16 Dec 2026 (European Council
before 30 May 2022, Eurogroup before 13 March 2023), the "Main results" and agenda highlights on the
meeting pages (behind the Council's browser check), and Eurogroup papers (the register holds none).
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import HTTPException, Query, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from ._date_bounds import UpperBoundDatetime

from . import _council_meetings_from_register as reg
from ._row_dates import row_updated

BODY_OF = {"euco_meeting": "european_council", "eurogroup_meeting": "eurogroup"}
BODY_NAME = {"european_council": "European Council", "euro_summit": "Euro Summit", "eurogroup": "Eurogroup"}
CONFIGURATION = {"eurogroup": "EUROGROUP"}

# European Council papers in the register, by the heading the Council gives them:
#   European Council meeting (15 and 16 October 2026) – Annotated draft agenda
#   Special meeting of the European Council (26 and 27 November 2026) – Draft conclusions
PAPER_KINDS = ("Annotated draft agenda", "Draft guidelines for conclusions", "Draft conclusions", "Summary table")
AGENDA = PAPER_KINDS[0]
_PAPER_RE = re.compile(
    r"^(Special meeting of the )?European Council(?: meeting)? \(([^()]*\d{4})\)\s*[-–]\s*("
    + "|".join(PAPER_KINDS) + r")\b")
_SQL_PAPER = "^(Special meeting of the )?European Council( meeting)? \\("
_FIRST_DAY_RE = re.compile(r"^(\d{1,2})(?:\s+([A-Z][a-z]+))?(?:\s+and\s+\d{1,2})?\s+([A-Z][a-z]+)\s+(\d{4})$")
# The formal meetings an annotated draft agenda is written for. Informal meetings, retreats, video
# conferences and the Tripartite Social Summit have none.
FORMAL = {"European Council": False, "Special European Council": True}
PAPER_DAYS = 3


def first_day(when: str) -> Optional[date]:
    """'15 and 16 October 2026' -> 15 Oct; '30 June and 1 July 2022' -> 30 Jun; None if unreadable."""
    m = _FIRST_DAY_RE.match(" ".join((when or "").split()))
    if not m:
        return None
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2) or m.group(3)} {m.group(4)}", "%d %B %Y").date()
    except ValueError:
        return None


@dataclass
class Paper:
    id: str
    external_id: str
    kind: str
    special: bool
    day: date
    url: Optional[str]
    document_date: Optional[date]
    created_at: Optional[datetime]
    updated: Optional[datetime]

    def order(self) -> tuple:
        return (PAPER_KINDS.index(self.kind), self.document_date or date.min,
                reg._number(self.external_id), reg._version_rank(self.external_id))

    def as_listed(self) -> dict:
        return {"id": self.id, "kind": self.kind, "reference": reg.reference(self.external_id),
                "document_date": self.document_date.isoformat() if self.document_date else None,
                "url": self.url}


@dataclass
class FeedMeeting:
    id: str
    body: str
    title: str
    summary: Optional[str]
    start: date
    end: Optional[date]
    public_url: str
    feed_url: str
    removed_at: Optional[datetime]
    old_ids: list
    first_seen: Optional[datetime]
    last_updated: Optional[datetime]
    papers: list = field(default_factory=list)

    @property
    def when_text(self) -> str:
        s, e = self.start, self.end
        if e is None:
            return f"{s.day} {s:%B %Y}"
        if (s.year, s.month) == (e.year, e.month):
            return f"{s.day} and {e.day} {s:%B %Y}"
        return f"{s.day} {s:%B} and {e.day} {e:%B %Y}" if s.year == e.year else f"{s.day} {s:%B %Y} and {e.day} {e:%B %Y}"

    @property
    def full_title(self) -> str:
        return f"{self.title}, {self.when_text}"

    @property
    def updated(self) -> Optional[datetime]:
        stamps = [s for s in [self.last_updated] + [p.updated for p in self.papers] if s is not None]
        return max(stamps, key=_utc) if stamps else None

    def sorted_papers(self) -> list:
        return sorted(self.papers, key=Paper.order)

    def agenda(self) -> Optional[Paper]:
        agendas = [p for p in self.papers if p.kind == AGENDA]
        return max(agendas, key=Paper.order) if agendas else None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def load_meetings(db: Session, body: str) -> list:
    """Every meeting of one body, newest first (a few hundred rows at most)."""
    rows = db.execute(text(
        "SELECT id::text AS id, body, title, summary, start_date, end_date, public_url, feed_url, removed_at, "
        "       old_ids, first_seen, last_updated "
        "FROM council_feed_meetings WHERE body = :b ORDER BY start_date DESC, guid DESC"),
        {"b": body}).mappings().all()
    return [FeedMeeting(id=r["id"], body=r["body"], title=r["title"], summary=r["summary"], start=r["start_date"],
                        end=r["end_date"], public_url=r["public_url"], feed_url=r["feed_url"],
                        removed_at=r["removed_at"], old_ids=[str(i) for i in (r["old_ids"] or [])],
                        first_seen=r["first_seen"], last_updated=r["last_updated"]) for r in rows]


def load_papers(db: Session) -> list:
    """The European Council's papers in the register (18 on 16 Dec 2026, from 2025)."""
    rows = db.execute(text(
        "SELECT id, external_id, title, url, published_date, created_at, updated_at, updated_date "
        "FROM institutional_publications "
        "WHERE source_slug = :s AND category = 'document' AND title ~ :rx"),
        {"s": reg.SOURCE, "rx": _SQL_PAPER}).mappings().all()
    papers = []
    for r in rows:
        m = _PAPER_RE.match(" ".join((r["title"] or "").split()))
        day = first_day(m.group(2)) if m else None
        if day is None:
            continue
        papers.append(Paper(id=str(r["id"]), external_id=r["external_id"], kind=m.group(3), special=bool(m.group(1)),
                            day=day, url=r["url"], document_date=reg._as_date(r["published_date"]),
                            created_at=r["created_at"], updated=row_updated(dict(r))))
    return papers


def attach_papers(meetings: list, papers: list) -> None:
    """Each paper joins the formal meeting of its kind (special or not) nearest its first day, within
    PAPER_DAYS: a meeting the Council moved keeps its papers (headed 17 and 18 December, held on the 16th)."""
    formal = [m for m in meetings if m.removed_at is None and m.title in FORMAL]
    for p in papers:
        near = [m for m in formal if FORMAL[m.title] == p.special and abs((m.start - p.day).days) <= PAPER_DAYS]
        if near:
            min(near, key=lambda m: (abs((m.start - p.day).days), m.start)).papers.append(p)


def compose_body(m: FeedMeeting, texts: dict) -> tuple:
    """The meeting's facts, the feed's summary, its register papers, then its latest agenda's text."""
    days = m.start.isoformat() + (f" to {m.end.isoformat()}" if m.end else "")
    facts = [("Body", BODY_NAME[m.body]), ("Meeting date", days), ("Meeting page", m.public_url)]
    if m.removed_at is not None:
        facts.append(("Status", f"no longer listed by the Council since {m.removed_at.date().isoformat()}"))
    txt = [m.full_title] + [f"{k}: {v}" for k, v in facts]
    html = [f"<h2>{_html.escape(m.full_title)}</h2><ul>"
            + "".join(f"<li><strong>{_html.escape(k)}:</strong> {_html.escape(v)}</li>" for k, v in facts) + "</ul>"]
    if m.summary:
        txt += ["", m.summary]
        html.append(f"<p>{_html.escape(m.summary)}</p>")
    papers = m.sorted_papers()
    if papers:
        txt += ["", "Papers in the Council's public register:"]
        html.append("<h3>Papers in the Council's public register</h3><ul>")
        for p in papers:
            dated = f", dated {p.document_date.isoformat()}" if p.document_date else ""
            label = f"{p.kind}, {reg.reference(p.external_id)}{dated}"
            txt.append(f"- {label}: {p.url}" if p.url else f"- {label}")
            html.append(f'<li><a href="{_html.escape(p.url)}">{_html.escape(label)}</a></li>' if p.url
                        else f"<li>{_html.escape(label)}</li>")
        html.append("</ul>")
    agenda = m.agenda()
    if agenda is not None:
        body_txt, body_html = texts.get(agenda.id, (None, None))
        if body_txt:
            heading = f"{AGENDA}, {reg.reference(agenda.external_id)}"
            txt += ["", heading + ":", body_txt]
            html.append(f"<h3>{_html.escape(heading)}</h3>{body_html or ''}")
    return "\n".join(txt), "<article>" + "".join(html) + "</article>"


def texts_needed(meetings: list) -> list:
    return [a.id for a in (m.agenda() for m in meetings) if a is not None]


def to_item(m: FeedMeeting, content_type: str, texts: dict):
    from .council_register import CouncilRegisterItemModel  # lazy: that module imports nothing from here
    body_txt, body_html = compose_body(m, texts)
    agenda = m.agenda()
    return CouncilRegisterItemModel(
        id=m.id,
        content_type=content_type,
        title=m.full_title,
        council_configuration=CONFIGURATION.get(m.body),
        document_ref=reg.reference(agenda.external_id) if agenda else None,
        pdf_url=agenda.url if agenda else None,
        source_url=m.feed_url,
        public_url=m.public_url,
        meeting_date=m.start,
        meeting_end_date=m.end,
        documents=[p.as_listed() for p in m.sorted_papers()] if m.body == "european_council" else None,
        body_txt=body_txt,
        body_html=body_html,
        document_date=m.start,
        creation_date=m.first_seen,
        updated_date=m.updated,
        removed_date=m.removed_at,
    )


def _loaded(db: Session, content_type: str) -> list:
    body = BODY_OF[content_type]
    meetings = load_meetings(db, body)
    if body == "european_council":
        attach_papers(meetings, load_papers(db))
    return meetings


def _in(day: Optional[date], lo: Optional[date], hi: Optional[date]) -> bool:
    return (lo is None or day >= lo) and (hi is None or day <= hi)


def _changed(stamp: Optional[datetime], lo: Optional[datetime], hi: Optional[datetime]) -> bool:
    if lo is None and hi is None:
        return True
    if stamp is None:
        return False
    stamp = _utc(stamp)
    return (lo is None or stamp >= _utc(lo)) and (hi is None or stamp <= _utc(hi))


def list_meetings(db: Session, content_type: str, *, q, published_from, published_to, updated_from, updated_to,
                  include_removed: bool, limit: int, page: int) -> tuple:
    """(items for the page, total). A removed meeting shows with `include_removed` or an updated_ window,
    so an incremental sync sees it go."""
    show_removed = include_removed or updated_from is not None or updated_to is not None
    needle = (q or "").strip().lower()
    kept = []
    for m in _loaded(db, content_type):
        if m.removed_at is not None and not show_removed:
            continue
        if not _in(m.start, published_from, published_to) or not _changed(m.updated, updated_from, updated_to):
            continue
        if needle and needle not in " ".join([m.full_title, m.summary or ""]
                                             + [reg.reference(p.external_id) for p in m.papers]
                                             + [p.kind for p in m.papers]).lower():
            continue
        kept.append(m)
    window = kept[(page - 1) * limit: page * limit]
    texts = reg.read_texts(db, texts_needed(window))
    return [to_item(m, content_type, texts) for m in window], len(kept)


def get_meeting(db: Session, content_type: str, item_id: str):
    """By the meeting's id, or by the id the same meeting had in council_register_items. None if absent."""
    key = (item_id or "").strip().lower()
    meetings = _loaded(db, content_type)
    found = next((m for m in meetings if m.id == key), None) or next((m for m in meetings if key in m.old_ids), None)
    if found is None:
        return None
    return to_item(found, content_type, reg.read_texts(db, texts_needed([found])))


# --------------------------------------------------------------------------- #
# Route words, shared by /euco-meetings and /eurogroup-meetings (v1 and v2)    #
# --------------------------------------------------------------------------- #
_WHAT = {
    "european_council": (
        "Returns the meetings of the European Council (the EU heads of state or government) as the Council lists them, "
        "newest first: European Councils and special European Councils, informal meetings and retreats, video "
        "conferences and the Tripartite Social Summit. Each carries its days, the Council's one-line summary where it "
        "gives one, and the papers the Council published for it in its public register: the annotated draft agenda "
        "(its whole text is in the body), draft guidelines for conclusions and draft conclusions.",
        "- Read every day from the Council's European Council meetings feed, which lists every meeting to come and the "
        "latest past ones. Brubru keeps every meeting it has read: from 30 May 2022, and growing.\n"
        "- Register papers are matched to the meeting by its heading (\"European Council meeting (15 and 16 October "
        "2026)\"): the Council publishes them for formal and special European Councils only, and not for every one.\n"
        "- Not included: the \"Main results\" pages, the adopted conclusions, meetings before 30 May 2022.",
        "To see when EU leaders meet next and what they will discuss, to read a summit's annotated draft agenda, or "
        "to list the summits of a period.",
    ),
    "eurogroup": (
        "Returns the meetings of the Eurogroup (the finance ministers of the euro-area countries) as the Council lists "
        "them, newest first, each with its day and the Council's one-line summary where it gives one.",
        "- Read every day from the Council's Eurogroup meetings feed, which lists every meeting to come and the latest "
        "past ones. Brubru keeps every meeting it has read: from 13 March 2023, and growing.\n"
        "- Not included: the \"Main results\" pages, the Eurogroup's statements and agendas, meetings before 13 March 2023.",
        "To see when the euro-area finance ministers meet next and what they will discuss, or to list their meetings "
        "of a period.",
    ),
}


def list_description(body: str, example: str) -> str:
    what, coverage, when = _WHAT[body]
    papers = (" or the Council reference of one of its papers (`ST 11447 2026`)" if body == "european_council" else "")
    documents = ("; `documents` its register papers, each with its kind, Council reference, date and PDF link; "
                 "`document_ref` and `pdf_url` the latest annotated draft agenda" if body == "european_council" else "")
    return f"""**What it does**
{what}

{coverage}
- A meeting the Council moves to another day keeps its `id`. One the Council stops listing (cancelled) is hidden unless you ask for it.

**When to use it**
{when}

**Input**
- `q`: words in the meeting's title or summary{papers}.
- `published_from`, `published_to`: bound on the day the meeting starts.
- `updated_from`, `updated_to`: when the meeting last changed (its days, title, summary or papers). A window also returns the meetings the Council stopped listing, with `removed_date`, so an incremental sync sees them go.
- `include_removed`: `true` also returns the meetings the Council no longer lists.
- `limit` (default 25, max 100), `page` (from 1).

**Try it**
```
{example}
```

**You get back**
A `PaginatedResponse[CouncilRegisterItemModel]` of meetings. `id` is Brubru's id for the meeting (an id these routes gave before 16 December 2026 still opens it); `title` the Council's name for the meeting and its days; `meeting_date` and `meeting_end_date` its first and last day (`meeting_end_date` null for a one-day meeting){documents}; `public_url` the meeting's page on consilium.europa.eu; `source_url` the feed it was read from. Each item carries `body_txt`, `body_html`, `document_date` (the first day), `creation_date` and `updated_date`."""


def item_description(body: str) -> str:
    extra = (", its register papers and the text of its latest annotated draft agenda" if body == "european_council" else "")
    return (f"Fetch one {BODY_NAME[body]} meeting by the `id` the list gives it, or by the id these routes gave it before "
            f"16 December 2026. Returns the same shape as the list: its days, the Council's summary{extra}. A meeting the "
            "Council no longer lists is still returned, with `removed_date` set. 404 with `reason_code: not_found` if absent.")


def meeting_params(
    q: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    include_removed: bool = Query(False),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
) -> dict:
    return dict(q=q, published_from=published_from, published_to=published_to, updated_from=updated_from,
                updated_to=updated_to, include_removed=include_removed, limit=limit, page=page)


def list_route(db: Session, request: Request, content_type: str, params: dict, *, op_title: str, op_type: str):
    from ._envelope import build_envelope
    items, total = list_meetings(db, content_type, **params)
    return build_envelope(
        items, total=total, page=params["page"], limit=params["limit"],
        published_from=params["published_from"], published_to=params["published_to"],
        updated_from=params["updated_from"], updated_to=params["updated_to"],
        op_core_title=op_title, op_core_type=op_type, op_core_identifier=str(request.url))


def item_route(db: Session, content_type: str, item_id: str):
    found = get_meeting(db, content_type, item_id)
    if found is None:
        raise HTTPException(status_code=404, detail={
            "reason_code": "not_found",
            "message": f"No {BODY_NAME[BODY_OF[content_type]]} meeting with id {item_id}"})
    return found
