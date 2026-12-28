"""
The six European Council endpoints (the heads-of-state-or-government institution,
Art 15 TEU — distinct from the Council of the EU). Backed by the shared
``council_register_items`` cache (migration 109), populated by
``scripts/sync_council_register.py`` from consilium.europa.eu.

    /euco-conclusions       European Council conclusions (register, 2004-present)
    /euco-meetings          European Council summit meetings
    /euco-euro-summit       the Euro Summit (euro-area heads of state or government)
    /euco-strategic-agenda  the Strategic Agenda 2024-2029
    /euco-members           members of the European Council
    /euco-about             how the European Council works (institutional reference)

Every row carries the five mandatory v1 datapoints, with body_txt/body_html
always present. Shares the schema + list/detail helpers with the Council-of-the-EU
``council-register`` surface.
"""

from __future__ import annotations

import re

from core.identifiers import PkUuid
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from api.v1._date_bounds import UpperBoundDatetime
from sqlalchemy.orm import Session

from core.database import get_db
from models.council_register_item import CouncilRegisterItem
from models.user import User

from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse
from .council_register import CouncilRegisterItemModel, _list, _detail
from . import _council_feed_meetings as feed
from . import _euco_members as directory
from ._envelope import build_envelope


conclusions_router = APIRouter(prefix="/euco-conclusions", tags=["v1-euco-conclusions"])
meetings_router = APIRouter(prefix="/euco-meetings", tags=["v1-euco-meetings"])
euro_summit_router = APIRouter(prefix="/euco-euro-summit", tags=["v1-euco-euro-summit"])
strategic_agenda_router = APIRouter(prefix="/euco-strategic-agenda", tags=["v1-euco-strategic-agenda"])
members_router = APIRouter(prefix="/euco-members", tags=["v1-euco-members"])
about_router = APIRouter(prefix="/euco-about", tags=["v1-euco-about"])


def _DESC(what: str, when: str, gives: str, example: str) -> str:
    return f"""**What it does**
{what}

**When to use it**
{when}

**Input**
- `q` — substring search over title / body.
- `published_from`, `published_to` — bound on the document/meeting date.
- `updated_from`, `updated_to` — incremental sync on ingest time.
- `limit` (default 25, max 100), `page` (1-indexed).

**Try it**
```
{example}
```

**You get back**
{gives} Each item carries the five envelope datapoints: `public_url`, `body_txt`, `body_html`, `document_date`, `creation_date`.

**Data freshness**
Read from consilium.europa.eu on 5 June 2026 and not read again since: the site answers Brubru with a human check, so the text may be out of date. Check the linked page."""


def _params(
    q: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None),
    limit: int = Query(25, ge=1, le=100),
    page: int = Query(1, ge=1),
):
    return dict(q=q, council_configuration=None, interinstitutional_ref=None,
                published_from=published_from, published_to=published_to,
                updated_from=updated_from, updated_to=updated_to, limit=limit, page=page)


# The meetings routes' parameters (read from the Council's meetings feed since 16 Dec 2026).
_meeting_params = feed.meeting_params


# Corrigenda and revisions loaded before 27 Dec 2026 keep answering on their own id, but the
# list gives each meeting's conclusions once: the English original.
ORIGINALS_ONLY = CouncilRegisterItem.item_key.op("!~")("-(cor|rev)-[0-9]+$")


def conclusions_coverage(held: list) -> tuple:
    """(complete, from, to, note) for the rows held. The European Council numbers its
    conclusions CONCL 1, 2, 3 ... within a year: a year is complete when none is missing."""
    by_year: dict = {}
    unnumbered = 0
    days = []
    for key, extra, day in held:
        if day:
            days.append(day)
        number = (extra or {}).get("concl")
        match = re.search(r"-(\d{4})-init$", key)
        if number is None or not match:
            unnumbered += 1
        else:
            by_year.setdefault(int(match.group(1)), set()).add(int(number))
    gaps = {y: sorted(set(range(1, max(n) + 1)) - n) for y, n in by_year.items()}
    gaps = {y: g for y, g in gaps.items() if g}
    complete = bool(by_year) and not gaps and not unnumbered
    if complete:
        note = "Every conclusions number (CONCL 1, 2, 3 ...) of each year held is present."
    elif gaps:
        note = "Missing conclusions numbers: " + "; ".join(
            f"{y}: {', '.join(map(str, g))}" for y, g in sorted(gaps.items())) + "."
    else:
        note = "Completeness is not yet checked for every document held."
    return complete, min(days, default=None), max(days, default=None), note


