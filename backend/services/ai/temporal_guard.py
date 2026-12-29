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
from typing import Iterable, List, Optional, Tuple

PAST_NOTE = " [date already past]"

# The meaning in oeil_procedure_parser.infer_carriage_status (B224): a tabled committee report on
# Parliament's own texts; on legislation an agreed text approved in committee or a Parliament
# decision not referred back. It does not by itself prove a provisional agreement.
STATUS_LABELS = {
    "close_to_adoption": ("advanced stage, not yet adopted (a committee report awaits the plenary vote, "
                          "Parliament has taken its position, or a committee has approved an agreed text; "
                          "this status alone does not mean a provisional agreement)"),
    "legislative_initiative": "legislative initiative (Parliament asks the Commission for a proposal)",
}
_STATUS = re.compile(r"(?<![/=\w-])(" + "|".join(STATUS_LABELS) + r")(?![\w-])", re.IGNORECASE)

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
# French, Dutch, Spanish, Catalan and Italian month names, accented and not.
for _names in (
    "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
    "januari februari maart april mei juni juli augustus september oktober november december",
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre",
    "gener febrer març abril maig juny juliol agost setembre octubre novembre desembre",
    "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre",
):
    _MONTHS.update({m: i for i, m in enumerate(_names.split(), 1)})
_MONTHS.update({"fevrier": 2, "aout": 8, "decembre": 12, "marc": 3, "setiembre": 9})
_FULL = "|".join(sorted(_MONTHS, key=len, reverse=True))          # full names: enough without a year
_ABBR = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
_ABBR["sept"] = 9
_MONTHS.update(_ABBR)
_MON = "(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b\.?"
_DAY = r"\d{1,2}(?:st|nd|rd|th|er|º)?"
_SPAN = _DAY + r"(?:\s*(?:-|–|to|and|au|al|a|à|tot|t/m|i|y|e|et|en)\s*" + _DAY + ")?"
_OF = r"(?:(?:de|del|di|of)\s+|d['’]\s*)?"                        # "23 de novembre de 2026"
_DATE = re.compile(
    rf"(?<![\w/=.-])(?:(?P<iso>20\d\d-\d\d-\d\d)"
    rf"|(?P<d1>{_SPAN})\s+{_OF}(?P<m1>{_MON})\s+{_OF}(?P<y1>20\d\d)"
    rf"|(?P<m2>{_MON})\s+(?P<d2>{_SPAN}),?\s+(?P<y2>20\d\d)"
    rf"|(?P<m3>{_MON})\s+{_OF}(?P<y3>20\d\d)"
    rf"|(?P<d4>{_SPAN})\s+{_OF}(?P<m4>(?!(?-i:may|march)\b)(?:{_FULL})\b)"
    rf"|(?P<m5>(?-i:January|February|March|April|June|July|August|September|October|November|December))"
    rf"\s+(?P<d5>{_SPAN}))(?![\w/-])",
    re.IGNORECASE)

# Words that present a date as still to come, in the six languages Brubru answers in.
_AHEAD = re.compile(
    r"\b(?:"
    # English
    r"upcoming|expected|scheduled|planned|foreseen|forthcoming|awaited|will|due (?:to|in|on|for|by)|set to|"
    r"to be (?:voted|announced|adopted|held|presented|published|debated|confirmed)|"
    r"next (?:plenary|session|sitting|step|steps|meeting|vote|week|month|stage|council|summit)|"
    # French
    r"prochaine?s?|pr[ée]vue?s?|attendue?s?|[àa] venir|aura lieu|auront lieu|sera|seront|devrait|devraient|"
    # Dutch
    r"verwachte?|gepland[e]?|voorzien[e]?|aanstaande|komende|volgende|zal|zullen|"
    # Spanish
    r"pr[oó]xim[oa]s?|previst[oa]s?|prev[ée]n?|esperad[oa]s?|se espera|programad[oa]s?|tendr[áa] lugar|"
    r"ser[áa]n?|se votar[áa]|"
    # Catalan
    r"pr[òo]xim[s]?|pr[òo]xima|pr[òo]ximes|previst[es]*|previstes|preveu|s['’]espera|esperada|esperat|"
    r"vinent|propvinent|tindr[àa] lloc|es votar[àa]|"
    # Italian
    r"prossim[oaie]|attes[oaie]|si attende|in programma|si terr[àa]|sar[àa]|saranno|si voter[àa]|prevede"
    r")\b",
    re.IGNORECASE)


