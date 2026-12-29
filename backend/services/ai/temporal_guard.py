"""
What today's date and the status enums mean, before they reach the model (B217, 29 December 2026).

Asked for the next plenary, the chat answered "23-26 November 2026": a source written before that
week said "will be", and the model repeated it as the future. It also printed the raw status value
"close_to_adoption". Pure functions, applied by context_builder to the assembled context.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from typing import Iterable, List, Optional

PAST_NOTE = " [date already past]"

# The meaning in oeil_procedure_parser.infer_carriage_status: a committee vote or a Parliament
# decision. It says nothing about a provisional agreement (2025/0543: talks authorised only).
STATUS_LABELS = {
    "close_to_adoption": ("advanced stage, not yet adopted (a committee has voted or Parliament has "
                          "taken a decision; this does not mean a provisional agreement)"),
    "legislative_initiative": "legislative initiative (Parliament asks the Commission for a proposal)",
}
_STATUS = re.compile(r"(?<![/=\w-])(" + "|".join(STATUS_LABELS) + r")(?![\w-])", re.IGNORECASE)

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_MONTHS["sept"] = 9
_MON = "(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_SPAN = r"\d{1,2}(?:st|nd|rd|th)?(?:\s*(?:-|–|to|and)\s*\d{1,2}(?:st|nd|rd|th)?)?"
_DATE = re.compile(
    rf"(?<![\w/=-])(?:(?P<iso>20\d\d-\d\d-\d\d)"
    rf"|(?P<d1>{_SPAN})\s+(?P<m1>{_MON})\s+(?P<y1>20\d\d)"
    rf"|(?P<m2>{_MON})\s+(?P<d2>{_SPAN}),?\s+(?P<y2>20\d\d)"
    rf"|(?P<m3>{_MON})\s+(?P<y3>20\d\d))(?![\w/-])",
    re.IGNORECASE)

# Words that present a date as still to come.
_AHEAD = re.compile(
    r"\b(upcoming|expected|scheduled|planned|foreseen|forthcoming|awaited|will|due (?:to|in|on|for|by)|"
    r"set to|to be (?:voted|announced|adopted|held|presented|published|debated|confirmed)|"
    r"next (?:plenary|session|sitting|step|steps|meeting|vote|week|month|stage|council|summit))\b",
    re.IGNORECASE)


def _last_day(match: "re.Match[str]") -> Optional[date]:
    """The last day a written date covers; None when it is not a date."""
    try:
        if match.group("iso"):
            return date.fromisoformat(match.group("iso"))
        month = _MONTHS[(match.group("m1") or match.group("m2") or match.group("m3")).rstrip(".").lower()]
        year = int(match.group("y1") or match.group("y2") or match.group("y3"))
        days = match.group("d1") or match.group("d2")
        day = int(re.findall(r"\d{1,2}", days)[-1]) if days else calendar.monthrange(year, month)[1]
        return date(year, month, day)
    except (ValueError, KeyError):
        return None


def _mark(text: str, today: date) -> str:
    def add(match):
        last = _last_day(match)
        if last is None or last >= today or text.startswith(PAST_NOTE, match.end()):
            return match.group(0)
        return match.group(0) + PAST_NOTE

    return _DATE.sub(add, text)


def mark_passed_dates(text: str, today: date, whole: bool = False) -> str:
    """A note after every past date presented as still to come. Nothing is removed: the same
    sentence often holds what was decided, and dropping it would leave the model to fill the gap.

    `whole`: the text is one web snippet, where "Upcoming" heads a list of dated lines, so one
    forward-looking word anywhere marks every past date in it."""
    if not text:
        return text
    if whole:
        return _mark(text, today) if _AHEAD.search(text) else text
    out: List[str] = []
    for line in text.split("\n"):
        if line.startswith("USER QUERY"):
            out.append(line)
            continue
        parts = re.split(r"((?<=[.!?;])\s+)", line)
        out.append("".join(_mark(p, today) if _AHEAD.search(p) else p for p in parts))
    return "\n".join(out)


def humanise_statuses(text: str) -> str:
    return _STATUS.sub(lambda m: STATUS_LABELS[m.group(1).lower()], text or "")


_PLENARY = re.compile(
    r"plen(?:ary|aries|ari\b|aria|ària|ario|aire|um|o\b)|pl[ée]ni[èe]re|\bple\b|"
    r"\bstrasbourg\b|\bestrasburg|\bstraatsburg|\bstrasburgo|"
    r"(?:parliament|parlament\w*|parlement|\bep\b)\W+(?:\w+\W+){0,3}?(?:session|sitting|sessi[oó]|sesi[oó]n|s[ée]ance|sessione|zitting)|"
    r"(?:session|sitting|sessi[oó]|sesi[oó]n|s[ée]ance|sessione|zitting)\W+(?:\w+\W+){0,3}?(?:parliament|parlament\w*|parlement)",
    re.IGNORECASE)
_COMING = re.compile(
    r"\b(next|upcoming|when|coming|following|pr[oòó]xim\w*|proper\w*|quan|seg[üu]ent|cu[aá]ndo|siguiente|"
    r"prochaine?s?|quand|prossim\w*|quando|volgende|wanneer)\b", re.IGNORECASE)


def asks_for_next_sittings(query: str) -> bool:
    return bool(query and _PLENARY.search(query) and _COMING.search(query))


def _span(first: date, last: date) -> str:
    if first == last:
        return f"{first.day} {first:%B %Y}"
    if (first.month, first.year) == (last.month, last.year):
        return f"{first.day}-{last.day} {first:%B %Y}"
    return f"{first.day} {first:%B %Y} to {last.day} {last:%B %Y}"


def next_sittings_block(days: Iterable[date], today: date, sessions: int = 4) -> str:
    """The block that answers "when is the next plenary", from the calendar's sitting days."""
    runs: List[List[date]] = []
    for day in sorted(set(d for d in days if d >= today)):
        if runs and day - runs[-1][-1] == timedelta(days=1):
            runs[-1].append(day)
        else:
            runs.append([day])
    head = (f"=== NEXT EUROPEAN PARLIAMENT PLENARY SITTINGS (Brubru calendar) ===\n"
            f"Today is {today.day} {today:%B %Y}.\n")
    if not runs:
        return head + ("The calendar holds no sitting from today. Do not state a plenary date; "
                       "say it is not on file.\n")
    lines = [f"- {'NEXT: ' if i == 0 else ''}{_span(r[0], r[-1])}" for i, r in enumerate(runs[:sessions])]
    return head + "\n".join(lines) + (
        "\nAnswer any question about the next plenary from this list only. A plenary date elsewhere in "
        "the sources that is before today has passed: never present it as upcoming.\n"
        "Source: https://www.europarl.europa.eu/plenary/en/agendas.html\n")
