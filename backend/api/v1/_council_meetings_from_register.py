"""Council meetings and their agendas, read from the Council's own public register.

Why (15 Dec 2026, B027): /council-meetings and /council-oj-agendas read
``council_register_items``, which ``scripts/sync_council_register.py`` filled once, on
5 June 2026, and never again. It was never scheduled, and the pages it reads on
www.consilium.europa.eu answer the Railway container with a browser check. Both routes
served nothing after early June.

The Council publishes every meeting's papers in its public register, and Brubru already
reads that register three times a day, by reference, from data.consilium.europa.eu
(``scripts/discover_council_documents.py`` into ``institutional_publications``, source
``consilium_register``). Each paper names its kind and its meeting in its heading, and
the job stores the meeting date in ``extra_metadata.meeting_date``:

    Provisional agenda: Council (General Affairs), 15 December 2026        ST 16922 2026 INIT
    Provisional list of 'A' items: Council (Justice and Home Affairs), 4 and 5 June 2026
    List of 'A' items / List of adopted 'A' items / Draft minutes: Council (...), ...

An agenda is one paper, each version its own row. A meeting is the papers of one
configuration on one date, grouped here when asked, so the register stays the one store
and nothing writes a second copy.

What this does NOT cover: informal ministerial meetings (no register papers), the
Council's "Main results" web page (behind the browser check), and anything before the
register reads began (15 July 2024).
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from ._row_dates import row_updated

SOURCE = "consilium_register"

AGENDA = "Provisional agenda"
ADOPTED = "List of adopted 'A' items"
# The order a meeting lists its papers in: the agenda first, the minutes last.
KINDS = (AGENDA, "Provisional list of 'A' items", "List of 'A' items", ADOPTED, "Draft minutes")

_TITLE_RE = re.compile(
    r"^(Provisional agenda|Provisional list of 'A' items|List of adopted 'A' items|List of 'A' items"
    r"|Draft minutes): Council \(((?:[^()]|\([^()]*\))*)\)(?:,\s*(.+))?$")
# Sent as a bound parameter, so the quotes around A are plain quotes, not SQL-escaped ones
# (doubled, they matched only the agendas and the minutes: 615 of 1,282 papers).
_SQL_TITLE = ("^(Provisional agenda|Provisional list of 'A' items|List of adopted 'A' items"
              "|List of 'A' items|Draft minutes): Council \\(")
# "4 and 5 June 2026", and across two months "30 November and 1 December 2026" (O272).
_SPAN_RE = re.compile(r"^(\d{1,2})(?:\s+([A-Z][a-z]+))?\s+and\s+(\d{1,2})\s+([A-Z][a-z]+)\s+(\d{4})$")
_MONTHS = {name: i for i, name in enumerate(("January", "February", "March", "April", "May", "June", "July", "August",
                                             "September", "October", "November", "December"), start=1)}
_REF_RE = re.compile(r"^([A-Z]+)-(\d+)-(\d{4})-(INIT|REV|ADD|COR)(?:-(\d+))?$")

# The ten configurations, by the name the register's headings give them. Competitiveness
# is headed with its parts in brackets: "Competitiveness (Internal Market, Industry, ...)".
_BASE_CODES = (
    ("General Affairs", "GAC"),
    ("Foreign Affairs", "FAC"),
    ("Economic and Financial Affairs", "ECOFIN"),
    ("Justice and Home Affairs", "JHA"),
    ("Employment, Social Policy, Health and Consumer Affairs", "EPSCO"),
    ("Competitiveness", "COMPET"),
    ("Transport, Telecommunications and Energy", "TTE"),
    ("Agriculture and Fisheries", "AGRIFISH"),
    ("Environment", "ENVI"),
    ("Education, Youth, Culture and Sport", "EYCS"),
)
_CODE_NAMES = {
    "GAC": "General Affairs Council",
    "FAC": "Foreign Affairs Council",
    "ECOFIN": "Economic and Financial Affairs Council",
    "JHA": "Justice and Home Affairs Council",
    "EPSCO": "Employment, Social Policy, Health and Consumer Affairs Council",
    "COMPET": "Competitiveness Council",
    "TTE": "Transport, Telecommunications and Energy Council",
    "AGRIFISH": "Agriculture and Fisheries Council",
    "ENVI": "Environment Council",
    "EYCS": "Education, Youth, Culture and Sport Council",
}
# Headings that spell a sub-formation another way (one paper each, Nov 2026 and May 2025).
_NAME_ALIASES = {
    "Foreign Affairs Defence": "Foreign Affairs/Defence",
    "Foreign Affairs with Defence Ministers": "Foreign Affairs/Defence",
}
# The codes the other Council routes and the calendar use for the same formations.
CODE_ALIASES = {"ENV": "ENVI", "EDUC": "EYCS"}


def configuration(name: str) -> tuple[Optional[str], Optional[str], str]:
    """(code, part, display) for a heading's configuration name.

    "Foreign Affairs/Trade" -> ("FAC", "Trade", "Foreign Affairs Council (Trade)").
    A name outside the ten keeps code None and is shown as the register gives it."""
    name = re.sub(r"\s*/\s*", "/", " ".join((name or "").split()))
    name = _NAME_ALIASES.get(name, name)
    base, _, part = name.partition("/")
    code = next((c for n, c in _BASE_CODES if base == n or base.startswith(n + " (")), None)
    part = part or None
    if code is None:
        return None, part, f"Council ({name})"
    return code, part, _CODE_NAMES[code] + (f" ({part})" if part else "")


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def reference(external_id: str) -> str:
    """'ST-16922-2026-REV-1' -> 'ST 16922 2026 REV 1', the form the Council prints."""
    return (external_id or "").replace("-", " ")


def _version_rank(external_id: str) -> tuple:
    """INIT < REV 1 < REV 2; addenda and corrigenda rank after the text they amend."""
    m = _REF_RE.match(external_id or "")
    if not m:
        return (0, 0)
    kind, i = m.group(4), int(m.group(5) or 0)
    return ({"INIT": 0, "REV": 1, "COR": 2, "ADD": 3}[kind], i)


def _number(external_id: str) -> int:
    """The document's number, as a number: ST 9939 comes before ST 10669."""
    m = _REF_RE.match(external_id or "")
    return int(m.group(2)) if m else 0