def _month(match: "re.Match[str]") -> Optional[int]:
    name = next((match.group(g) for g in ("m1", "m2", "m3", "m4", "m5") if match.group(g)), None)
    return _MONTHS.get(name.rstrip(".").lower()) if name else None


def _written_year(match: "re.Match[str]") -> Optional[int]:
    if match.group("iso"):
        return int(match.group("iso")[:4])
    year = match.group("y1") or match.group("y2") or match.group("y3")
    return int(year) if year else None


def _context_year(context: str, month: int) -> Optional[int]:
    """The year of a date written without one: that of the dates beside it, when they all agree and
    none falls in a later month (after "December 2026", "18 January" is the following year's)."""
    dated = [m for m in _DATE.finditer(context) if _written_year(m)]
    if len({_written_year(m) for m in dated}) != 1:
        return None
    latest = max(int(m.group("iso")[5:7]) if m.group("iso") else _month(m) for m in dated)
    return _written_year(dated[0]) if month >= latest else None


def _last_day(match: "re.Match[str]", contexts: Iterable[str] = ()) -> Optional[date]:
    """The last day a written date covers; None when it is not a date or its year is unknown."""
    try:
        if match.group("iso"):
            return date.fromisoformat(match.group("iso"))
        month = _month(match)
        year = _written_year(match)
        if year is None:
            year = next((y for y in (_context_year(c, month) for c in contexts) if y), None)
            if year is None:
                return None
        days = next((match.group(g) for g in ("d1", "d2", "d4", "d5") if match.group(g)), None)
        day = int(re.findall(r"\d{1,2}", days)[-1]) if days else calendar.monthrange(year, month)[1]
        return date(year, month, day)
    except (ValueError, KeyError, TypeError):
        return None


def _passed(part: str, line: str, today: date):
    """The dates of a sentence that have passed: (match, last day)."""
    for match in _DATE.finditer(part):
        last = _last_day(match, (part, line))
        if last is not None and last < today:
            yield match, last


def _sentences(text: str, whole: bool):
    """(sentence or separator, its line, whether it presents dates as still to come), in order."""
    ahead_anywhere = whole and bool(_AHEAD.search(text))
    for number, line in enumerate(text.split("\n")):
        if number:
            yield "\n", "", False
        query = not whole and line.startswith("USER QUERY")
        for part in re.split(r"((?<=;)\s+|(?<=[.!?])\s+(?=[^a-z]))", line):
            yield part, line, not query and (ahead_anywhere if whole else bool(_AHEAD.search(part)))


def mark_passed_dates(text: str, today: date, whole: bool = False) -> str:
    """A note after every past date presented as still to come. Nothing is removed: the same
    sentence often holds what was decided, and dropping it would leave the model to fill the gap.

    `whole`: the text is one web snippet, where "Upcoming" heads a list of dated lines, so one
    forward-looking word anywhere marks every past date in it."""
    if not text:
        return text
    out: List[str] = []
    for part, line, ahead in _sentences(text, whole):
        if ahead:
            for match, _ in reversed(list(_passed(part, line, today))):
                if not part.startswith(PAST_NOTE, match.end()):
                    part = part[:match.end()] + PAST_NOTE + part[match.end():]
        out.append(part)
    return "".join(out)


def passed_dates(text: str, today: date) -> List[Tuple[str, date]]:
    """(sentence, last day) for every past date the text presents as still to come."""
    return [(part.strip(), last) for part, line, ahead in _sentences(text or "", False) if ahead
            for _, last in _passed(part, line, today)]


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
