"""
Council voting results from the voting-result sheets in the Council's public register (27 Dec 2026).

/council-voting-results read 20 rows filled once on 5 June 2026. The register papers Brubru collects
three times a day (institutional_publications, source consilium_register) include every voting-result
sheet, with its text. The vote of each Member State is a picture on page 2 of the sheet: it is read by
scripts/sync_council_votes.py into ep_roll_call_votes (level 'council') and joined here by the
sheet's document number. A sheet not read yet says so.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from services.scrapers import council_vote_titles as titles

from . import _council_meetings_from_register as reg

# Every sheet carries "Voting result" in its title and a VOTE code on its cover.
_SHEETS = """
    SELECT CAST(id AS text) AS id, external_id, url, title, html_content AS body, published_date,
           updated_at, created_at
      FROM institutional_publications
     WHERE source_slug = 'consilium_register' AND title ILIKE '%voting result%'
       AND html_content ~ 'VOTE [0-9]+'"""
_TALLIES = """
    SELECT vote_key, votes_for, votes_against, votes_abstention, country_breakdown, created_at,
           updated_at
      FROM ep_roll_call_votes WHERE level = 'council'"""

_SHORT_TITLES = """
    SELECT oeil_procedure_ref AS ref, title FROM legislative_carriages
     WHERE oeil_procedure_ref = ANY(:refs) ORDER BY id"""

_FILE = re.compile(r"Interinstitutional File\s*:\s*(\d{4}/\d{3,4})\s*\(\s*([A-Z]{2,4})\s*\)")


_CONFIGURATIONS = (("generalaffairs", "GAC"), ("foreignaffairs", "FAC"), ("economicandfinancial", "ECOFIN"),
                   ("justiceandhome", "JHA"), ("employment", "EPSCO"), ("competitiveness", "COMPET"),
                   ("transporttelecommunication", "TTE"), ("agricultureandfisheries", "AGRIFISH"),
                   ("environment", "ENVI"), ("education", "EYCS"))


# A sheet re-issued keeps its number and gains a revision (ST-1234-2026-REV-1): it replaces the earlier
# ones. A corrigendum (COR) amends a sheet without replacing it.
_VERSION = re.compile(r"^(?:council-)?(ST-\d+-\d{4})-(?:INIT|REV-(\d+))$")


def superseded(keys) -> dict:
    """{earlier version: latest version} among sheet ids or vote keys."""
    versions: dict = {}
    for key in keys:
        m = _VERSION.match(key or "")
        if m:
            versions.setdefault(m.group(1), []).append((int(m.group(2) or 0), key))
    return {key: max(v)[1] for v in versions.values() for _, key in v if key != max(v)[1]}


@dataclass
class Sheet:
    id: str
    reference: str
    url: str
    title: str
    body_txt: str
    body_html: str
    procedure: Optional[str]
    configuration: Optional[str]
    day: Optional[date]
    meeting_day: Optional[date]
    created: Optional[datetime]
    updated: Optional[datetime]
    votes_for: Optional[int] = None
    votes_against: Optional[int] = None
    votes_abstention: Optional[int] = None
    country_votes: Optional[dict] = None
    tally_confidence: Optional[str] = None
    superseded_by: Optional[str] = None


def configuration_code(body: str) -> Optional[str]:
    """The configuration of the meeting named on the sheet, as the other Council routes code it.

    The PDF text splits words at random ("Foreign Affa irs", "UNI ON"), so only the letters count."""
    m = re.search(r"m\s*e\s*e\s*t\s*i\s*n\s*g\s+of\s+the\s+COUNCIL(.{0,160})", body or "", re.I | re.S)
    if not m:
        return None
    letters = re.sub(r"[^a-z]", "", m.group(1).lower())
    letters = re.sub(r"^(?:oftheeuropeanunion|oftheeu)", "", letters)
    return next((code for start, code in _CONFIGURATIONS if letters.startswith(start)), None)


def sheet_from(row: dict, tally: Optional[dict], short_titles: Optional[dict] = None) -> Sheet:
    body = " ".join((row["body"] or "").split())
    ref = _FILE.search(body)
    procedure = f"{ref.group(1)}({ref.group(2)})" if ref else None
    published = row["published_date"].date() if row["published_date"] else None
    # The same cleaner as the stored vote row (B188), so the API and the MEUB card agree.
    title = titles.readable_title(titles.note_of(body, row["title"]), (short_titles or {}).get(procedure),
                                  procedure) or " ".join((row["title"] or "").split())
    parts, extra = [body] if body else [row["title"]], []
    s = Sheet(id=row["id"], reference=reg.reference(row["external_id"]), url=row["url"],
              title=title, body_txt="", body_html="",
              procedure=procedure, meeting_day=titles.vote_day(body, published),
              configuration=configuration_code(body),
              day=published,
              created=row["created_at"], updated=row["updated_at"] or row["created_at"])
    breakdown = (tally or {}).get("country_breakdown") or {}
    votes = breakdown.get("votes") or {}
    # The item changes when its tally does: read, read again, or withdrawn (updated_at, set by the
    # table's trigger). Dated by created_at alone, a corrected vote never reached updated_from.
    stamp = (tally or {}).get("updated_at") or (tally or {}).get("created_at")
    if stamp and (s.updated is None or stamp > s.updated):
        s.updated = stamp
    if tally and votes:
        s.votes_for, s.votes_against = tally["votes_for"], tally["votes_against"]
        s.votes_abstention, s.country_votes = tally["votes_abstention"], votes
        s.tally_confidence = breakdown.get("confidence")
        choices = [("for", "in favour"), ("against", "against"), ("abstain", "abstained")]
        if "not_participating" in votes.values():
            choices.append(("not_participating", "not participating"))
        by_choice = {c: sorted(k for k, v in votes.items() if v == c) for c, _ in choices}
        extra = [f"Votes by Member State (read by machine from the picture on the sheet, confidence "
                 f"{s.tally_confidence or 'not stated'}; check against the PDF): "
                 + "; ".join(f"{label}: {len(by_choice[c])} ({', '.join(by_choice[c]) or 'none'})"
                             for c, label in choices)]
    elif breakdown.get("review"):
        s.tally_confidence = "low"
        extra = ["Votes by Member State: not given. The machine reading did not match the totals printed "
                 "on the sheet; see page 2 of the PDF."]
    else:
        extra = ["Votes by Member State: not read yet; they are a picture on page 2 of the PDF."]
    s.body_txt = "\n\n".join(parts + extra)
    s.body_html = "".join(f"<p>{html.escape(p)}</p>" for p in parts + extra)
    return s


def load(db: Session) -> list[Sheet]:
    """Every voting-result sheet held, newest first (234 on 27 Dec 2026, about 1 KB each)."""
    tallies = {r["vote_key"]: dict(r) for r in db.execute(text(_TALLIES)).mappings()}
    rows = [dict(r) for r in db.execute(text(_SHEETS)).mappings()]
    found = (_FILE.search(" ".join((r["body"] or "").split())) for r in rows)
    refs = sorted({f"{m.group(1)}({m.group(2)})" for m in found if m})
    short_titles: dict = {}
    if refs:
        for r in db.execute(text(_SHORT_TITLES), {"refs": refs}).mappings():
            short_titles.setdefault(r["ref"], r["title"])
    by_key = {r["external_id"]: sheet_from(r, tallies.get(f"council-{r['external_id']}"), short_titles)
              for r in rows}
    for old, new in superseded(by_key).items():
        by_key[old].superseded_by = by_key[new].id
        # The item changed when its revision arrived.
        by_key[old].updated = max(filter(None, (by_key[old].updated, by_key[new].created)), default=None)
    sheets = list(by_key.values())
    sheets.sort(key=lambda s: (s.day or date.min, s.reference), reverse=True)
    return sheets
