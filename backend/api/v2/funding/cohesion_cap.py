"""Common Agricultural Policy funds — EAGF + EAFRD payments by Member State.

/api/v2/funding/eagf  + /eagf/{id}    — European Agricultural Guarantee Fund
/api/v2/funding/eafrd + /eafrd/{id}   — European Agricultural Fund for Rural Development

Backed by ``eu_cap_payments`` (DG REGIO Cohesion Open Data Platform, Socrata
qgpc-e9qr + 7wr2-9vpr). One row per fund x Member State. Follows the standard v2
item contract (5 datapoints + composed body + list/detail split).
"""
from __future__ import annotations

from core.identifiers import PK_MAX
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.database import get_db
from models.user import User
from api.v1._deps import api_user_with_rate_limit
from api.v1._date_bounds import UpperBoundDatetime
from api.v1._envelope import PaginatedResponse, build_envelope
from .cohesion_finances import _DataPoints
from ._standard import ORDERS_DOC, amount_range, published_sql, published_window, standard_order
from services.funding.shared_fields import FUND_NAMES, amount_range_sql
from api.v1._change_window import sql_window, validate_window
from services.funding.countries import both_styles

router = APIRouter()


class CAPPaymentItem(_DataPoints):
    id: int = Field(..., description="Stable Brubru row id (use it on the detail endpoint).")
    item_type: str = Field("cap_payment", description="Always cap_payment (as on /funding/budgets and /funding/all).")
    title: Optional[str] = Field(None, description="Fund · Member State.")
    summary: Optional[str] = Field(None, description="Member State · total EUR.")
    status: Optional[str] = Field(None, description="Always null: a payment row has no status.")
    body_code: Optional[str] = Field(None, description="The fund: eagf or eafrd (body= on /funding/budgets and /funding/all).")
    body_name: Optional[str] = Field(None, description="The fund's name.")
    amount_eur: Optional[float] = Field(None, description="`total_eur`: net payments to date (EAFRD) or the total paid (EAGF).")
    fund: str
    document_date: Optional[datetime] = Field(None, description=(
        "The day the Commission states these figures as of, written in its EU-total row "
        "(e.g. 'TOTAL (23/10/26)'): the publication date of the refresh every row comes from. "
        "Each refresh restates all Member States, so the date moves with each refresh."))
    # Each fund's source file carries its own columns (read 20 Oct 2026): EAFRD the plan, pre-
    # financing, interim payments and payment rate, with no year split; EAGF the payments by
    # financial year only. A column the fund's file does not carry is null on every row of it.
    ms: Optional[str] = Field(None, description="Member State code. The source's EU-wide total row (TOTAL) is not listed (since 30 Oct 2026); it answers at its item route.")
    planned_eu_amount: Optional[float] = Field(None, description="EAFRD only: the EU amount of the adopted CAP plan.")
    net_pre_financing: Optional[float] = Field(None, description="EAFRD only.")
    net_interim_payments: Optional[float] = Field(None, description="EAFRD only.")
    total_eur: Optional[float] = Field(None, description="Net payments to date (EAFRD) or the total paid (EAGF).")
    payment_rate: Optional[float] = Field(None, description="EAFRD only: payments as a share of the plan.")
    fy_2023: Optional[float] = Field(None, description="EAGF only: paid in financial year 2023.")
    fy_2024: Optional[float] = Field(None, description="EAGF only.")
    fy_2025: Optional[float] = Field(None, description="EAGF only.")
    fy_2026: Optional[float] = Field(None, description="EAGF only.")
    fy_2027: Optional[float] = Field(None, description="EAGF only, once the financial year is paid.")


_STRUCT = ("id, fund, ms, planned_eu_amount, net_pre_financing, net_interim_payments, "
           "total_eur, payment_rate, fy_2023, fy_2024, fy_2025, fy_2026, fy_2027")
# The shared fields of a payment row, composed once: this list, /funding/budgets and /funding/all serve the same words.
SHARED_SQL = ("'cap_payment' AS item_type, concat_ws(' · ', upper(fund), nullif(ms, '')) AS title, "
              "concat_ws(' · ', nullif(ms, ''), 'total EUR ' || round(total_eur)::text) AS summary, "
              "lower(fund) AS body_code, total_eur AS amount_eur")
