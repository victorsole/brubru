"""Cohesion / structural funds — per-fund finance & allocation endpoints.

/api/v2/funding/<fund>            — list (cheap; body null)
/api/v2/funding/<fund>/{id}       — one allocation row in full (body_txt + body_html)

Backed by ``eu_cohesion_finances`` (DG REGIO Cohesion Open Data Platform, Socrata
dataset 9qee-iv7c, "2021-2027 Financial Plan details by year"). Each row is one
programme (CCI) x financial-allocation-category, with the annual 2021-2027
breakdown + the total EU allocation.

Follows the standard v2 item contract: every item carries the 5 datapoints
(public_url, body_txt, body_html, document_date, creation_date); body is full on
the detail endpoint and on the list unless include_body=false. Built one fund at a time via the
``register_fund`` factory.
"""
from __future__ import annotations

from core.identifiers import PK_MAX
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.database import get_db
from models.user import User
from api.v1._deps import api_user_with_rate_limit
from api.v1._date_bounds import UpperBoundDatetime
from api.v1._envelope import PaginatedResponse, build_envelope
from ._standard import ORDERS_DOC, amount_range, published_sql, published_window, standard_order
from services.funding.shared_fields import FUND_NAMES, budget_status, budget_status_filter, amount_range_sql
from api.v1._change_window import sql_window, validate_window
from services.funding.countries import both_styles

router = APIRouter()


class _DataPoints(BaseModel):
    """The 5 mandatory Brubru datapoints — present even when null."""
    public_url: Optional[str] = Field(None, description="The row's page on Cohesion Open Data: its programme's page (/programmes/<CCI>) for cohesion finances and outcomes; the fund's page for CAP payments and the Solidarity Fund, whose source publishes no page per country or case.")
    body_txt: Optional[str] = Field(None, description="Plain-text body (on the list unless include_body=false).")
    body_html: Optional[str] = Field(None, description="HTML body (on the list unless include_body=false).")
    document_date: Optional[datetime] = Field(None, description="The programme's status / adoption date.")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first ingested the row.")
    # Served from 20 Oct 2026 (migration 306): updated_at moves only when a served column changes.
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync (filter with updated_from / updated_to).")


class CohesionFinanceItem(_DataPoints):
    id: int = Field(..., description="Stable Brubru row id (use it on the detail endpoint).")
    item_type: str = Field("cohesion_allocation", description="Always cohesion_allocation (as on /funding/budgets and /funding/all).")
    title: Optional[str] = Field(None, description="The programme's title (cci_title).")
    summary: Optional[str] = Field(None, description="Fund · Member State · allocation category · total EUR.")
    body_code: Optional[str] = Field(None, description="The fund: erdf, esf, cf, jtf, interreg, emfaf, amif or isf (body= on /funding/budgets and /funding/all).")
    body_name: Optional[str] = Field(None, description="The fund's name.")
    amount_eur: Optional[float] = Field(None, description="The total EU allocation in euros (`total`).")
    fund: str
    ms: Optional[str] = None
    cci: Optional[str] = None
    cci_title: Optional[str] = None
    dg: Optional[str] = None
    status: Optional[str] = Field(None, description="adopted: the programme version is in force, whether the Commission adopted it or the Member State made the amendment itself (a transfer that needs no Commission decision, Article 24(5) of Regulation (EU) 2021/1060). Null when the source states none (Interreg).")
    source_status: Optional[str] = Field(None, description="The status word Cohesion Open Data gives (`Adopted by EC`, `Adopted by MS`, `Adopted by EC (TF Accepted)`, `Adopted by EC (TF Proposed)`; TF: the AMIF and ISF thematic facility), which `status` is set from.")
    status_date: Optional[date] = None
    financial_allocation_category: Optional[str] = None
    y2021: Optional[float] = None
    y2022: Optional[float] = None
    y2023: Optional[float] = None
    y2024: Optional[float] = None
    y2025: Optional[float] = None
    y2026: Optional[float] = None
    y2027: Optional[float] = None
    total_non_flexible_amount: Optional[float] = None
    total_flexible_amount: Optional[float] = None
    total: Optional[float] = None
    share_of_fa_in_total: Optional[float] = None


_STRUCT = (
    "fund, ms, cci, cci_title, dg, status, status_date, financial_allocation_category, "
    "y2021, y2022, y2023, y2024, y2025, y2026, y2027, "
    "total_non_flexible_amount, total_flexible_amount, total, share_of_fa_in_total"
)
# The shared fields of an allocation row, composed once: this list, /funding/budgets and /funding/all serve the same words.
SHARED_SQL = ("'cohesion_allocation' AS item_type, cci_title AS title, "
              "concat_ws(' · ', upper(fund), nullif(ms, ''), nullif(financial_allocation_category, ''), "
              "'total EUR ' || round(total)::text) AS summary, "
              "lower(fund) AS body_code, total AS amount_eur")
