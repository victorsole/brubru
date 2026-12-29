"""When a file is likely to conclude, from the stage OEIL shows and how long finished files took (B214).

Until 29 December 2026 the forecast was a count of days that fell back to 0 whenever Brubru had no
figure, so every file was forecast for the current quarter. Here the stage is the furthest OEIL key
event the file has reached, and the figure is measured: among finished files of the same procedure
type, the days from that event to the end, keeping only those that took longer than this file has
already waited. No sample, no date.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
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
# Carriage statuses after which nothing is left to forecast.
FINISHED_STATUSES = ("adopted", "completed", "withdrawn", "rejected")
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
    withdrawn_on: Optional[date] = None


def history(ref: Optional[str], events: Optional[Iterable[dict]]) -> History:
    stages: Dict[int, date] = {}
    ends: List[date] = []
    withdrawn, withdrawn_on = False, None
    events = list(events or [])
    # A Parliament vote with the matter sent back to committee the same day is not the final vote: it opens
    # the negotiations, or returns the text for another look.
    sent_back = {_day(e.get("date")): "negotiations" in (e.get("event_type") or "")
                 for e in events if (e.get("event_type") or "").startswith("Matter referred back")}
    for item in events:
        name, when = item.get("event_type") or "", _day(item.get("date"))
        if name.startswith("Proposal withdrawn"):
            withdrawn, withdrawn_on = True, when
        if when is None:
            continue
        if name.startswith(("Final act signed", "Final act published")):
            ends.append(when)
        stage = _stage_of(name)
        if stage == PARLIAMENT and when in sent_back:
            stage = NEGOTIATION if sent_back[when] else None
        if stage is not None:
            stages[stage] = max(when, stages.get(stage, when))
    concluded = min(ends) if ends else None
    if concluded is None and procedure_type(ref) in _PARLIAMENT_ENDS:
        concluded = stages.get(PARLIAMENT)
    return History(stages=stages, concluded=concluded, withdrawn=withdrawn, withdrawn_on=withdrawn_on)


def rejected_on(events: Optional[Iterable[dict]]) -> Optional[date]:
    """The day a rejected file ended, if OEIL shows it. That a file was rejected comes from its status: the
    events of a rejected own-initiative file look like those of an adopted one. A committee refusing to open
    negotiations is also a "Rejection" and is not the end."""
    days = [_day(e.get("date")) for e in events or []
            if (e.get("event_type") or "") == "Rejection"
            or (e.get("event_type") or "").startswith(("Rejection by Parliament", "Decision by Parliament"))]
    return max((d for d in days if d), default=None)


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
    stage: str                          # a STAGE_KEYS value, concluded, withdrawn, rejected or unknown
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
    events = list(events or [])
    found = history(ref, events)
    status = (status or "").lower()
    if found.withdrawn or status == "withdrawn":
        return Forecast("withdrawn", None, "Withdrawn: there is nothing left to forecast.", confidence=0.95)
    if status == "rejected":                          # before concluded: Parliament's vote ended it
        ended = rejected_on(events)
        when = f" on {ended.isoformat()}" if ended else ""
        return Forecast("rejected", ended, f"Rejected{when}: there is nothing left to forecast.", confidence=0.95)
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


# What became of files that reached a step: (procedure type, stage) -> how many days the adopted and the
# withdrawn ones took from it, and since when the files still at that step have been there. Counts only: a share
# of finished files leaves out the open and dormant ones, so it reads as a risk measure it is not.
@dataclass
class Fate:
    adopted: List[int] = field(default_factory=list)
    withdrawn: List[int] = field(default_factory=list)
    rejected: List[int] = field(default_factory=list)
    open_since: List[date] = field(default_factory=list)


Fates = Dict[Tuple[str, int], Fate]
OUTCOME_VERSION = "counts-3"
_NOT_COUNTED = "Brubru holds no marker for lapsed files."


def build_fates(files: Iterable[Tuple[str, str, Optional[Iterable[dict]]]]) -> Fates:
    """Counted over (reference, carriage status, events), one entry a procedure. An ended file whose end
    date we do not hold is left out: how long it ran cannot be compared."""
    fates: Fates = {}
    for ref, status, events in files:
        events = list(events or [])
        found = history(ref, events)
        status = (status or "").lower()
        if found.withdrawn or status == "withdrawn":
            ended, how = found.withdrawn_on, "withdrawn"
        elif status == "rejected":
            ended, how = rejected_on(events), "rejected"
        elif found.concluded is not None or status in ("adopted", "completed"):
            ended, how = found.concluded, "adopted"
        else:
            if found.stages:                                 # still open, at its furthest step only
                stage = max(found.stages)
                fates.setdefault((procedure_type(ref), stage), Fate()).open_since.append(found.stages[stage])
            continue
        if ended is None:
            continue
        for stage, when in found.stages.items():
            if ended >= when:
                getattr(fates.setdefault((procedure_type(ref), stage), Fate()), how).append((ended - when).days)
    return fates


@dataclass
class Outlook:
    outcome: Optional[str]              # adopted, withdrawn or concluded: only for a file that has ended
    stage: str                          # as Forecast.stage
    basis: str
    adopted: int = 0                    # of the comparable files
    withdrawn: int = 0
    rejected: int = 0
    still_open: int = 0                 # still at this step after longer than this file has been
    observed: bool = False              # the file has ended

    @property
    def sample_size(self) -> int:
        return self.adopted + self.withdrawn + self.rejected + self.still_open


def outlook(ref: str, status: str, events: Optional[Iterable[dict]], fates: Fates, today: date) -> Outlook:
    events = list(events or [])
    found = history(ref, events)
    status = (status or "").lower()
    if found.withdrawn or status == "withdrawn":
        return Outlook("withdrawn", "withdrawn", "The proposal was withdrawn.", observed=True)
    if status == "rejected":
        ended = rejected_on(events)
        when = f" on {ended.isoformat()}" if ended else ""
        return Outlook("rejected", "rejected", f"Rejected{when}.", observed=True)
    if found.concluded is not None or status == "adopted":
        when = f" on {found.concluded.isoformat()}" if found.concluded else ""
        return Outlook("adopted", "concluded", f"Already adopted{when}.", observed=True)
    if status == "completed":
        return Outlook("concluded", "concluded", "The file is marked completed.", observed=True)
    if not found.stages:
        return Outlook(None, "unknown", "OEIL shows no dated step yet, so there is nothing to count from.")

    stage = max(found.stages)
    since = found.stages[stage]
    kind = procedure_type(ref)
    fate = fates.get((kind, stage), Fate())
    waited = (today - since).days
    adopted = sum(1 for days in fate.adopted if days > waited)        # one comparable set: all of them
    withdrawn = sum(1 for days in fate.withdrawn if days > waited)    # ran longer than this file has
    still_open = sum(1 for reached in fate.open_since if (today - reached).days > waited)
    rejected = sum(1 for days in fate.rejected if days > waited)
    result = Outlook(None, STAGE_KEYS[stage], "", adopted=adopted, withdrawn=withdrawn, rejected=rejected,
                     still_open=still_open)
    said = f"On {since.isoformat()} {_STAGE_WORDS[stage]}"
    if not result.sample_size:
        result.basis = f"{said}. Brubru holds no comparable {kind or 'such'} file."
    else:
        result.basis = (f"{said}. Of {result.sample_size} comparable {kind} files that reached this step and ran "
                        f"longer than this one has since: {adopted} adopted, {withdrawn} withdrawn, "
                        f"{f'{rejected} rejected, ' if rejected else ''}{still_open} still at this step. {_NOT_COUNTED}")
    return result


_cache: Tuple[Optional[datetime], Reference, Fates] = (None, {}, {})


MODEL_VERSION = "stage-durations-1"


def _held(db, procedure_ref: str):
    """(carriage, durations, fates), or None when Brubru holds no such procedure. Both references are
    measured from every carriage with OEIL key events and kept for six hours."""
    global _cache
    from models.legislative_train import LegislativeCarriage as C

    carriage = db.query(C.current_status, C.oeil_key_events, C.oeil_forecasts).filter(
        C.oeil_procedure_ref == procedure_ref).order_by(C.oeil_key_events.is_(None)).first()
    if carriage is None:
        return None
    built, reference, fates = _cache
    if built is None or datetime.utcnow() - built > timedelta(hours=6):
        rows = db.query(C.oeil_procedure_ref, C.current_status, C.oeil_key_events).filter(
            C.oeil_key_events.isnot(None)).all()
        files = {ref: (str(getattr(status, "value", status)), events) for ref, status, events in rows if ref}
        reference = build_reference((ref, events) for ref, (_, events) in files.items())   # one entry a procedure
        fates = build_fates((ref, status, events) for ref, (status, events) in files.items())
        _cache = (datetime.utcnow(), reference, fates)
    return carriage, reference, fates


def forecast_for(db, procedure_ref: str, today: Optional[date] = None) -> Optional[Tuple[str, Forecast]]:
    """(the carriage's status, its forecast), or None when Brubru holds no such procedure."""
    held = _held(db, procedure_ref)
    if held is None:
        return None
    carriage, reference, _ = held
    status = str(getattr(carriage.current_status, "value", carriage.current_status))
    return status, forecast(procedure_ref, status, carriage.oeil_key_events, carriage.oeil_forecasts,
                            reference, today or date.today())


def outlook_for(db, procedure_ref: str, today: Optional[date] = None) -> Optional[Tuple[str, Outlook]]:
    """(the carriage's status, what became of files like it), or None when Brubru holds no such procedure."""
    held = _held(db, procedure_ref)
    if held is None:
        return None
    carriage, _, fates = held
    status = str(getattr(carriage.current_status, "value", carriage.current_status))
    return status, outlook(procedure_ref, status, carriage.oeil_key_events, fates, today or date.today())
