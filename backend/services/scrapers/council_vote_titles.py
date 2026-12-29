"""
A readable title, configuration and meeting date for a Council voting-result sheet (B188).

The sheet's own heading is the raw note: "Voting result - DIRECTIVE OF THE EUROPEAN PARLIAMENT
AND OF THE COUNCIL amending ... - Adoption of the legislative act - 4221st meeting of ...".
The card needs the act's name alone, in sentence case. The configuration and the date of the
meeting are read here too, for their own columns.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Optional

from sqlalchemy import text as _sql

_SPACE = re.compile(r"\s+")
_BULLETS = "•■·◦▪"
_DASHES = "\\-–—‒―‐‑"            # older sheets use the figure dash
_LEAD = re.compile(rf"^[\s{_BULLETS}{_DASHES}\"'>]*(?:voting result\b[\s{_BULLETS}{_DASHES}:]*)?", re.I)
# Where the act's name ends: what follows is what the Council did with it, or the meeting.
_END = re.compile(
    rf"(?:\s*[{_BULLETS}]\s*|\s+[{_DASHES}]\s*)(?:adoption|approval|non-approval)\b"
    rf"|[\s{_BULLETS}{_DASHES}]*\b\d{{3,4}}\s*(?:st|nd|rd|th)?\s+meeting of the\b"
    rf"|[\s{_BULLETS}{_DASHES}]*\boutcome of (?:the written procedure|voting)\b"
    rf"|\s*[{_BULLETS}]",
    re.I)
_FIRST_READING = re.compile(
    r"^position of the council at first reading with a view to the adoption of (?:an? )?", re.I)
_EP_AND_COUNCIL = re.compile(
    r"^(regulation|directive|decision) of the european parliament and of the counc ?il\b", re.I)
_COUNCIL_ACT = re.compile(r"^council (regulation|directive|decision)\b", re.I)
# An act number the PDF splits: "(EU) 20 17/625", "(EU) 2017/ 1132", "(EU) 2019 /818". Only after
# the words that introduce an act number, so no other space is ever taken out.
_CITED = r"((?:\((?:EU|EC|EEC|Euratom)\)|\bNo|\bDirectives?|\bRegulations?|\bDecisions?)\s+)"
_SPLIT_YEAR = re.compile(_CITED + r"(?=(?:19|20|1 9|2 0))(\d{1,3}) (\d{1,3})(?=\s?/\s?\d)")
_SPLIT_SLASH = re.compile(_CITED + r"((?:19|20)\d\d)(?: /|/ )(?=\d)")
_MONTHS = ("january february march april may june july august september october november december").split()
_MONTH = "|".join(_MONTHS)
# A day, or a range ("11-12 May", "7 and 8 December", "30 November and 1 December"): groups are the
# first day, its month when it has its own, and the month the date ends with.
_DATE = (rf"(\d{{1,2}})(?:\s+({_MONTH}))?(?:\s*(?:-|–|and|to)\s*\d{{1,2}})?"
         rf"\s+({_MONTH})\s+(\d{{4}})")
_MEETING_DATE = re.compile(rf"meeting of the COUNCIL[^0-9]{{0,200}}?{_DATE}", re.I)
_WRITTEN_DATE = re.compile(rf"written procedure completed on\s+{_DATE}", re.I)
# The configuration is in brackets and may itself hold brackets: "(... Energy Council (Transport))".
_MEETING = re.compile(
    r"(\d{3,4})\s*(?:st|nd|rd|th)?\s+meeting of the COUNCIL OF THE EUROPEAN UNION\s*"
    r"\(((?:[^()]|\([^()]*\))+)\)", re.I)


def _flat(text: str) -> str:
    return _SPACE.sub(" ", text or "").strip()


def _join_act_numbers(title: str) -> str:
    title = _SPLIT_YEAR.sub(lambda m: m.group(1) + m.group(2) + m.group(3)
                            if len(m.group(2) + m.group(3)) == 4 else m.group(0), title)
    return _SPLIT_SLASH.sub(r"\1\2/", title)


def note_act_title(text: str) -> Optional[str]:
    """The act's name from a sheet's page 1 text or from the register's heading for it."""
    flat = _flat(text)
    subject = re.search(r"\bSubject\s*:\s*(?=\W*voting result)", flat, re.I)
    if subject:
        flat = flat[subject.end():]
    elif re.search(r"General Secretariat|\bDelegations\b|\(OR\. ?\w\w\)", flat):
        return None                       # a whole page with no subject line found
    if "<" in flat:                       # page markup, not a heading
        return None
    flat = _LEAD.sub("", flat)
    end = _END.search(flat)
    if end:
        flat = flat[:end.start()]
    # A heading that runs on into the page's own fields is not an act's name.
    if re.search(r"Interinstitutional file\s*:|Subject matters\s*:", flat, re.I):
        return None
    flat = _FIRST_READING.sub("", flat)
    flat = re.sub(r"(?<=\w) -(?=\w)", "-", flat)          # "heavy -duty", as the PDF splits it
    flat = _join_act_numbers(flat)
    flat = flat.strip(f" -–—‒―‐‑{_BULLETS}.;:")
    if not flat:
        return None
    flat = _EP_AND_COUNCIL.sub(lambda m: m.group(1).capitalize(), flat)
    flat = _COUNCIL_ACT.sub(lambda m: f"Council {m.group(1).capitalize()}", flat)
    flat = re.sub(r"^(REGULATION|DIRECTIVE|DECISION)\b", lambda m: m.group(1).capitalize(), flat)
    if flat == flat.upper():
        flat = flat.capitalize()
    return flat[0].upper() + flat[1:]