_LIST_COLS = f"id, public_url, document_date, created_at AS creation_date, updated_at AS updated_date, {SHARED_SQL}, {_STRUCT}"
_DETAIL_COLS = f"id, public_url, body_txt, body_html, document_date, created_at AS creation_date, updated_at AS updated_date, {SHARED_SQL}, {_STRUCT}"


def _row_to_item(r, *, with_body: bool) -> CohesionFinanceItem:
    d = dict(r)
    d["body_name"] = FUND_NAMES.get(d.get("body_code"))
    d["source_status"] = d.get("status")
    d["status"] = budget_status(d.get("status"))
    if not with_body:
        d["body_txt"] = None
        d["body_html"] = None
    return CohesionFinanceItem(**d)


def register_fund(*, slug: str, fund_code: str, fund_name: str, blurb: str, tag: str = "v2-funding") -> None:
    """Add list `GET /api/v2/funding/<slug>` + detail `GET /api/v2/funding/<slug>/{id}`."""

    @router.get(
        f"/{slug}",
        response_model=PaginatedResponse[CohesionFinanceItem],
        tags=[tag],
        summary=f"{fund_name} ({fund_code}) — 2021-2027 financial plan by programme",
        description=f"""**What it does**
Lists the 2021-2027 financial allocations of the **{fund_name} ({fund_code})**, one row per operational programme (CCI) and financial-allocation category. {blurb} Each row carries the Member State, programme title and status, lead DG, the year-by-year breakdown (2021-2027) and the total EU allocation, plus the 5 datapoints (`body_txt`/`body_html` on every item, unless `include_body=false`).

**When to use it**
To see how much {fund_code} money each Member State and programme is allocated and how it is profiled across the years. This is the allocation (planning) side.

**Input**
- `ms` — Member State ISO code (e.g. `PL`, `ES`, `DE`).
- `status` — `adopted`, the standard word; the source's own words (e.g. `Adopted by MS`) still filter, as a substring of `source_status`.
- `q` — substring on the programme title or the composed body.
- `min_amount_eur`, `max_amount_eur` — the total EU allocation in euros (`amount_eur`) at least / at most; `order=amount` (the default) lists the largest first.
- `limit` (default 50, max 200), `page` (1-indexed).

**Try it**
```
GET /api/v2/funding/{slug}
GET /api/v2/funding/{slug}?ms=ES
```

**You get back**
A `PaginatedResponse[CohesionFinanceItem]` envelope sorted by total allocation. Each item carries `id`, `public_url`, `document_date`, `creation_date`, the structured fields (`fund`, `ms`, `cci`, `cci_title`, `y2021`..`y2027`, `total`, ...) and `body_txt`/`body_html` (unless `include_body=false`). `status` is the standard word (`adopted`), the source's own beside it as `source_status` (until 29 Oct 2026 `status` held the source's word).

**Data freshness**
Synced weekly (Sunday 05:00 UTC) from the DG REGIO Cohesion Open Data Platform (`cohesiondata.ec.europa.eu`, dataset 9qee-iv7c).""",
    )
    def list_fund(  # noqa: ANN202
        request: Request,
        ms: Optional[str] = Query(None, description="Member State ISO code"),
        country: Optional[str] = Query(None, description="The Member State, ISO-2 (EL and GR, UK and GB are the same); the same as `ms`."),
        status: Optional[str] = Query(None, description="adopted (the standard status); any other text matches the source's own word (`source_status`) as a substring, e.g. `Adopted by MS`."),
        q: Optional[str] = Query(None, description="Substring on the programme title or body"),
        updated_from: Optional[datetime] = Query(None, description="Incremental sync: rows whose content changed at or after this time (updated_date)."),
        updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window; a bare date covers the whole day."),
        created_from: Optional[datetime] = Query(None, description="First recorded by Brubru on or after (ISO date or datetime, UTC)."),
        created_to: Optional[UpperBoundDatetime] = Query(None, description="First recorded by Brubru on or before; a bare date covers the whole day."),
        published: tuple = Depends(published_window),
        amounts: tuple = Depends(amount_range),
        order: Optional[str] = Query(None, description=f"amount: the largest allocation first (default) | {ORDERS_DOC}"),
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
    ) -> PaginatedResponse[CohesionFinanceItem]:
        where = ["fund = :fund"]
        params: dict = {"fund": fund_code}
        window = validate_window(created_from, created_to, updated_from, updated_to)
        if ms or country:
            # Both spellings: the CAP file writes Greece as EL and as GR (27 Oct 2026).
            where.append("upper(ms) = ANY(:ms)"); params["ms"] = both_styles(country or ms)
        if status:
            budget_status_filter(where, params, status)
        if q:
            where.append("(cci_title ILIKE :q OR body_txt ILIKE :q)"); params["q"] = f"%{q}%"
        sql_window(where, params, window, "created_at", "updated_at")
        published_sql(where, params, published, "document_date")
        amount_range_sql(where, params, amounts[0], amounts[1], "total")   # amount_eur (step 6b)
        where_sql = " AND ".join(where)
        order_sql = standard_order(order, "total DESC NULLS LAST, cci, id", published="document_date",
                                   created="created_at", updated="updated_at", amount="total DESC NULLS LAST, cci, id")

        total = db.execute(text(f"SELECT COUNT(*) FROM eu_cohesion_finances WHERE {where_sql}"), params).scalar() or 0
        params2 = {**params, "limit": limit, "offset": (page - 1) * limit}
        rows = db.execute(
            text(f"SELECT {_DETAIL_COLS if include_body else _LIST_COLS} FROM eu_cohesion_finances WHERE {where_sql} "
                 f"ORDER BY {order_sql} LIMIT :limit OFFSET :offset"), params2,
        ).mappings().all()
        items = [_row_to_item(r, with_body=include_body) for r in rows]
        return build_envelope(
            items, total=total, page=page, limit=limit,
            updated_from=window["updated_from"], updated_to=window["updated_to"],
            op_core_title=f"{fund_name} ({fund_code}) 2021-2027 financial plan",
            op_core_type="dataset", op_core_identifier=f"cohesiondata:9qee-iv7c:{fund_code}",
        )

    @router.get(
        f"/{slug}/{{row_id}}",
        response_model=CohesionFinanceItem,
        tags=[tag],
        summary=f"Look up one {fund_code} allocation row in full",
        description=f"""**What it does**
Returns one {fund_name} ({fund_code}) financial-plan row by its Brubru id, including the full `body_txt` + `body_html`.

**When to use it**
After locating a programme allocation via the list endpoint, fetch the full record (with the composed human-readable body).

**Input**
- `row_id` (path) — the `id` from the list endpoint.

**Try it**
```
GET /api/v2/funding/{slug}/123
```

**You get back**
A single `CohesionFinanceItem` with `body_txt` + `body_html` populated, or HTTP 404 with `reason_code: not_found`.

**Data freshness**
Same weekly sync as the list endpoint.""",
    )
    async def get_fund_row(  # noqa: ANN202
        row_id: int = Path(..., ge=0, le=PK_MAX, description="Brubru row id from the list endpoint"),
        user: User = Depends(api_user_with_rate_limit),
        db: Session = Depends(get_db),
    ) -> CohesionFinanceItem:
        r = db.execute(
            text(f"SELECT {_DETAIL_COLS} FROM eu_cohesion_finances WHERE id = :id AND fund = :fund"),
            {"id": row_id, "fund": fund_code},
        ).mappings().fetchone()
        if not r:
            raise HTTPException(status_code=404, detail={"reason_code": "not_found", "message": f"No {fund_code} row with id {row_id}"})
        return _row_to_item(r, with_body=True)
    get_fund_row.brubru_item_key = (fund_code.lower(), "cohesion_allocation")