_LIST_COLS = f"{_STRUCT}, {SHARED_SQL}, public_url, document_date, created_at AS creation_date, updated_at AS updated_date"
_DETAIL_COLS = f"{_STRUCT}, {SHARED_SQL}, public_url, body_txt, body_html, document_date, created_at AS creation_date, updated_at AS updated_date"


def _row_to_item(r, *, with_body: bool) -> CAPPaymentItem:
    d = dict(r)
    d["body_name"] = FUND_NAMES.get(d.get("body_code"))
    if not with_body:
        d["body_txt"] = None
        d["body_html"] = None
    return CAPPaymentItem(**d)


def register_cap_fund(*, slug: str, fund_code: str, fund_name: str, blurb: str, tag: str = "v2-funding") -> None:
    """Add list `GET /<slug>` + detail `GET /<slug>/{id}` for one CAP fund."""

    @router.get(
        f"/{slug}",
        response_model=PaginatedResponse[CAPPaymentItem],
        tags=[tag],
        summary=f"{fund_name} ({fund_code}) — EU payments by Member State (2023-2027)",
        description=f"""**What it does**
Lists the **{fund_name} ({fund_code})** EU payments by Member State for 2023-2027. {blurb} One row per Member State, with the headline EU amount and the fund-specific breakdown, plus the 5 datapoints (`body_txt`/`body_html` on every item, unless `include_body=false`).

**When to use it**
To see how much {fund_code} money each Member State receives under the Common Agricultural Policy.

**Input**
- `ms` — Member State ISO code (e.g. `FR`, `ES`, `PL`).
- `q` — substring on the body.
- `min_amount_eur`, `max_amount_eur` — the total paid in euros (`amount_eur`) at least / at most; `order=amount` (the default) lists the largest first.
- `limit` (default 50, max 200), `page` (1-indexed).

**Try it**
```
GET /api/v2/funding/{slug}
GET /api/v2/funding/{slug}?ms=FR
```

**You get back**
A `PaginatedResponse[CAPPaymentItem]` envelope sorted by total EU amount (largest first), one row per Member State: the file's EU-total row (`ms` TOTAL) is not listed, so a sum over the list counts each euro once. Each item carries `id`, `fund`, `ms`, `total_eur`, the fund-specific fields ({'annual `fy_2023`..`fy_2026`' if fund_code == 'EAGF' else '`planned_eu_amount`, `net_interim_payments`, `payment_rate`'}), `public_url`, `document_date`, `creation_date`, and `body_txt`/`body_html` (unless `include_body=false`).

**Data freshness**
Synced weekly (Sunday 05:00 UTC) from the DG REGIO Cohesion Open Data Platform (`cohesiondata.ec.europa.eu`).""",
    )
    def list_cap(  # noqa: ANN202
        request: Request,
        ms: Optional[str] = Query(None, description="Member State ISO code"),
        country: Optional[str] = Query(None, description="The Member State, ISO-2 (EL and GR, UK and GB are the same); the same as `ms`."),
        q: Optional[str] = Query(None, description="Substring on the body"),
        updated_from: Optional[datetime] = Query(None, description="Incremental sync: rows whose content changed at or after this time (updated_date)."),
        updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window; a bare date covers the whole day."),
        created_from: Optional[datetime] = Query(None, description="First recorded by Brubru on or after (ISO date or datetime, UTC)."),
        created_to: Optional[UpperBoundDatetime] = Query(None, description="First recorded by Brubru on or before; a bare date covers the whole day."),
        published: tuple = Depends(published_window),
        amounts: tuple = Depends(amount_range),
        order: Optional[str] = Query(None, description=f"amount: the largest total first (default) | {ORDERS_DOC}"),
        limit: int = Query(50, ge=1, le=200),
        page: int = Query(1, ge=1),
        include_body: bool = Query(
            True,
            description=(
                "Return `body_txt` / `body_html` on every item in the list (default true, "
                "the funding standard)."
            ),
        ),
        user: User = Depends(api_user_with_rate_limit),
        db: Session = Depends(get_db),
    ) -> PaginatedResponse[CAPPaymentItem]:
        # The file's EU-total row (ms TOTAL, the sum of the 27 Member States) is not an item: listed, it came
        # first by amount and a sum over the list counted the money twice (O102, Victor 30 Oct 2026). It
        # stays stored (its label dates every row, O56) and answers at its item route.
        where = ["fund = :fund", "ms IS DISTINCT FROM 'TOTAL'"]
        params: dict = {"fund": fund_code}
        window = validate_window(created_from, created_to, updated_from, updated_to)
        if ms or country:
            # Both spellings: the CAP file writes Greece as EL and as GR (27 Oct 2026).
            where.append("upper(ms) = ANY(:ms)"); params["ms"] = both_styles(country or ms)
        if q:
            where.append("body_txt ILIKE :q"); params["q"] = f"%{q}%"
        sql_window(where, params, window, "created_at", "updated_at")
        published_sql(where, params, published, "document_date")
        amount_range_sql(where, params, amounts[0], amounts[1], "total_eur")   # amount_eur (step 6b)
        where_sql = " AND ".join(where)
        order_sql = standard_order(order, "total_eur DESC NULLS LAST, ms, id", published="document_date",
                                   created="created_at", updated="updated_at", amount="total_eur DESC NULLS LAST, ms, id")
        total = db.execute(text(f"SELECT COUNT(*) FROM eu_cap_payments WHERE {where_sql}"), params).scalar() or 0
        params2 = {**params, "limit": limit, "offset": (page - 1) * limit}
        rows = db.execute(
            text(f"SELECT {_DETAIL_COLS if include_body else _LIST_COLS} FROM eu_cap_payments WHERE {where_sql} "
                 f"ORDER BY {order_sql} LIMIT :limit OFFSET :offset"), params2,
        ).mappings().all()
        items = [_row_to_item(r, with_body=include_body) for r in rows]
        return build_envelope(
            items, total=total, page=page, limit=limit,
            updated_from=window["updated_from"], updated_to=window["updated_to"],
            op_core_title=f"{fund_name} ({fund_code}) payments by Member State 2023-2027",
            op_core_type="dataset", op_core_identifier=f"cohesiondata:cap:{fund_code}",
        )

    @router.get(
        f"/{slug}/{{row_id}}",
        response_model=CAPPaymentItem,
        tags=[tag],
        summary=f"Look up one {fund_code} Member State payment row in full",
        description=f"""**What it does**
Returns one {fund_name} ({fund_code}) Member State payment row by its Brubru id, including the full `body_txt` + `body_html`.

**Input**
- `row_id` (path) — the `id` from the list endpoint.

**Try it**
```
GET /api/v2/funding/{slug}/3
```

**You get back**
A single `CAPPaymentItem` with the body populated, or HTTP 404 with `reason_code: not_found`.""",
    )
    async def get_cap_row(  # noqa: ANN202
        row_id: int = Path(..., ge=0, le=PK_MAX, description="Brubru row id from the list endpoint"),
        user: User = Depends(api_user_with_rate_limit),
        db: Session = Depends(get_db),
    ) -> CAPPaymentItem:
        r = db.execute(
            text(f"SELECT {_DETAIL_COLS} FROM eu_cap_payments WHERE id = :id AND fund = :fund"),
            {"id": row_id, "fund": fund_code},
        ).mappings().fetchone()
        if not r:
            raise HTTPException(status_code=404, detail={"reason_code": "not_found", "message": f"No {fund_code} row with id {row_id}"})
        return _row_to_item(r, with_body=True)
    get_cap_row.brubru_item_key = (fund_code.lower(), "cap_payment")


# ---- Registered CAP funds (one line per fund; built one at a time) ----
register_cap_fund(
    slug="eagf", fund_code="EAGF",
    fund_name="European Agricultural Guarantee Fund",
    blurb="The EAGF is the 'first pillar' of the CAP, financing direct income support to "
          "farmers and agricultural market measures.",
)
register_cap_fund(
    slug="eafrd", fund_code="EAFRD",
    fund_name="European Agricultural Fund for Rural Development",
    blurb="The EAFRD is the 'second pillar' of the CAP, co-financing rural development "
          "programmes (the figures show planned EU amount vs net payments to date).",
)