_GENERIC = set("""the and for with from that this its their of on to in as by an a or not new
regulation regulations directive directives decision decisions amending amendment amendments
amend council european union parliament act proposal certain rules regards regard further
changes revision extension eu""".split())


def _stems(text: str) -> set:
    words = re.findall(r"[a-z0-9]+", text.lower().replace("pharmaceutical", "medicinal"))
    return {w[:5] for w in words if len(w) > 2 and w not in _GENERIC}


def names_the_same_act(short_title: str, note_title: str) -> bool:
    """Most of the short title's own words are in the note's title. Some tracker titles belong
    to another file (2025/0531(COD), chemicals, is held as a CO2 standards file)."""
    short = _stems(short_title)
    return bool(short) and len(short & _stems(note_title)) * 2 >= len(short)


_HAS_SUBJECT = re.compile(r"\bSubject\s*:\s*\W*voting result", re.I)


def note_of(body: str, heading: str) -> str:
    """Where to read the act's name: the sheet's text when it has its subject line (it is whole),
    else the register's heading, which is often cut short."""
    return body if _HAS_SUBJECT.search(body or "") else (heading or "")


def readable_title(note_text: str, carriage_title: Optional[str],
                   procedure_ref: Optional[str]) -> Optional[str]:
    """The tracker's short name of the act when it agrees with the note, else the note's own.

    A budget procedure holds several votes on different things: always the note's."""
    note = note_act_title(note_text)
    short = _flat(carriage_title or "")
    short = re.sub(r"^proposal (?:for an? )?", "", short, flags=re.I)
    short = re.sub(r"\s+proposal$", "", short, flags=re.I)
    short = short[:1].upper() + short[1:]
    if short and not (procedure_ref or "").endswith("(BUD)"):
        if not note or names_the_same_act(short, note):
            return short
    return note


# The tracker's title of each procedure file; the first by id where two rows share a file.
_SHORT_TITLES = """
    SELECT oeil_procedure_ref AS ref, title FROM legislative_carriages
     WHERE oeil_procedure_ref = ANY(:refs) ORDER BY id"""


def short_titles(db, refs) -> dict:
    refs = sorted({r for r in refs if r})
    found: dict = {}
    if refs:
        for row in db.execute(_sql(_SHORT_TITLES), {"refs": refs}).mappings():
            found.setdefault(row["ref"], row["title"])
    return found


_PREFIX = re.compile(r"^\W*voting result\W*", re.I)
_TAIL = re.compile(r"\s*\W?\s*(?:Adoption of the legislative act|\d{4}\w{0,2}\s+meeting of the Council).*$",
                   re.I | re.S)


def title_of(raw: str) -> str:
    """The register's heading without its prefix and tail, when no act name can be read."""
    cut = _TAIL.sub("", _PREFIX.sub("", _flat(raw))).strip(" -•·")
    return cut or _flat(raw)


def sheet_title(sheet_text: str, heading: str, short_title: Optional[str],
                procedure_ref: Optional[str]) -> str:
    """The one title of a voting sheet: the stored vote row (writer and repair) and the API."""
    return readable_title(note_of(sheet_text, heading), short_title, procedure_ref) or title_of(heading)


def meeting(text: str) -> tuple[Optional[str], Optional[str]]:
    """(meeting number, configuration as named on the sheet)."""
    m = _MEETING.search(_flat(text))
    return (m.group(1), _flat(m.group(2))) if m else (None, None)


def vote_day(text: str) -> Optional[date]:
    """The day of the meeting, or the day the written procedure ended.

    A meeting over two days gives its first: where the Council's press release could be checked
    (16921, 9144, 9149) the vote was on day one."""
    flat = _flat(text)
    m = _MEETING_DATE.search(flat) or _WRITTEN_DATE.search(flat)
    if not m:
        return None
    day, own_month, month, year = m.groups()
    try:
        return date(int(year), _MONTHS.index((own_month or month).lower()) + 1, int(day))
    except ValueError:
        return None
