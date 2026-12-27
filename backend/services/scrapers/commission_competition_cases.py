"""
DG COMP case files: the open-data JSON behind /api/v2/commission/state-aid and /dma-cases.

data.europa.eu "EU Competition: State Aid case publications" (and the DMA one) each give one
JSON object keyed by case number: {"SA.14380": {"metadata": {field: [values]}, "decisions": [...],
"caseAttachments": [...]}}. Coded values are JSON strings ({"code": ..., "label": ...}); dates are
plain days. The state-aid file is about 720 MB, so it is read case by case, never whole.

This module only parses. scripts/sync_competition_cases.py is the one writer of the two types.
"""
from __future__ import annotations

import html
import json
import re
from datetime import date, datetime, timezone

from services.scrapers.economy_common import Item, clean

_S3 = "https://compcases-open-data-portal-files-prod.s3.eu-west-1.amazonaws.com/"

# floor: fewer cases than this is a truncated file, not a smaller register (63,119 and 55 on 27 Dec 2026).
# mark: whether a run marks absent cases removed without being told to. State aid does not yet: 20 held
# cases are not in the file and have not been read on the case portal (down until 4 Jan 2027).
REGISTERS = {
    "state_aid_case": {"url": _S3 + "case-data-SA.json", "floor": 55_000, "mark": False,
                       "case_url": "https://competition-cases.ec.europa.eu/cases/"},
    "dma_case": {"url": _S3 + "case-data-DMA.json", "floor": 40, "mark": True,
                 "case_url": "https://digital-markets-act-cases.ec.europa.eu/cases/"},
}


def iter_cases(path: str):
    """(case number, record) for each entry of the file, reading it in 4 MB pieces."""
    decoder = json.JSONDecoder()
    with open(path, encoding="utf-8") as f:
        buf = f.read(1 << 22)
        i = buf.index("{") + 1
        while True:
            try:
                while buf[i] in " \r\n\t,":
                    i += 1
                if buf[i] == "}":
                    return
                key, j = decoder.raw_decode(buf, i)
                while buf[j] in " \r\n\t:":
                    j += 1
                value, i = decoder.raw_decode(buf, j)
            except (ValueError, IndexError):
                more = f.read(1 << 22)
                if not more:            # the file ends inside an entry: truncated, never "complete"
                    raise ValueError("the case file ends before its closing brace")
                buf, i = buf[i:] + more, 0
                continue
            yield key, value


def _one_line(value) -> str:
    return " ".join(clean(str(value)).split()) if value else ""


def _decoded(value):
    if isinstance(value, str) and value[:1] == "{":
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _labels(values) -> list[str]:
    """The words of a field's values: a plain string, a {"label"} or an {"items": [...]} list."""
    out: list[str] = []
    for value in values or []:
        value = _decoded(value)
        for entry in (value["items"] if isinstance(value, dict) and "items" in value else [value]):
            if isinstance(entry, dict):
                word = entry.get("label") or entry.get("reference") or entry.get("description") or entry.get("code")
                extra = entry.get("publishedDate") or entry.get("publicationDate") or entry.get("date")
                if not word:
                    continue
                entry = f"{word} ({extra})" if extra else word
            word = _one_line(entry)
            if word and word not in out:
                out.append(word)
    return out


def _day(metadata: dict, field: str) -> str:
    values = metadata.get(field) or []
    return str(values[0])[:10] if values and values[0] else ""


def _expenditures(values) -> list[str]:
    rows = []
    for value in values or []:
        e = _decoded(value)
        if isinstance(e, dict) and e.get("amount") not in (None, ""):
            rows.append((str(e.get("year") or ""), f"{e.get('year')}: {e.get('amount')} {e.get('currency') or ''}".strip()))
    return [text for _, text in sorted(rows)]


def _decisions(record: dict) -> list[str]:
    lines = []
    for decision in record.get("decisions") or []:
        m = decision.get("metadata") or {}
        parts = [_day(m, "decisionAdoptionDate"), "; ".join(_labels(m.get("decisionTypes")))]
        for name, field in (("Official Journal", "decisionOfficialJournalPublications"),
                            ("press release", "decisionPressReleases")):
            found = _labels(m.get(field))
            if found:
                parts.append(f"{name}: {', '.join(found)}")
        links = [link for a in decision.get("decisionAttachments") or []
                 for link in (a.get("metadata") or {}).get("attachmentLink") or []]
        parts.extend(links)
        line = " | ".join(p for p in parts if p)
        if line:
            lines.append(line)
    return sorted(set(lines))


_FIELDS = (("Member State", "caseMemberState"), ("Regions", "caseRegions"), ("Lead DG", "caseDg"),
           ("Case type", "caseType"), ("Aid category", "caseAidCategory"), ("Aid instruments", "caseAidInstruments"),
           ("Objectives", "caseObjectives"), ("Sectors", "caseSectors"), ("Companies", "caseCompanies"),
           ("Core platform services", "caseCorePlatformServices"), ("Obligations", "caseConcernedObligations"),
           ("Legal basis", "caseLegalBasis"), ("Primary law", "casePrimaryLaws"),
           ("Secondary law", "caseSecondaryLaws"), ("Court cases", "caseCourtCases"),
           ("Related cases", "caseLinks"), ("Press releases", "casePressReleases"),
           ("Official Journal", "caseOfficialJournalPublications"))
_DATES = (("Notification date", "caseNotificationDate"), ("Initiation date", "caseInitiationDate"),
          ("Measure start", "caseMeasureStartDate"), ("Measure end", "caseMeasureEndDate"),
          ("Last decision", "caseLastDecisionDate"))


def case_item(number: str, record: dict, item_type: str, now: datetime) -> Item:
    m = record.get("metadata") or {}
    title = _one_line((m.get("caseTitle") or m.get("caseOriginalTitle") or [""])[0])
    original = _one_line((m.get("caseOriginalTitle") or [""])[0])
    lines = [f"Case number: {number}"]
    if title:
        lines.append(f"Title: {title}")
    if original and original != title:
        lines.append(f"Original title: {original}")
    for name, field in _FIELDS:
        words = _labels(m.get(field))
        if words:
            lines.append(f"{name}: {'; '.join(words)}")
    for name, field in _DATES:
        if _day(m, field):
            lines.append(f"{name}: {_day(m, field)}")
    spent = _expenditures(m.get("caseExpenditures"))
    if spent:
        lines.append("Expenditure: " + "; ".join(spent))
    decisions = _decisions(record)
    if decisions:
        lines.append("Decisions:")
        lines.extend(decisions)

    summary = " | ".join(p for p in (number, "; ".join(_labels(m.get("caseType") or m.get("caseAidCategory"))),
                                     "; ".join(_labels(m.get("caseMemberState"))),
                                     "; ".join(_labels(m.get("caseSectors")))[:80]) if p)
    day = _day(m, "caseLastDecisionDate") or _day(m, "caseInitiationDate")
    try:    # a day the source states is that day at 00:00 UTC (never a local midnight)
        document_date = datetime.combine(date.fromisoformat(day), datetime.min.time(), tzinfo=timezone.utc) if day else None
    except ValueError:
        document_date = None
    return Item(
        body_code="commission", item_type=item_type,
        title=(f"{number} - {title}" if title else number)[:120].rstrip(),
        public_url=REGISTERS[item_type]["case_url"] + number, summary=summary,
        body_txt="\n".join(lines),
        body_html="".join(f"<p>{html.escape(line)}</p>" for line in lines),
        document_date=document_date, creation_date=now, source_kind="comp_open_data", guid=number)