# ---- Registered funds (one line per fund; built one at a time) ----
register_fund(
    slug="erdf", fund_code="ERDF",
    fund_name="European Regional Development Fund",
    blurb="The ERDF is the EU's largest cohesion instrument, co-financing regional "
          "competitiveness, innovation, the green and digital transition and connectivity.",
)
register_fund(
    slug="esf-plus", fund_code="ESF",
    fund_name="European Social Fund Plus",
    blurb="The ESF+ is the EU's main instrument for investing in people — employment, "
          "skills, social inclusion, and support for young people and children "
          "(Socrata fund code 'ESF').",
)
register_fund(
    slug="cohesion-fund", fund_code="CF",
    fund_name="Cohesion Fund",
    blurb="The Cohesion Fund supports Member States with a GNI per head below 90% of the "
          "EU average, financing trans-European transport networks and environment / "
          "climate infrastructure.",
)
register_fund(
    slug="jtf", fund_code="JTF",
    fund_name="Just Transition Fund",
    blurb="The JTF is the key instrument of the Just Transition Mechanism, supporting the "
          "territories most affected by the move to climate neutrality through economic "
          "diversification, reskilling and clean-energy investment.",
)
register_fund(
    slug="interreg", fund_code="INTERREG",
    fund_name="Interreg (European Territorial Cooperation)",
    blurb="Interreg funds cross-border, transnational and interregional cooperation "
          "programmes. Sourced from the dedicated Interreg allocation dataset "
          "(programme x strand), as it is barely present in the national-plan data.",
)
register_fund(
    slug="emfaf", fund_code="EMFAF",
    fund_name="European Maritime, Fisheries and Aquaculture Fund",
    blurb="The EMFAF supports the EU's common fisheries policy, the sustainable blue "
          "economy, and coastal and inland fishing communities.",
)
register_fund(
    slug="amif", fund_code="AMIF",
    fund_name="Asylum, Migration and Integration Fund",
    blurb="The AMIF (DG HOME) supports the common European asylum system, legal migration "
          "and integration, and returns. Shared-management allocations per Member State.",
)
register_fund(
    slug="isf", fund_code="ISF",
    fund_name="Internal Security Fund",
    blurb="The ISF (DG HOME) supports police cooperation, the fight against serious and "
          "organised crime and terrorism, and crisis management across Member States.",
)