# --------------------------------------------------------------------------- #
# 1. European Council conclusions                                             #
# --------------------------------------------------------------------------- #
CONCLUSIONS_SUMMARY = "European Council conclusions: what EU leaders agreed at each summit, in full text"
CONCLUSIONS_DESCRIPTION = """**What it does**
Returns the conclusions of European Council summits, newest first: the meeting, the date of the document, the whole English text and the PDF. One item per conclusions document, the English original.

**When to use it**
To read what the heads of state or government agreed, or to search their guidance for a subject.

**Input**
- `q`: words in the title, the reference or the text.
- `published_from`, `published_to`: the date of the document.
- `updated_from`, `updated_to`: when the item last changed in Brubru, for incremental sync.
- `limit` (default 25, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/euco-conclusions?published_from=2026-01-01
```

**You get back**
A `PaginatedResponse` of items with `id`, `title`, `document_ref`, `document_date`, `body_txt`, `body_html`, `pdf_url`, `public_url`, `creation_date` and `updated_date`.

**Coverage**
Read from the Council's public register (data.consilium.europa.eu). The European Council numbers its conclusions 1, 2, 3 within each year: `coverage_complete` is true only when none of those numbers is missing, and `coverage_note` names any that is."""


@conclusions_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary=CONCLUSIONS_SUMMARY,
    description=CONCLUSIONS_DESCRIPTION,
)
async def list_euco_conclusions(
    request: Request, params: dict = Depends(_params),
    user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    out = _list(db, request, "euco_conclusions", op_title="European Council conclusions", op_type="European Council conclusions",
                only=(ORIGINALS_ONLY,), **params)
    held = db.query(CouncilRegisterItem.item_key, CouncilRegisterItem.extra, CouncilRegisterItem.document_date).filter(
        CouncilRegisterItem.content_type == "euco_conclusions", ORIGINALS_ONLY).all()
    out.coverage_complete, out.coverage_from, out.coverage_to, out.coverage_note = conclusions_coverage(held)
    return out


@conclusions_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One European Council conclusions document by id — full text",
    description="Fetch a single European Council conclusions document by the reference the list gives it. Returns the five datapoints. 404 with `reason_code: not_found` if absent.",
)
async def get_euco_conclusion(
    item_id: PkUuid, user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _detail(db, item_id, "euco_conclusions")


# --------------------------------------------------------------------------- #
# 2. European Council meetings                                                #
# --------------------------------------------------------------------------- #
@meetings_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="European Council meetings: every summit of EU leaders, with its agenda papers",
    description=feed.list_description("european_council", "GET /api/v1/euco-meetings?published_from=2026-01-01"),
)
def list_euco_meetings(
    request: Request, params: dict = Depends(_meeting_params),
    user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return feed.list_route(db, request, "euco_meeting", params,
                           op_title="European Council meetings", op_type="European Council meeting")


@meetings_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One European Council meeting by id: its days, summary, papers and agenda",
    description=feed.item_description("european_council"),
)
def get_euco_meeting(
    item_id: str, user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return feed.item_route(db, "euco_meeting", item_id)


# --------------------------------------------------------------------------- #
# 3. Euro Summit                                                              #
# --------------------------------------------------------------------------- #
@euro_summit_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="Euro Summit — heads of state or government of the euro area",
    description=_DESC(
        "Returns the Euro Summit reference — the meeting format that brings together the heads of state or government of the euro-area countries to discuss euro-area governance (distinct from the Eurogroup, which is finance ministers).",
        "To understand the Euro Summit's role and find its meeting calendar — the leaders'-level forum for the euro area.",
        "A `PaginatedResponse[CouncilRegisterItemModel]` with the Euro Summit entry.",
        "GET /api/v1/euco-euro-summit",
    ),
)
async def list_euco_euro_summit(
    request: Request, params: dict = Depends(_params),
    user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return _list(db, request, "euro_summit", op_title="Euro Summit", op_type="Euro Summit", **params)


@euro_summit_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One Euro Summit entry by id — full text",
    description="Fetch a single Euro Summit entry by the reference the list gives it. Returns the five datapoints. 404 if absent.",
)
async def get_euco_euro_summit(
    item_id: PkUuid, user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _detail(db, item_id, "euro_summit")


# --------------------------------------------------------------------------- #
# 4. Strategic Agenda 2024-2029                                               #
# --------------------------------------------------------------------------- #
@strategic_agenda_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="European Council Strategic Agenda 2024-2029",
    description=_DESC(
        "Returns the European Council's Strategic Agenda 2024-2029 — the five-year political priorities agreed by EU leaders that frame the whole institutional cycle — with the agenda text and a link to the full PDF.",
        "To ground any analysis in the EU's top-level political priorities for the 2024-2029 cycle.",
        "A `PaginatedResponse[CouncilRegisterItemModel]` with the Strategic Agenda entry.",
        "GET /api/v1/euco-strategic-agenda",
    ),
)
async def list_euco_strategic_agenda(
    request: Request, params: dict = Depends(_params),
    user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return _list(db, request, "euco_strategic_agenda", op_title="Strategic Agenda 2024-2029", op_type="Strategic Agenda", **params)


@strategic_agenda_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One Strategic Agenda entry by id — full text",
    description="Fetch the Strategic Agenda entry by the reference the list gives it. Returns the five datapoints. 404 if absent.",
)
async def get_euco_strategic_agenda(
    item_id: PkUuid, user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _detail(db, item_id, "euco_strategic_agenda")


# --------------------------------------------------------------------------- #
# 5. Members                                                                  #
# --------------------------------------------------------------------------- #
MEMBERS_DESCRIPTION = """**What it does**
Returns who sits on the European Council: the 27 Heads of State or Government by Member State, the President of the European Council and the President of the European Commission, in one entry.

**When to use it**
As a reference for who sits on the European Council.

**Input**
- `q`: words in the entry, for example a name or a Member State.
- `updated_from`, `updated_to`: when the membership last changed in Brubru, for incremental sync.
- `published_from`, `published_to`: the entry carries no publication date, so either one returns nothing.
- `limit` (default 25, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/euco-members
```

**You get back**
A `PaginatedResponse` with one item: `id`, `title`, `body_txt`, `body_html`, `public_url`, `creation_date` and `updated_date`.

**Data freshness**
Built from EU Whoiswho, the directory of the Publications Office, which Brubru reads every night; the text gives the date it was read. A change of government appears when the directory records it. A seat the directory does not fill reads "not listed in EU Whoiswho" with the date; no older list is served in its place."""


@members_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="Members of the European Council",
    description=MEMBERS_DESCRIPTION,
)
async def list_euco_members(
    request: Request, params: dict = Depends(_params),
    user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    asked = {k: params[k] for k in ("q", "published_from", "published_to", "updated_from", "updated_to")}
    everything = {**params, **dict.fromkeys(asked), "limit": 100, "page": 1}
    stored = _list(db, request, "euco_member", op_title="Members of the European Council",
                   op_type="European Council member", **everything).data
    found = [m for m in (directory.compose(db, s) for s in stored) if directory.matches(m, **asked)]
    limit, page = params["limit"], params["page"]
    return build_envelope(
        found[(page - 1) * limit: page * limit], total=len(found), page=page, limit=limit,
        published_from=asked["published_from"], published_to=asked["published_to"],
        updated_from=asked["updated_from"], updated_to=asked["updated_to"],
        op_core_title="Members of the European Council", op_core_type="European Council member",
        op_core_identifier=str(request.url))


@members_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One European Council members entry by id — full text",
    description="Fetch the European Council members entry by the reference the list gives it. Returns the five datapoints. 404 if absent.",
)
async def get_euco_member(
    item_id: PkUuid, user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return directory.compose(db, _detail(db, item_id, "euco_member"))


# --------------------------------------------------------------------------- #
# 6. About (institutional reference)                                          #
# --------------------------------------------------------------------------- #
@about_router.get(
    "",
    response_model=PaginatedResponse[CouncilRegisterItemModel],
    summary="About the European Council — how it works, president, role, history",
    description=_DESC(
        "Returns institutional reference pages about the European Council — how it works, the President of the European Council, the role/nominations/appointment process, and its history — each with the page text as body.",
        "As background reference on the European Council as an institution.",
        "A `PaginatedResponse[CouncilRegisterItemModel]` of reference entries.",
        "GET /api/v1/euco-about",
    ),
)
async def list_euco_about(
    request: Request, params: dict = Depends(_params),
    user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> PaginatedResponse[CouncilRegisterItemModel]:
    return _list(db, request, "euco_about", op_title="About the European Council", op_type="European Council reference", **params)


@about_router.get(
    "/{item_id}",
    response_model=CouncilRegisterItemModel,
    summary="One European Council reference page by id — full text",
    description="Fetch a single European Council reference page by the reference the list gives it. Returns the five datapoints. 404 if absent.",
)
async def get_euco_about(
    item_id: PkUuid, user: User = Depends(api_user_with_rate_limit), db: Session = Depends(get_db),
) -> CouncilRegisterItemModel:
    return _detail(db, item_id, "euco_about")
