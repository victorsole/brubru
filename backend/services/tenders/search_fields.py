"""What a TED search answer says about a notice, in the tenders table's own words (29 Dec 2026, B168).

The eForms XML is read from ted.europa.eu, which answers a bulk read with a bot check. The search
API (api.ted.europa.eu) carries the notice type, classification, description, value and deadline
itself, so a notice is never stored thin for want of its XML. Only values the column already holds
are written: a raw code in form_type would break the filter that keeps awards out of open
opportunities (services/tenders/status.py).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from services.tenders.eforms_parser import BUYER_LEVELS, _combine_eforms_datetime, buyer_level

FIELDS = [
    "form-type", "notice-type", "main-classification-proc", "classification-cpv",
    "description-proc", "description-lot", "contract-nature", "buyer-legal-type",
    "estimated-value-proc", "estimated-value-cur-proc", "estimated-value-lot", "estimated-value-cur-lot",
    "deadline-receipt-tender-date-lot", "deadline-receipt-tender-time-lot",
    "deadline-receipt-expressions-date-lot", "deadline-receipt-expressions-time-lot",
    "deadline-receipt-request-date-lot", "deadline-receipt-request-time-lot", "DT",
    "BT-13(d)-Lot", "BT-13(t)-Lot",
]
FORM_TYPES = frozenset({"competition", "result", "cont-modif", "planning", "dir-awa-pre",
                        "consultation", "completion", "bri"})
NATURES = frozenset({"services", "supplies", "works"})


def _list(value: Any) -> List[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _first(value: Any) -> Optional[str]:
    values = _list(value)
    return str(values[0]).strip() if values and values[0] else None


def _description(notice: Dict[str, Any]) -> tuple[Optional[str], int]:
    """(the notice's text then each lot's distinct text, number of lots), in one language: the one
    the notice describes itself in, as the XML parser takes the first one given."""
    proc, lots = notice.get("description-proc") or {}, notice.get("description-lot") or {}
    lang = next(iter(proc), None) or ("eng" if "eng" in lots else next(iter(lots), None))
    lot_texts = _list(lots.get(lang))
    parts: List[str] = []
    for raw in _list(proc.get(lang))[:1] + lot_texts:
        text = " ".join(str(raw or "").split())
        if text and text not in parts:
            parts.append(text)
    return ("\n\n".join(parts) or None), len(lot_texts)


def _value(notice: Dict[str, Any], lots: int) -> tuple[Optional[float], Optional[str]]:
    """The notice's own estimate; else the lots' sum when every lot states one in one currency."""
    try:
        own = _first(notice.get("estimated-value-proc"))
        if own:
            return float(own), _first(notice.get("estimated-value-cur-proc")) or "EUR"
        values = [float(v) for v in _list(notice.get("estimated-value-lot"))]
    except ValueError:
        return None, None
    currencies = set(_list(notice.get("estimated-value-cur-lot")))
    if values and len(values) == lots and len(currencies) == 1:
        return sum(values), currencies.pop()
    return None, None


def deadlines(notice: Dict[str, Any]) -> list:
    """The submission deadlines a notice states, one a lot, the first lot's first: for tenders, else for
    requests to participate (a restricted procedure's first stage), else for expressions of interest; a
    legacy form's is `DT`. Never `DD`, which is another date of the notice (B246)."""
    for kind in ("tender", "request", "expressions"):
        days = _list(notice.get(f"deadline-receipt-{kind}-date-lot"))
        if days and days[0]:
            times = _list(notice.get(f"deadline-receipt-{kind}-time-lot"))
            found = [_combine_eforms_datetime(str(day), str(times[i]) if i < len(times) and times[i] else None)
                     for i, day in enumerate(days) if day]
            return [d for d in found if d]
    found = []
    for value in _list(notice.get("DT")):
        try:
            found.append(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
        except ValueError:
            pass
    return found


def questions_deadline(notice: Dict[str, Any]):
    """BT-13, the last day to ask the buyer questions, first lot (O329). TED also gives it combined as
    `DD`; the eForms fields are read because their meaning is fixed by the standard."""
    days, times = _list(notice.get("BT-13(d)-Lot")), _list(notice.get("BT-13(t)-Lot"))
    if not days or not days[0]:
        return None
    return _combine_eforms_datetime(str(days[0]), str(times[0]) if times and times[0] else None)


def _deadline(notice: Dict[str, Any]):
    found = deadlines(notice)
    return found[0] if found else None


def from_search(notice: Dict[str, Any]) -> Dict[str, Any]:
    """Keys as EFormsParser.parse_to_tender_dict names them; only those the answer states."""
    main = _first(notice.get("main-classification-proc")) or _first(notice.get("PC"))
    codes: List[str] = []
    for code in [main] + _list(notice.get("classification-cpv") or notice.get("PC")):
        if code and str(code) not in codes:
            codes.append(str(code)[:20])
    description, lots = _description(notice)
    value, currency = _value(notice, lots)
    form_type, nature = _first(notice.get("form-type")), _first(notice.get("contract-nature"))
    legal = _first(notice.get("buyer-legal-type"))
    legal = legal if (legal or "").lower() in BUYER_LEVELS or (legal or "").startswith("body-pl") else None
    found = {
        "form_type": form_type if form_type in FORM_TYPES else None,
        "notice_subtype": _first(notice.get("notice-type")),
        "cpv_main": main[:20] if main else None,
        "cpv_codes": codes or None,
        "description": description,
        "estimated_value": value,
        "estimated_value_currency": (currency or "")[:3] or None,
        "contract_nature": nature if nature in NATURES else None,
        "submission_deadline": _deadline(notice),
        "questions_deadline": questions_deadline(notice),
        "buyer_legal_type": legal,
        "buyer_level": buyer_level(legal),
    }
    return {k: v for k, v in found.items() if v is not None}