def _as_date(value) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


@dataclass
class Paper:
    """One register document that belongs to a Council meeting."""
    id: str
    external_id: str
    kind: str
    title: str
    url: Optional[str]
    document_date: Optional[date]
    meeting_date: date
    when_text: Optional[str]
    code: Optional[str]
    part: Optional[str]
    display: str
    created_at: Optional[datetime]
    updated: Optional[datetime]

    @property
    def config_key(self) -> str:
        if self.code:
            return self.code.lower() + (f"-{_slug(self.part)}" if self.part else "")
        return _slug(self.display)

    @property
    def last_day(self) -> date:
        """A two-day meeting is headed '4 and 5 June 2026' or '30 November and 1 December 2026';
        the stored date is the first. A last day that is not within a week after it is ignored."""
        m = _SPAN_RE.match(self.when_text or "")
        if not m or m.group(4) not in _MONTHS:
            return self.meeting_date
        try:
            last = date(int(m.group(5)), _MONTHS[m.group(4)], int(m.group(3)))
        except ValueError:
            return self.meeting_date
        return last if self.meeting_date < last <= self.meeting_date + timedelta(days=6) else self.meeting_date

    def order(self) -> tuple:
        return (self.document_date or date.min, self.external_id.startswith("ST"),
                _version_rank(self.external_id))

    def as_listed(self) -> dict:
        return {"id": self.id, "kind": self.kind, "reference": reference(self.external_id),
                "document_date": self.document_date.isoformat() if self.document_date else None,
                "url": self.url}


@dataclass
class Meeting:
    key: str
    code: Optional[str]
    part: Optional[str]
    display: str
    start: date
    end: date
    papers: list = field(default_factory=list)

    def latest(self, kind: str) -> Optional[Paper]:
        of_kind = [p for p in self.papers if p.kind == kind]
        return max(of_kind, key=Paper.order) if of_kind else None

    def latest_each(self, kind: str) -> list:
        """The newest version of each distinct document of one kind (a meeting can have
        two lists of 'A' items: legislative and non-legislative deliberations)."""
        best: dict = {}
        for p in self.papers:
            if p.kind != kind:
                continue
            number = "-".join(p.external_id.split("-")[:3])
            if number not in best or p.order() > best[number].order():
                best[number] = p
        return sorted(best.values(), key=lambda p: p.external_id)

    @property
    def when_text(self) -> str:
        agenda = self.latest(AGENDA)
        if agenda and agenda.when_text:
            return agenda.when_text
        return f"{self.start.day} {self.start:%B %Y}"

    @property
    def title(self) -> str:
        return f"{self.display}, {self.when_text}"

    @property
    def updated(self) -> Optional[datetime]:
        stamps = [p.updated for p in self.papers if p.updated is not None]
        return max(stamps) if stamps else None

    @property
    def created(self) -> Optional[datetime]:
        stamps = [p.created_at for p in self.papers if p.created_at is not None]
        return min(stamps) if stamps else None

    def sorted_papers(self) -> list:
        return sorted(self.papers, key=lambda p: (KINDS.index(p.kind), p.document_date or date.min,
                                                  _number(p.external_id), _version_rank(p.external_id)))


def load_papers(db: Session, kinds: tuple = KINDS) -> list:
    """Every register paper of a Council meeting: light columns only, no text.

    One sequential pass over the register's titles (about 70 ms warm, 1,282 papers on
    15 Dec 2026); the text is read later, for the page being served only."""
    rows = db.execute(text(
        "SELECT id, external_id, title, url, published_date, created_at, updated_at, updated_date, "
        "       extra_metadata->>'meeting_date' AS meeting_date "
        "FROM institutional_publications "
        "WHERE source_slug = :s AND category = 'document' AND title ~ :rx"),
        {"s": SOURCE, "rx": _SQL_TITLE}).mappings().all()
    papers = []
    for r in rows:
        m = _TITLE_RE.match(" ".join((r["title"] or "").split()))
        meeting = _as_date(r["meeting_date"])
        if not m or m.group(1) not in kinds or meeting is None:
            continue
        code, part, display = configuration(m.group(2))
        papers.append(Paper(
            id=str(r["id"]), external_id=r["external_id"], kind=m.group(1),
            title=" ".join(r["title"].split()), url=r["url"],
            document_date=_as_date(r["published_date"]), meeting_date=meeting,
            when_text=(m.group(3) or "").strip() or None, code=code, part=part, display=display,
            created_at=r["created_at"], updated=row_updated(dict(r))))
    return papers


