"""
/api/v1/specialised/competition-cases — DG COMP cases (state aid, antitrust, merger).

Live pass-through to the EU Corporate Search backend discovered via
Playwright network capture:
  https://api.tech.ec.europa.eu/search-api/prod/rest/search

Public apiKey CS_PROD_ODSE_PROD is baked into the SPA (publicly visible
and meant for consumption). ~1,019,531 attachments across ~250,000
distinct cases as of 2026-05.

Live pass-through is the honest design choice — 1M+ rows is too many to
backfill, and the upstream API is fast (sub-second response) and stable.
"""

from __future__ import annotations

import json
import re
import logging
from datetime import date, datetime
from typing import Any, Optional
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from core.database import get_db
from models.user import User

from ._body import body_threshold_param, deprecated_body
from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/specialised/competition-cases", tags=["v1-specialised-ec-databases"])

UPSTREAM_BASE = "https://api.tech.ec.europa.eu/search-api/prod/rest/search"
API_KEY = "CS_PROD_ODSE_PROD"  # public — baked into the SPA
CASE_FRONTEND_TPL = "https://competition-cases.ec.europa.eu/cases/{case_number}"
UA = "Brubru/1.0 (proxy via brubru-production.up.railway.app)"


# ─────────────────────── upstream client ─────────────────────────────────


def _upstream_search(text: str, page_number: int, page_size: int,
                     case_instrument: Optional[str] = None,
                     group_by_case: bool = True) -> dict[str, Any]:
    """POST a search request to the EU Corporate Search backend."""
    qs = {
        "text": text,
        "pageNumber": str(page_number),
        "pageSize": str(page_size),
        "apiKey": API_KEY,
    }
    if group_by_case:
        qs["groupByField"] = "caseNumber"
    url = f"{UPSTREAM_BASE}?{urllib_parse.urlencode(qs)}"

    req = urllib_request.Request(url, method="POST", headers={
        "User-Agent": UA, "Accept": "application/json",
    })
    try:
        with urllib_request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib_error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        logger.warning("DG COMP upstream HTTP %s: %s", e.code, body)
        raise HTTPException(status_code=502, detail={
            "error": f"DG COMP upstream returned HTTP {e.code}",
            "reason_code": "upstream_error",
            "upstream_body": body,
        })
    except (urllib_error.URLError, TimeoutError) as e:  # no answer, or none in time (C4)
        raise HTTPException(status_code=502, detail={
            "error": f"DG COMP upstream did not answer: {getattr(e, 'reason', e)}",
            "reason_code": "upstream_error",
        }) from e


# ─────────────────────── response shapes ─────────────────────────────────


class CompetitionCaseItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    case_number: Optional[str] = None
    case_title: Optional[str] = None
    case_instrument: Optional[str] = Field(None, description="SA / M / AT — state aid, merger, antitrust.")
    case_dg: Optional[str] = None
    member_state: Optional[str] = Field(None, description="The country, as its ISO-3 code, e.g. FRA.")
    case_aid_category: Optional[str] = None
    case_objectives: Optional[list[str]] = Field(None, description="The objective codes the Commission records for the case.")
    case_simplified_procedure: Optional[bool] = None
    case_cartel: Optional[bool] = None
    case_initiation_date: Optional[datetime] = None
    case_notification_date: Optional[datetime] = None
    case_measure_start_date: Optional[datetime] = None
    case_last_update_date: Optional[datetime] = None
    primary_attachment_reference: Optional[str] = None
    primary_attachment_url: Optional[str] = None
    public_url: Optional[str] = None
    has_body: bool = False
    # 5 mandatory Brubru v1 datapoints (public_url already present).
    body_txt: Optional[str] = Field(None, description="Plain-text composition: title + instrument + DG + member state + aid category + objectives + dates.")
    body_html: Optional[str] = Field(None, description="HTML composition of the same fields.")
    document_date: Optional[date] = Field(None, description="Last update date (date-only).")
    creation_date: Optional[datetime] = Field(None, description="Initiation date.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


def _flatten(meta_value: Any) -> Optional[str]:
    """Corporate-search puts most fields in single-element arrays."""
    if meta_value is None:
        return None
    if isinstance(meta_value, list):
        return meta_value[0] if meta_value else None
    return meta_value


def _to_dt(s: Any) -> Optional[datetime]:
    if not s:
        return None
    if isinstance(s, list):
        s = s[0] if s else None
    if not s:
        return None
    try:
        # 2023-01-04T23:00:00.000+0000  →  drop tz suffix for naive parsing
        return datetime.fromisoformat(str(s).replace("+0000", "+00:00").split(".")[0])
    except Exception:
        return None


def _to_bool(s: Any) -> Optional[bool]:
    if s is None:
        return None
    if isinstance(s, list):
        s = s[0] if s else None
    if isinstance(s, str):
        return s.lower() == "true"
    return None


def _no_highlight(value: Optional[str]) -> Optional[str]:
    """The search marks what matched: a case looked up by number came back as <b>SA.102592</b> (4 Nov 2026)."""
    return re.sub(r"</?(?:b|em|strong)>", "", value).strip() if isinstance(value, str) else value


def _member_state(value: Optional[str]) -> Optional[str]:
    """CountryFRA as the upstream writes it; FRA, the ISO-3 code the rest of the API uses."""
    if isinstance(value, str) and value.startswith("Country") and len(value) == 10:
        return value[len("Country"):]
    return value


def _objectives(value: Any) -> Optional[list[str]]:
    """Each objective arrives as a string of JSON, {"items":[{"code":"...","isPrimary":"true"}]}: its codes, as a list."""
    if not isinstance(value, list):
        return None
    codes: list[str] = []
    for entry in value:
        try:
            items = json.loads(entry).get("items") or []
            codes += [i["code"] for i in items if isinstance(i, dict) and i.get("code")]
        except (TypeError, ValueError, AttributeError):
            if isinstance(entry, str) and entry:
                codes.append(entry)
    return codes


def _row_from_search_hit(hit: dict) -> CompetitionCaseItem:
    meta = hit.get("metadata") or {}
    case_number = _no_highlight(_flatten(meta.get("caseNumber") or [hit.get("groupById")]))
    title = _no_highlight(_flatten(meta.get("caseTitle")) or _flatten(meta.get("caseOriginalTitle")))
    member_state = _member_state(_flatten(meta.get("caseMemberState")))
    objectives = _objectives(meta.get("caseObjectives"))
    last_upd = _to_dt(meta.get("caseLastUpdateDate"))
    initiation = _to_dt(meta.get("caseInitiationDate"))
    import html as _html
    lines = [title or case_number or "?"]
    parts_html = [f"<h2>{_html.escape(title or case_number or '?')}</h2>"]
    for k, v in [
        ("Case number", case_number),
        ("Instrument", _flatten(meta.get("caseInstrument"))),
        ("DG", _flatten(meta.get("caseDg"))),
        ("Member state", member_state),
        ("Aid category", _flatten(meta.get("caseAidCategory"))),
        ("Objectives", ", ".join(objectives) if objectives else None),
        ("Initiation date", initiation),
        ("Last update", last_upd),
    ]:
        if not v: continue
        lines.append(f"{k}: {v}")
        parts_html.append(f"<p><strong>{_html.escape(k)}:</strong> {_html.escape(str(v))}</p>")
    return CompetitionCaseItem(
        case_number=case_number,
        case_title=title,
        case_instrument=_flatten(meta.get("caseInstrument")),
        case_dg=_flatten(meta.get("caseDg")),
        member_state=member_state,
        case_aid_category=_flatten(meta.get("caseAidCategory")),
        case_objectives=objectives,
        case_simplified_procedure=_to_bool(meta.get("caseSimplifiedProcedure")),
        case_cartel=_to_bool(meta.get("caseCartel")),
        case_initiation_date=initiation,
        case_notification_date=_to_dt(meta.get("caseNotificationDate")),
        case_measure_start_date=_to_dt(meta.get("caseMeasureStartDate")),
        case_last_update_date=last_upd,
        primary_attachment_reference=hit.get("reference"),
        primary_attachment_url=_flatten(meta.get("attachmentLink")),
        public_url=CASE_FRONTEND_TPL.format(case_number=case_number) if case_number else None,
        has_body=False,
        # 5 mandatory datapoints
        body_txt="\n".join(lines),
        body_html="<article>" + "".join(parts_html) + "</article>",
        document_date=last_upd.date() if last_upd else None,
        creation_date=initiation or last_upd,
    )


# ─────────────────────── list endpoint ───────────────────────────────────


# DG COMP's search API refuses to page past 10,000 results (a fixed search window, not a
# rate limit): offset 9,900 returns rows, offset 10,000 returns none, measured 24 Sep 2026.
_UPSTREAM_RESULT_WINDOW = 10_000


@router.get(
    "",
    response_model=PaginatedResponse[CompetitionCaseItem],
    summary="DG COMP competition cases (state aid, antitrust, merger) — live pass-through",
    description="""**What it does**
Returns DG COMP competition cases by querying the EU Corporate Search backend directly. Covers state aid (SA), merger control (M) and antitrust (AT) cases — over 1 million attachments across ~250,000 distinct cases.

Live pass-through to `api.tech.ec.europa.eu/search-api/prod/rest/search`. Results are **grouped by `caseNumber`** so each row represents one case (its primary attachment metadata).

**When to use it**
- Tracking state-aid notifications and decisions.
- Researching merger reviews and antitrust prohibitions.
- Cross-referencing cases by Member State or aid category.

**Input**
- `q` (string, optional) — Lucene-style search. Default `*` (everything).
- `case_instrument` (string, optional) — `SA` (state aid), `M` (merger), `AT` (antitrust). Currently filtered at retrieve-time on `caseInstrument` metadata.
- `limit` (int, 1–200, default 50), `page` (int, default 1).
- `body_threshold` (int, default 500) — contract parity.

**Try it**
```
GET /api/v1/specialised/competition-cases?case_instrument=SA&limit=20
GET /api/v1/specialised/competition-cases?q=microsoft
```

**You get back**
A paginated envelope of `CompetitionCaseItem` rows: case_number, case_title, instrument, DG, Member State, aid category, dates, primary attachment URL, public case URL. `has_body` is False on list rows.

**Data freshness**
Live pass-through (no cache; hits api.tech.ec.europa.eu/search-api/prod/rest/search on every request). DG COMP updates the search index continuously as case statuses move; live queries always reflect the latest state.""",
)
async def list_cases(
    request: Request,
    q: str = Query("*", description="Lucene query, default '*' = all."),
    case_instrument: Optional[str] = Query(None, regex="^(SA|M|AT)$"),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    body_threshold: int = Depends(body_threshold_param),  # parity
    user: User = Depends(api_user_with_rate_limit),
) -> PaginatedResponse[CompetitionCaseItem]:
    text = q
    if case_instrument:
        text = f'({text}) AND caseInstrument:"{case_instrument}"'
    upstream = _upstream_search(text=text, page_number=page, page_size=limit, group_by_case=True)
    matched = int(upstream.get("totalResults") or 0)
    hits = upstream.get("results") or []

    items = [_row_from_search_hit(h) for h in hits]

    # The upstream search serves a 10,000-result window and nothing beyond it: measured
    # 24 September 2026, offset 9,900 returns rows and offset 10,000 returns none. Its
    # `totalResults` for the default `*` query is 1,048,187, so the envelope advertised
    # 10,482 pages and every page past 100 came back empty with has_more still true --
    # the same silent deep-page cliff GovClipping hit on /ep-documents the same day.
    # `total` is now what this endpoint can actually SERVE, so `pages` and `has_more` are
    # promises it can keep, and the full match count is kept in the note rather than
    # dropped.
    total = min(matched, _UPSTREAM_RESULT_WINDOW)
    note = None
    if matched > _UPSTREAM_RESULT_WINDOW:
        note = (
            f"The upstream DG COMP search serves at most {_UPSTREAM_RESULT_WINDOW:,} results "
            f"per query; this query matches {matched:,}. Narrow it with `q` or "
            f"`case_instrument` to reach the rest: there is no deeper page to ask for."
        )

    return build_envelope(
        items=items, total=total, page=page, limit=limit,
        coverage_note=note,
        coverage_complete=False,
        op_core_title="DG COMP competition cases",
        op_core_type="Competition case",
        op_core_identifier=str(request.url),
    )


@router.get(
    "/{case_number}",
    response_model=CompetitionCaseItem,
    summary="Look up one DG COMP competition case by its case number (e.g. SA.105841)",
    description="""**What it does**
Returns the case-level metadata for a specific DG COMP case. The case-number prefix indicates the instrument: `SA.` = state aid, `M.` = merger control, `AT.` = antitrust. Live pass-through query that filters the search backend by `caseNumber`.

**When to use it**
After locating a case via the list endpoint, use this for the canonical view of one case — useful when embedding a case reference in a brief or compliance memo.

**Input**
- `case_number` (path) — e.g. `SA.105841` (state aid), `M.10999` (merger), `AT.40437` (antitrust).

**Try it**
```
GET /api/v1/specialised/competition-cases/SA.105841
```

**You get back**
A `CompetitionCaseItem` with the same shape as a list-endpoint row. HTTP 404 with `reason_code: not_found` if the case is not in the search backend.

**Data freshness**
Live pass-through (no cache; hits api.tech.ec.europa.eu/search-api/prod/rest/search on every request).""",
)
async def get_case(
    request: Request,
    case_number: str = Path(..., pattern=r"^[A-Za-z]{1,4}\.[0-9]{1,7}$",
                           description="Case number, e.g. SA.105841 or M.10999."),
    user: User = Depends(api_user_with_rate_limit),
) -> CompetitionCaseItem:
    upstream = _upstream_search(
        text=f'caseNumber:"{case_number}"',
        page_number=1, page_size=1, group_by_case=False,
    )
    hits = upstream.get("results") or []
    if not hits:
        raise HTTPException(status_code=404, detail={
            "error": f"Case '{case_number}' not found.",
            "reason_code": "not_found",
        })
    return _row_from_search_hit(hits[0])
