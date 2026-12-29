"""When a file is likely to conclude, from the stage OEIL shows and how long finished files took (B214).

Until 29 December 2026 the forecast was a count of days that fell back to 0 whenever Brubru had no
figure, so every file was forecast for the current quarter. Here the stage is the furthest OEIL key
event the file has reached, and the figure is measured: among finished files of the same procedure
type, the days from that event to the end, keeping only those that took longer than this file has
already waited. No sample, no date.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

# The stages in order. The end of a file (signature, publication) is not a stage to forecast from.
PROPOSAL, REFERRAL, COMMITTEE, NEGOTIATION, AGREEMENT, PARLIAMENT, COUNCIL = range(7)
STAGE_KEYS = ("proposal", "referral", "committee_report", "negotiations", "agreement", "parliament_vote",
              "council_adoption")
_STAGE_WORDS = ("the proposal was published", "it was referred to committee", "the committee adopted its report",
                "negotiations with the Council were opened", "the agreed text was approved in committee",
                "Parliament voted", "the Council adopted the act")
# Own-initiative files and resolutions end with Parliament's vote.
_PARLIAMENT_ENDS = ("INI", "INL", "RSP")
MIN_SAMPLE = 10         # fewer finished files than this is no measurement
MIN_STILL_LONGER = 5    # nor is it when almost none of them waited as long as this one has


def procedure_type(ref: Optional[str]) -> str:
    found = re.search(r"\(([A-Z]{3})\)", ref or "")
    return found.group(1) if found else ""


def _day(value: Any) -> Optional[date]:
    try:
        return datetime.fromisoformat(str(value)[:10]).date()
    except ValueError:
        return None


def _stage_of(event: str) -> Optional[int]:
    if event.startswith("Rejection") or "rejected by" in event or event.startswith("Request for"):
        return None
    if event == "Legislative proposal published":
        return PROPOSAL
    if event.startswith("Committee referral announced"):
        return REFERRAL
    if event.startswith(("Vote in committee", "Committee report tabled", "Budgetary report tabled")):
        return COMMITTEE
    if event.startswith("Approval in committee of the text agreed"):
        return AGREEMENT
    if "interinstitutional negotiation" in event.lower() and event.startswith(("Committee decision", "Interinstitutional")):
        return NEGOTIATION
    if event.startswith("Decision by Parliament"):
        return PARLIAMENT
    if event.startswith(("Act adopted by Council", "Act approved by Council")):
        return COUNCIL
    return None


@dataclass
class History:
    stages: Dict[int, date]              # stage -> the date it was last reached
    concluded: Optional[date] = None     # signed or published (own-initiative: Parliament's vote)
    withdrawn: bool = False


def history(ref: Optional[str], events: Optional[Iterable[dict]]) -> History:
    stages: Dict[int, date] = {}
    ends: List[date] = []
    withdrawn = False
    for item in events or []:
        name, when = item.get("event_type") or "", _day(item.get("date"))
        if name.startswith("Proposal withdrawn"):
            withdrawn = True
        if when is None:
            continue
        if name.startswith(("Final act signed", "Final act published")):
            ends.append(when)
        stage = _stage_of(name)
        if stage is not None:
            stages[stage] = max(when, stages.get(stage, when))
    concluded = min(ends) if ends else None
    if concluded is None and procedure_type(ref) in _PARLIAMENT_ENDS:
        concluded = stages.get(PARLIAMENT)
    return History(stages=stages, concluded=concluded, withdrawn=withdrawn)


Reference = Dict[Tuple[str, int], List[int]]


def build_reference(files: Iterable[Tuple[str, Optional[Iterable[dict]]]]) -> Reference:
    """(procedure type, stage) -> the days finished files took from that stage to their end."""
    days: Reference = {}
    for ref, events in files:
        found = history(ref, events)
        if found.concluded is None:
            continue
        for stage, when in found.stages.items():
            gap = (found.concluded - when).days
            if gap > 0:
                days.setdefault((procedure_type(ref), stage), []).append(gap)
    for values in days.values():
        values.sort()
    return days


def quarter_of(day: date) -> str:
    return f"Q{(day.month - 1) // 3 + 1} {day.year}"


def _next_quarter_start(day: date) -> date:
    month = (day.month - 1) // 3 * 3 + 4
    return date(day.year + (month > 12), (month - 1) % 12 + 1, 1)


def _at(values: List[int], share: float) -> int:
    return values[min(len(values) - 1, int(len(values) * share))]


@dataclass
class Forecast:
    stage: str                          # a STAGE_KEYS value, concluded, withdrawn or unknown
    stage_date: Optional[date]
    basis: str
    days_remaining: Optional[int] = None
    lower_days: Optional[int] = None
    upper_days: Optional[int] = None
    expected_quarter: Optional[str] = None
    sample_size: int = 0
    confidence: float = 0.0


def forecast(ref: str, status: str, events: Optional[Iterable[dict]], forecasts: Optional[Iterable[dict]],
             reference: Reference, today: date) -> Forecast:
    found = history(ref, events)
    status = (status or "").lower()
    if found.withdrawn or status == "withdrawn":
        return Forecast("withdrawn", None, "Withdrawn: there is nothing left to forecast.", confidence=0.95)
    if found.concluded is not None or status in ("adopted", "completed"):
        when = f" on {found.concluded.isoformat()}" if found.concluded else ""
        return Forecast("concluded", found.concluded, f"Already concluded{when}.", confidence=0.95)
    if not found.stages:
        return Forecast("unknown", None, "OEIL shows no dated step yet, so no date is forecast.")

    stage = max(found.stages)
    since = found.stages[stage]
    waited = max(0, (today - since).days)
    kind = procedure_type(ref)
    took = reference.get((kind, stage), [])
    said = f"On {since.isoformat()} {_STAGE_WORDS[stage]}"
    if len(took) < MIN_SAMPLE:
        return Forecast(STAGE_KEYS[stage], since, f"{said}. Too few finished {kind or 'such'} files passed this "
                        "step to measure what usually follows, so no date is forecast.", sample_size=len(took))
    longer = [d - waited for d in took if d > waited]
    if len(longer) < MIN_STILL_LONGER:
        return Forecast(STAGE_KEYS[stage], since, f"{said}, {waited} days ago: longer than almost all of the "
                        f"{len(took)} finished {kind} files waited, so no date is forecast.", sample_size=len(took))

    middle, low, high = _at(longer, 0.5), _at(longer, 0.25), _at(longer, 0.75)
    target = today + timedelta(days=middle)
    basis = (f"{said}, {waited} days ago. Of {len(took)} finished {kind} files, the {len(longer)} that took longer "
             f"from this step needed a median {middle} more days.")

    # A plenary date OEIL has set: the file cannot end before it and what usually follows it.
    scheduled = min((d for d in (_day(f.get("date")) for f in forecasts or []
                                 if "plenary" in (f.get("event_type") or "").lower()) if d and d >= today),
                    default=None)
    if scheduled and stage < PARLIAMENT:
        after = reference.get((kind, PARLIAMENT), [])
        earliest = scheduled + timedelta(days=_at(after, 0.5) if len(after) >= MIN_SAMPLE else 0)
        target = max(target, earliest)
        basis += f" OEIL gives {scheduled.isoformat()} as the indicative plenary date."

    # Never the running quarter unless a deal exists or the final vote is set within it.
    if stage < AGREEMENT and not (scheduled and quarter_of(scheduled) == quarter_of(today)):
        target = max(target, _next_quarter_start(today))
    remaining = (target - today).days
    return Forecast(STAGE_KEYS[stage], since, basis, days_remaining=remaining, lower_days=min(low, remaining),
                    upper_days=max(high, remaining), expected_quarter=quarter_of(target), sample_size=len(took),
                    confidence=round(min(0.7, 0.3 + len(longer) / 400), 2))


# What became of finished files: (procedure type, stage) -> (adopted, withdrawn) among those that reached it.
Ends = Dict[Tuple[str, int], Tuple[int, int]]
MIN_OUTCOME = 20        # fewer finished files than this: the class is shown, never a percentage
OUTCOME_VERSION = "finished-files-1"
_NOT_COUNTED = ("Files still open are not counted, and Brubru holds no marker for lapsed files, so lapsed "
                "is not counted separately.")


def build_outcomes(files: Iterable[Tuple[str, str, Optional[Iterable[dict]]]]) -> Ends:
    """Counted over (reference, carriage status, events), one entry a procedure."""
    ends: Ends = {}
    for ref, status, events in files:
        found = history(ref, events)
        withdrawn = found.withdrawn or (status or "").lower() == "withdrawn"
        if not withdrawn and found.concluded is None:
            continue
        for stage in found.stages:
            adopted, gone = ends.get((procedure_type(ref), stage), (0, 0))
            ends[(procedure_type(ref), stage)] = (adopted + (not withdrawn), gone + withdrawn)
    return ends


@dataclass
class Outlook:
    outcome: Optional[str]              # adopted, withdrawn or concluded; None when nothing can be said
    stage: str                          # as Forecast.stage
    basis: str
    adopted: int = 0                    # the finished files the shares are counted from
    withdrawn: int = 0
    share: Optional[float] = None       # of the named outcome; only from MIN_OUTCOME files up
    observed: bool = False              # the file has ended: a fact, not an estimate

    @property
    def sample_size(self) -> int:
        return self.adopted + self.withdrawn


def outlook(ref: str, status: str, events: Optional[Iterable[dict]], ends: Ends) -> Outlook:
    found = history(ref, events)
    status = (status or "").lower()
    if found.withdrawn or status == "withdrawn":
        return Outlook("withdrawn", "withdrawn", "The proposal was withdrawn.", observed=True)
    if found.concluded is not None or status == "adopted":
        when = f" on {found.concluded.isoformat()}" if found.concluded else ""
        return Outlook("adopted", "concluded", f"Already adopted{when}.", observed=True)
    if status == "completed":
        return Outlook("concluded", "concluded", "The file is marked completed.", observed=True)
    if not found.stages:
        return Outlook(None, "unknown", "OEIL shows no dated step yet, so there is nothing to count from.")

    stage = max(found.stages)
    kind = procedure_type(ref)
    adopted, withdrawn = ends.get((kind, stage), (0, 0))
    total = adopted + withdrawn
    said = f"On {found.stages[stage].isoformat()} {_STAGE_WORDS[stage]}"
    if not total:
        return Outlook(None, STAGE_KEYS[stage], f"{said}. Brubru holds no finished {kind or 'such'} file that "
                       "reached this step.")
    name, count = ("adopted", adopted) if adopted >= withdrawn else ("withdrawn", withdrawn)
    counted = (f"{said}. Of {total} finished {kind} files Brubru holds that reached this step, {adopted} "
               f"were adopted and {withdrawn} withdrawn.")
    if total < MIN_OUTCOME:
        return Outlook(name, STAGE_KEYS[stage], f"{counted} Too few for a percentage. {_NOT_COUNTED}",
                       adopted, withdrawn)
    return Outlook(name, STAGE_KEYS[stage], f"{counted} {_NOT_COUNTED}", adopted, withdrawn, count / total)


_cache: Tuple[Optional[datetime], Reference, Ends] = (None, {}, {})


MODEL_VERSION = "stage-durations-1"


def _held(db, procedure_ref: str):
    """(carriage, durations, ends), or None when Brubru holds no such procedure. Both references are
    measured from every carriage with OEIL key events and kept for six hours."""
    global _cache
    from models.legislative_train import LegislativeCarriage as C

    carriage = db.query(C.current_status, C.oeil_key_events, C.oeil_forecasts).filter(
        C.oeil_procedure_ref == procedure_ref).order_by(C.oeil_key_events.is_(None)).first()
    if carriage is None:
        return None
    built, reference, ends = _cache
    if built is None or datetime.utcnow() - built > timedelta(hours=6):
        rows = db.query(C.oeil_procedure_ref, C.current_status, C.oeil_key_events).filter(
            C.oeil_key_events.isnot(None)).all()
        files = {ref: (str(getattr(status, "value", status)), events) for ref, status, events in rows if ref}
        reference = build_reference((ref, events) for ref, (_, events) in files.items())   # one entry a procedure
        ends = build_outcomes((ref, status, events) for ref, (status, events) in files.items())
        _cache = (datetime.utcnow(), reference, ends)
    return carriage, reference, ends


def forecast_for(db, procedure_ref: str, today: Optional[date] = None) -> Optional[Tuple[str, Forecast]]:
    """(the carriage's status, its forecast), or None when Brubru holds no such procedure."""
    held = _held(db, procedure_ref)
    if held is None:
        return None
    carriage, reference, _ = held
    status = str(getattr(carriage.current_status, "value", carriage.current_status))
    return status, forecast(procedure_ref, status, carriage.oeil_key_events, carriage.oeil_forecasts,
                            reference, today or date.today())


def outlook_for(db, procedure_ref: str) -> Optional[Tuple[str, Outlook]]:
    """(the carriage's status, what became of files like it), or None when Brubru holds no such procedure."""
    held = _held(db, procedure_ref)
    if held is None:
        return None
    carriage, _, ends = held
    status = str(getattr(carriage.current_status, "value", carriage.current_status))
    return status, outlook(procedure_ref, status, carriage.oeil_key_events, ends)