def group_meetings(papers: list) -> list:
    """Papers grouped into meetings, newest first.

    The agendas fix each meeting and its days; every other paper joins the meeting of
    its configuration whose days include its date. A paper whose agenda the register
    does not serve (restricted, or not yet released) starts a meeting of its own."""
    meetings: dict = {}
    by_config: dict = {}
    for p in sorted(papers, key=lambda p: (p.kind != AGENDA, p.meeting_date)):
        found = next((m for m in by_config.get(p.config_key, ())
                      if m.start <= p.meeting_date <= m.end), None)
        if found is None:
            key = f"{p.config_key}-{p.meeting_date.isoformat()}"
            found = meetings.get(key)
            if found is None:
                found = meetings[key] = Meeting(key=key, code=p.code, part=p.part, display=p.display,
                                                start=p.meeting_date, end=p.meeting_date)
                by_config.setdefault(p.config_key, []).append(found)
        found.papers.append(p)
        if p.kind == AGENDA:
            found.end = max(found.end, p.last_day)
    return sorted(meetings.values(), key=lambda m: (m.start, m.key), reverse=True)


def matching_ids(db: Session, ids: list, q: Optional[str], procedure: Optional[str]) -> set:
    """The papers among `ids` whose title, reference or text holds `q` and `procedure`."""
    if not ids:
        return set()
    where, params = ["id = ANY(CAST(:ids AS uuid[]))"], {"ids": ids}
    if q:
        where.append("(title ILIKE :q OR external_id ILIKE :q OR html_content ILIKE :q)")
        params["q"] = f"%{q}%"
    if procedure:
        where.append("html_content ILIKE :p")
        params["p"] = f"%{procedure}%"
    return {str(i) for i in db.execute(text(
        f"SELECT id FROM institutional_publications WHERE {' AND '.join(where)}"), params).scalars()}


def read_texts(db: Session, ids: list) -> dict:
    """id -> (body_txt, body_html) for the papers being served."""
    if not ids:
        return {}
    from .council_documents import _pub_body  # the one reader of register text (lazy: keeps imports one-way)
    rows = db.execute(text(
        "SELECT id, html_content, summary FROM institutional_publications "
        "WHERE id = ANY(CAST(:ids AS uuid[]))"), {"ids": list(ids)}).mappings().all()
    return {str(r["id"]): _pub_body(SimpleNamespace(**r)) for r in rows}


def compose_meeting_body(m: Meeting, texts: dict) -> tuple:
    """The meeting's facts, its papers, then the text of its latest agenda and of its
    lists of adopted 'A' items (what the Council adopted without discussion)."""
    days = m.start.isoformat() + (f" to {m.end.isoformat()}" if m.end != m.start else "")
    txt = [m.title, f"Configuration: {m.display}", f"Meeting date: {days}", "",
           "Papers in the Council's public register:"]
    html = [f"<h2>{_html.escape(m.title)}</h2><ul>"
            f"<li><strong>Configuration:</strong> {_html.escape(m.display)}</li>"
            f"<li><strong>Meeting date:</strong> {_html.escape(days)}</li></ul>",
            "<h3>Papers in the Council's public register</h3><ul>"]
    for p in m.sorted_papers():
        dated = f", dated {p.document_date.isoformat()}" if p.document_date else ""
        txt.append(f"- {p.kind}, {reference(p.external_id)}{dated}: {p.url or ''}".rstrip(": "))
        label = _html.escape(f"{p.kind}, {reference(p.external_id)}{dated}")
        html.append(f'<li><a href="{_html.escape(p.url)}">{label}</a></li>' if p.url else f"<li>{label}</li>")
    html.append("</ul>")
    sections = []
    agenda = m.latest(AGENDA)
    if agenda:
        sections.append((f"{AGENDA}, {reference(agenda.external_id)}", agenda))
    sections += [(f"{ADOPTED}, {reference(p.external_id)}", p) for p in m.latest_each(ADOPTED)]
    for heading, p in sections:
        body_txt, body_html = texts.get(p.id, (None, None))
        if not body_txt:
            continue
        txt += ["", heading + ":", body_txt]
        html.append(f"<h3>{_html.escape(heading)}</h3>{body_html or ''}")
    return "\n".join(txt), "<article>" + "".join(html) + "</article>"


def texts_needed(meetings: list) -> list:
    ids = []
    for m in meetings:
        agenda = m.latest(AGENDA)
        if agenda:
            ids.append(agenda.id)
        ids += [p.id for p in m.latest_each(ADOPTED)]
    return ids
