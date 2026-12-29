"""
EUR-Lex / Publications Office source — /api/v2/legislative/eur-lex/*.

Backend: the Publications Office Cellar (publications.europa.eu) + Brubru's
eu_laws mirror. Covers adopted EU legislation across the proposal's eight
groupings: identifiers & resolution, documents, search & summaries,
relationships & lifecycle, the Official Journal, citations, and vocabularies.

Structure contract: every endpoint uses the shared api_user_with_rate_limit
dependency (auth + scope + 60 req/min + per-call euro debit), returns the
canonical PaginatedResponse / typed model, and ships the plain-English
summary + 5-section Markdown description — identical to the v1 surface Jordi
reviewed.

LIVE endpoints delegate to the v1 handler functions (single source of truth
during v1+v2 coexistence); body cross-links are rewritten to the v2 path.
PROPOSED endpoints (resolve, xref, views, consolidated, summaries, lifecycle,
OJ) are implemented natively and land across the next checkpoints.
"""

from __future__ import annotations

from core.identifiers import PkInt
import json
import logging
import re
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from api.v1._date_bounds import UpperBoundDatetime
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.database import get_db
from models.eu_law import EULaw
from models.legislative_train import LegislativeCarriage
from models.user import User
from services.laws_in_force import in_force as in_force_rule

from api.v1 import laws as _v1_laws
from api.v1 import identify as _v1_identify
from api.v1 import legal_text as _v1_legal_text
from api.v1 import citations as _v1_citations
from api.v1 import cellar_discover as _v1_cellar
from api.v1._act_ids import require_act, require_celex, unavailable
from api.v1._body import body_threshold_param
from api.v1._deps import api_user_with_rate_limit
from core.body_sources import body_select
from api.v1._envelope import PaginatedResponse, build_envelope
from api.v1.laws import LawItem, LawTextResponse

logger = logging.getLogger(__name__)
from api.v1.identify import IdentifyResult
from api.v1.legal_text import (
    DefinedTermsResponse,
    RecitalArticleMapResponse,
    ResolveAliasesRequest,
    ResolveRefsRequest,
)
from api.v1.citations import VerifyCitationResponse
from api.v1.cellar_discover import CellarMetadata, CellarRecentItem, CellarRelation
from services.api_clients.cellar_sparql_client import CellarSPARQLClient
from services.identifiers.standard_identifier_resolver import recognise
from services.parsers.law_alias_resolver import find_alias_matches
from api.v1._pagination import stable
from api.v1._row_dates import row_updated

router = APIRouter(prefix="/eur-lex", tags=["v2-legislative-eur-lex"])

_V2_BASE = "/api/v2/legislative/eur-lex"

# CELEX shape: 5 digits + 1-2 type letters + 4 digits (+ optional consolidation suffix).
_CELEX_RE = re.compile(r"^[0-9]{5}[A-Z]{1,2}[0-9]{4}(\([0-9]+\))?$", re.IGNORECASE)


def _eurlex(celex: str) -> str:
    return f"https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{celex}"


def _law_created_at(db: Session, celex: str):
    """eu_laws.created_at for a CELEX (the 5th mandatory datapoint), or None.

    A CELEX can have several eu_laws rows (annexes share the parent's CELEX) and
    some carry a null created_at, so scan for the first non-null value rather
    than taking an arbitrary row.
    """
    try:
        for (cd,) in db.query(EULaw.created_at).filter(EULaw.celex == celex).all():
            if cd is not None:
                return cd
    except Exception:
        pass
    return None


async def _fill_bodies(items) -> None:
    """Concurrently fetch + inline body_txt/body_html (Cellar XHTML, EN) for list
    items that carry a .celex. Used by list endpoints when include_body=true.
    Failures per item degrade to null (no exception bubbles up)."""
    import asyncio
    from api.v1.citations import _fetch_cellar_xhtml, _strip_html_to_text

    async def _one(it):
        celex = getattr(it, "celex", None)
        if not celex:
            return
        try:
            html = await _fetch_cellar_xhtml(celex)
        except Exception:
            html = None
        if html:
            it.body_html = html
            it.body_txt = _strip_html_to_text(html)

    await asyncio.gather(*(_one(it) for it in items))


class _DataPoints(BaseModel):
    """The 5 mandatory Brubru v1 datapoints, mixed into every native v2 model
    so the response contract matches v1 (fields present, even when null)."""
    public_url: Optional[str] = Field(None, description="Citizen-facing canonical EU URL.")
    body_txt: Optional[str] = Field(None, description="Plain-text body (null when the resource has no inline body).")
    body_html: Optional[str] = Field(None, description="HTML body (null when the resource has no inline body).")
    document_date: Optional[date] = Field(None, description="The resource's document date, when applicable.")
    creation_date: Optional[datetime] = Field(None, description="When Brubru generated/ingested this (server time).")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


# ---------------------------------------------------------------------------
# law_xref cache (best-effort — endpoints work even if the table is absent)
# ---------------------------------------------------------------------------

_XREF_COLS = (
    "eli", "oj_reference", "procedure_ref", "resource_type", "in_force",
    "document_date", "eurovoc", "legal_basis", "authors", "relation_counts",
    "relation_total", "computed_at",
)


def _admin_asks_to_refresh(request: Request, user: User) -> bool:
    """Re-reading Cellar and rewriting the stored row, past the cache. For whoever runs the server, so it is not a public
    filter: any key could otherwise make the server redo work and spend Cellar's patience at will (register O201)."""
    return request.query_params.get("refresh", "").lower() in ("1", "true") and getattr(user, "role", None) == "admin"


def _read_law_xref(db: Session, celex: str) -> Optional[dict]:
    try:
        row = db.execute(
            text(f"SELECT {', '.join(_XREF_COLS)} FROM public.law_xref WHERE celex = :c"),
            {"c": celex},
        ).mappings().first()
        return dict(row) if row else None
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return None


def _held_in_force(db: Session, celex: str) -> Optional[bool]:
    """eu_laws.in_force of a law we hold: the one stored answer (refresh_eu_laws_in_force.py)."""
    row = db.query(EULaw.in_force).filter(EULaw.celex == celex).first()
    return row[0] if row else None


def _write_law_xref(db: Session, celex: str, data: dict) -> None:
    try:
        db.execute(
            text(
                """
                INSERT INTO public.law_xref
                    (celex, eli, oj_reference, procedure_ref, resource_type, in_force,
                     document_date, eurovoc, legal_basis, authors, relation_counts,
                     relation_total, computed_at)
                VALUES
                    (:celex, :eli, :oj, :proc, :rtype, :inforce, :ddate,
                     CAST(:eurovoc AS jsonb), CAST(:lb AS jsonb), CAST(:authors AS jsonb),
                     CAST(:rc AS jsonb), :rtotal, NOW())
                ON CONFLICT (celex) DO UPDATE SET
                    eli = EXCLUDED.eli, oj_reference = EXCLUDED.oj_reference,
                    procedure_ref = EXCLUDED.procedure_ref, resource_type = EXCLUDED.resource_type,
                    in_force = EXCLUDED.in_force, document_date = EXCLUDED.document_date,
                    eurovoc = EXCLUDED.eurovoc, legal_basis = EXCLUDED.legal_basis,
                    authors = EXCLUDED.authors, relation_counts = EXCLUDED.relation_counts,
                    relation_total = EXCLUDED.relation_total, computed_at = NOW()
                """
            ),
            {
                "celex": celex,
                "eli": data.get("eli"),
                "oj": data.get("oj_reference"),
                "proc": data.get("procedure_ref"),
                "rtype": data.get("resource_type"),
                "inforce": data.get("in_force"),
                "ddate": data.get("document_date"),
                "eurovoc": json.dumps(data.get("eurovoc") or []),
                "lb": json.dumps(data.get("legal_basis") or []),
                "authors": json.dumps(data.get("authors") or []),
                "rc": json.dumps(data.get("relation_counts") or {}),
                "rtotal": data.get("relation_total") or 0,
            },
        )
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


def _nativise_law_links(item: LawItem) -> LawItem:
    """Point a LawItem's cross-links at the v2 surface instead of v1."""
    if item.celex:
        item.text_url = f"{_V2_BASE}/laws/{item.celex}/text"
    return item


# ---------------------------------------------------------------------------
# Identifiers & resolution (PROPOSED — the crown jewels, native v2)
# Registered BEFORE /laws/{celex} so the literal /laws/resolve wins routing.
# ---------------------------------------------------------------------------

class ResolveResult(_DataPoints):
    input: str
    recognised_kind: Optional[str] = Field(None, description="Identifier type recognised from the input (celex, eli, ecli, oj, alias, oeil_ref, ...).")
    resolved_via: str = Field(..., description="How the CELEX was reached: celex | eli | alias | oeil | unresolved.")
    celex: Optional[str] = None
    eli: Optional[str] = None
    title: Optional[str] = None
    in_force: Optional[bool] = None
    canonical_url: Optional[str] = Field(None, description="Official EU URL for the resource.")
    brubru_url: Optional[str] = Field(None, description="The Brubru v2 endpoint for this law, when resolved to a CELEX.")


@router.get(
    "/laws/resolve",
    response_model=ResolveResult,
    summary="Find a law from any of its names or numbers",
    description="""**What it does**
Accepts any EU identifier — a CELEX, an ELI URI, an ECLI, a COM/OJ reference, an OEIL procedure reference, or a law nickname (GDPR, DSA, AI Act) — and normalises it to the canonical CELEX + ELI, with the recognised type and the matching Brubru endpoint. The productised join key: one identifier in, every other name out.

**When to use it**
When you hold one identifier and need the others, or before calling any CELEX-keyed endpoint with an input of unknown shape. Pairs with `/laws/{celex}/xref` for the full relationship graph.

**Input**
- `id` — the identifier or nickname (e.g. `GDPR`, `32016R0679`, `2021/0106(COD)`).

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/resolve?id=GDPR
GET /api/v2/legislative/eur-lex/laws/resolve?id=2021/0106(COD)
```

**You get back**
A `ResolveResult` with `input`, `recognised_kind`, `resolved_via` (celex/eli/alias/oeil), `celex`, `eli`, `title`, `in_force`, `canonical_url`, `brubru_url`. HTTP 422 (`reason_code: unresolved_identifier`) when nothing matches.

**Data freshness**
Live: pattern recognition + alias dictionary + one Cellar lookup for the ELI (cached to law_xref).""",
)
async def resolve_identifier(
    request: Request,
    id: str = Query(..., min_length=1, description="Any EU identifier or law nickname", example="GDPR"),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> ResolveResult:
    raw = id.strip()
    kind: Optional[str] = None
    canonical: Optional[str] = None
    brubru: Optional[str] = None
    celex: Optional[str] = None
    eli: Optional[str] = None
    via = "unresolved"

    match = recognise(raw)
    if match is not None:
        kind = match.kind.value
        canonical = match.canonical_url
        brubru = match.brubru_url

    # 1. Direct CELEX shape wins.
    if _CELEX_RE.match(raw):
        celex = raw.upper()
        via = "celex"
        kind = kind or "celex"
    # 2. ELI -> CELEX reverse lookup.
    elif kind and kind.lower() == "eli":
        eli = match.value if match else None
        try:
            async with CellarSPARQLClient() as client:
                celex = await client.get_celex_from_eli(eli or raw)
            if celex:
                via = "eli"
        except Exception:
            pass

    # 3. Law nickname (GDPR, AI Act, ...).
    if celex is None:
        try:
            aliases = find_alias_matches(raw)
            if aliases and aliases[0].celex:
                celex = aliases[0].celex
                via = "alias"
                kind = kind or "alias"
        except Exception:
            pass

    # 4. OEIL procedure reference -> carriage CELEX.
    if celex is None:
        try:
            car = (
                db.query(LegislativeCarriage)
                .filter(LegislativeCarriage.oeil_procedure_ref == raw)
                .first()
            )
            if car and car.celex_numbers:
                nums = list(car.celex_numbers or [])
                if nums:
                    celex = nums[0]
                    via = "oeil"
                    kind = kind or "oeil_ref"
        except Exception:
            pass

    title: Optional[str] = None
    in_force: Optional[bool] = None
    if celex:
        celex = celex.upper()
        cached = _read_law_xref(db, celex)
        if cached and cached.get("eli"):
            eli = eli or cached.get("eli")
            in_force = cached.get("in_force")
        else:
            try:
                async with CellarSPARQLClient() as client:
                    meta = await client.get_celex_metadata(celex, language="ENG")
                if meta:
                    eli = eli or meta.get("eli")
                    title = meta.get("title")
                    in_force = meta.get("in_force")
            except Exception:
                pass
        held = _held_in_force(db, celex)
        in_force = held if held is not None else in_force
        canonical = canonical or _eurlex(celex)
        brubru = f"{_V2_BASE}/laws/{celex}"

    if celex is None and match is None:
        raise HTTPException(
            status_code=422,
            detail={
                "error": f"Could not resolve {raw!r} to any EU identifier or law",
                "reason_code": "unresolved_identifier",
            },
        )

    return ResolveResult(
        input=raw,
        recognised_kind=kind,
        resolved_via=via,
        celex=celex,
        eli=eli,
        title=title,
        in_force=in_force,
        canonical_url=canonical,
        brubru_url=brubru,
        public_url=canonical or (_eurlex(celex) if celex else None),
        creation_date=datetime.utcnow(),
    )


# ---------------------------------------------------------------------------
# LEGISSUM summaries (PROPOSED, native). Registered BEFORE /laws/{celex} so the
# literal /laws/summaries wins routing.
# ---------------------------------------------------------------------------

class SummaryItem(_DataPoints):
    summary_id: Optional[str] = None
    celex: Optional[str] = None
    title: Optional[str] = None
    lsu_url: Optional[str] = Field(None, description="EUR-Lex Legislative Summary (LSU) view URL.")


def _lsu_url(celex: str) -> str:
    return f"https://eur-lex.europa.eu/legal-content/EN/LSU/?uri=CELEX:{celex}"


@router.get(
    "/laws/summaries",
    response_model=PaginatedResponse[SummaryItem],
    summary="Browse / search the LEGISSUM plain-language summaries of EU legislation",
    description="""**What it does**
Searches the LEGISSUM corpus — the Publications Office's plain-language "Summaries of EU legislation" that explain a directive or regulation in accessible prose. Returns matching summaries with the underlying CELEX and the EUR-Lex LSU view URL.

**When to use it**
When you want the human-readable summary of a law rather than its legal text — ideal for grounding a chatbot answer or briefing a non-lawyer.

**Input**
- `q` — free-text search over summary titles (optional).
- `limit` (1-200, default 50).

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/summaries?q=data%20protection
```

**You get back**
A `PaginatedResponse[SummaryItem]` (`summary_id` = slug, `celex`, `title`, `lsu_url`). Backed by the harvested LEGISSUM catalogue (`public.legissum_summaries`).

**Data freshness**
Read from the Publications Office repository (Cellar) on the warm tier: new and revised summaries arrive within a day. Older summaries collected from the EUR-Lex pages are kept.""",
)
def list_summaries(
    request: Request,
    q: Optional[str] = Query(None, description="Free-text search over summary titles"),
    chapter: Optional[str] = Query(None, description="Filter by chapter code (e.g. 03) or chapter title substring"),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    include_body: bool = Query(
        False,
        description=(
            "Return the summary prose itself (`body_txt` / `body_html`) on every "
            "item. Off by default because the summaries average ~7,700 characters, "
            "but without it the only route to the text is one detail call PER ITEM."
        ),
    ),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[SummaryItem]:
    clauses = []
    params: dict = {}
    if q:
        clauses.append("title ILIKE :q")
        params["q"] = f"%{q}%"
    if chapter:
        clauses.append("(chapter_code = :ch OR chapter_title ILIKE :chl)")
        params["ch"] = chapter
        params["chl"] = f"%{chapter}%"
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    total = 0
    rows = []
    try:
        total = int(db.execute(text(f"SELECT COUNT(*) FROM public.legissum_summaries {where}"), params).scalar() or 0)
        rows = db.execute(
            text(
                f"SELECT slug, title, celex, url, chapter_code, chapter_title, created_at, updated_at, "
                + body_select("legissum_summaries", include_body)
                + f" FROM public.legissum_summaries {where} ORDER BY title, slug LIMIT :lim OFFSET :off"
            ),
            {**params, "lim": limit, "off": (page - 1) * limit},
        ).mappings().all()
    except Exception:
        # A failed query must not read as "no rows": this hid an ORDER BY on a column the table does not have.
        logger.exception("[ERROR] LEGISSUM list query failed")
        try:
            db.rollback()
        except Exception:
            pass
        raise HTTPException(status_code=503, detail={"error": "The summaries could not be read. Try again.", "reason_code": "query_failed"})
    items = [
        SummaryItem(
            summary_id=r["slug"],
            celex=r["celex"],
            title=r["title"],
            lsu_url=r["url"],
            public_url=r["url"],
            # body_select() already aliased these to the contract's names, so the
            # physical column can be renamed without touching this mapper.
            body_txt=r["body_txt"],
            body_html=r["body_html"],
            # The row's own creation, not this response's. utcnow() here made
            # every one of the 4,457 summaries look minted on the spot.
            creation_date=r["created_at"],
            updated_date=row_updated(r),
        )
        for r in rows
    ]
    return build_envelope(
        items=items,
        total=total,
        page=page,
        limit=limit,
        coverage_complete=bool(total),
        op_core_title="LEGISSUM summaries of EU legislation",
        op_core_type="EU legislation summary",
        op_core_identifier=str(request.url),
    )


@router.get(
    "/laws/summaries/{summary_id}",
    response_model=SummaryItem,
    summary="One LEGISSUM summary by its identifier",
    description="""**What it does**
Returns one plain-language summary record. If the id is a CELEX, builds the EUR-Lex LSU view URL and resolves the title from Cellar; otherwise treats the id as a LEGISSUM reference.

**When to use it**
After `/laws/summaries` (or when you already hold a CELEX) to get the direct LSU link + title.

**Input**
- `summary_id` (path) — a CELEX (e.g. `32016R0679`) or a LEGISSUM reference.

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/summaries/32016R0679
```

**You get back**
A `SummaryItem` with `summary_id`, `celex`, `title`, `lsu_url`, `public_url`.

**Data freshness**
Live: URL construction + an optional Cellar title lookup for CELEX ids.""",
)
async def get_summary(
    summary_id: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> SummaryItem:
    sid = summary_id.strip()
    # The harvested catalogue (by slug, or by the CELEX it summarises). A database error is an
    # error: until 27 Dec 2026 it was swallowed and an item was made up from the input.
    row = db.execute(
        text(
            "SELECT slug, title, celex, url, created_at, "
            + body_select("legissum_summaries", True)
            + " FROM public.legissum_summaries WHERE slug = :s OR celex = :s LIMIT 1"
        ),
        {"s": sid},
    ).mappings().first()
    if row:
        return SummaryItem(
            summary_id=row["slug"],
            celex=row["celex"],
            title=row["title"],
            lsu_url=row["url"],
            public_url=row["url"],
            body_txt=row["body_txt"],
            body_html=row["body_html"],
            creation_date=row["created_at"],
            updated_date=row_updated(row),
        )
    detail = {"error": f"No summary {sid[:80]} in the catalogue", "reason_code": "not_found",
              "resource": "summary", "id": sid[:80]}
    if _CELEX_RE.match(sid):
        detail["lsu_url"] = _lsu_url(sid.upper())  # where EUR-Lex would publish one
    raise HTTPException(status_code=404, detail=detail)


# ---------------------------------------------------------------------------
# Documents & search (LIVE — delegate to v1)
# ---------------------------------------------------------------------------

@router.get(
    "/laws",
    response_model=PaginatedResponse[LawItem],
    summary="Search adopted EU legislation with full text",
    description="""**What it does**
Full-text search over Brubru's mirror of adopted EU legislation (28,393 regulations, directives and decisions with full text on 10 December 2026, loaded from the Publications Office and growing every day from the Official Journal). Each row carries the CELEX legal identifier, document type, title + subject matter, policy area, publication date, and the EUR-Lex canonical URL.

**When to use it**
To find specific acts ("the AI Act"), enumerate laws by topic, or feed a partner integration the live adopted-legislation corpus. Each row carries the act's text once Brubru has fetched it from Cellar; an act still in the fetch queue (new acts first, 300 every 6 hours) has null `body_txt` and `body_html` until then. For procedures still in negotiation, use the Legislative Observatory source at `/api/v2/legislative/oeil/procedures`.

**Input**
- `q` — full-text search on title + subject matter (PostgreSQL TSVECTOR).
- `celex` — exact match on the legal identifier.
- `doc_type` — `regulation` / `directive` / `decision` / `recommendation` / `opinion` / ...
- `policy_area` — EuroVoc domain, by number (`52`), label (`52 ENVIRONMENT`) or name (`environment`).
- `include_body` — default true; false pages the corpus for metadata only.
- `published_from`, `published_to` — adoption-date bounds (YYYY-MM-DD).
- `updated_from`, `updated_to` — when the law's record last changed (incremental sync).
- `created_from`, `created_to` — when Brubru first stored the law (`creation_date`); a bare date as `created_to` covers the whole day.
- `sector`, `year`, `number`, `document_type`: the parts of the CELEX. Every law here is a legal act, CELEX sector `3`. `sector=3&year=2024&document_type=R` lists 2024 regulations; `document_type` takes the descriptor (`R`, `L`, `D`, `H`...) or its EUR-Lex label (`regulation`). A corrigendum carries its act's descriptor, so `document_type=R` lists the corrections of regulations too (`corrected_act` names their act).
- `alias`: a name or acronym from Brubru's curated list (`GDPR`, `Digital Services Act`), exact and case-insensitive. A name that belongs to a proposal finds nothing here, since a proposal is not yet a law: look in `/api/v2/legislative/oeil/procedures`. The list is short, so search by name with `q`.
- `author`: creating body (`COM`, `CONSIL`, `EP`, `SANTE`...). `in_force`: `true` or `false` (false: not yet or no longer in force). `procedure`: `2021/0106` (a type such as `(COD)` and a trailing letter are accepted). `corrects`: a CELEX, returns its corrigenda.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v2/legislative/eur-lex/laws?q=AI%20Act&limit=10
GET /api/v2/legislative/eur-lex/laws?doc_type=regulation&policy_area=environment&published_from=2024-01-01
GET /api/v2/legislative/eur-lex/laws?sector=3&year=2024&document_type=R&in_force=true&include_body=false
GET /api/v2/legislative/eur-lex/laws?alias=GDPR
GET /api/v2/legislative/eur-lex/laws?corrects=32016R0679
```

**You get back**
A `PaginatedResponse[LawItem]` envelope. Each item carries `id`, `celex`, `title`, `doc_type`, `adopted_on`, `oj_reference` (the Official Journal citation as the acts cite it: `OJ L 119, 4.5.2016, p. 1`, or `OJ L, 2025/40, 22.1.2025` since 1 October 2023); what the CELEX states: `sector`, `sector_name`, `year`, `number`, `document_type_code`, `document_type` (EUR-Lex's label), `corrected_act` (for a corrigendum); Brubru's curated `alias` and `acronym`; the Publications Office's metadata: `authors[]`, `in_force`, `eli`, `entry_into_force[]`, `application_dates[]`, `effect_dates[]`, `procedures[]`; then `policy_area` (the EuroVoc domain), `eurovoc[]` (the act's EuroVoc descriptors, as the Publications Office indexed it), `legal_basis[]` (what the law is adopted under, as EU acts cite it: Treaty articles such as `Article 114 TFEU` first, then the acts it implements or is based on, from the Publications Office), `eurlex_url`, `text_url`, `body_txt` and `body_html` (the act's text, stored from Cellar; `include_body=false` omits them; a list page leaves out a text over 5,000,000 characters, which the law's own URL serves, and `body_withheld` says so), plus the 5 envelope-level datapoints.

`doc_type` is Brubru's normalised family (from the document's own heading); `document_type` is the official label of the CELEX descriptor. They agree on nearly every law; where a CELEX letter and a heading differ (an act headed "Decision" filed under another descriptor), filter on the one you mean.

The metadata comes from the LEG_2026-10 export (11 Oct 2026) for the laws it holds and from Cellar for the others (16 Oct 2026); procedures also from Brubru's Legislative Observatory data. `in_force` is checked daily against Cellar: false once the end of validity has passed, true from the entry-into-force date while it has not, otherwise the Publications Office's flag, null where neither answers. Dates are split by the type the Publications Office gives them and served as it states them; its placeholder dates are left out. Acts the daily Official Journal sync adds later (every sector-3 act of the OJ L series with an English text; a corrigendum of another language version only is not in this English corpus) carry the CELEX parts and this metadata from the day they are added; a field the Publications Office publishes later is filled then (any empty field within a week of the act's addition, the authors and ELI within 30 days), without moving `updated_date`, and `in_force` is checked daily.

**Data freshness**
Synced every 6 hours (00:00 / 06:00 / 12:00 / 18:00 UTC, hot tier) from EUR-Lex RSS feeds + Cellar SPARQL sector-3.""",
)
async def list_laws(
    request: Request,
    q: Optional[str] = Query(None, description="Full-text search (title + subject matter)"),
    celex: Optional[str] = Query(None, description="Exact CELEX filter"),
    doc_type: Optional[str] = Query(None, description="Document type (regulation, directive, decision, ...)"),
    policy_area: Optional[str] = Query(None, description="EuroVoc domain: number (52), label (52 ENVIRONMENT) or name (environment)"),
    published_from: Optional[date] = Query(None, description="Adoption date >= value (YYYY-MM-DD)"),
    published_to: Optional[date] = Query(None, description="Adoption date <= value (YYYY-MM-DD). Preferred name."),
    published_end: Optional[date] = Query(None, description="Older name of `published_to`, kept for existing integrations. 422 if it conflicts."),
    updated_from: Optional[datetime] = Query(None, description="Incremental sync lower bound (updated_at >= value)."),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Incremental sync upper bound (updated_at <= value)."),
    updated_end: Optional[UpperBoundDatetime] = Query(None, description="Older name of `updated_to`, kept for existing integrations."),
    created_from: Optional[datetime] = Query(None, description="First stored by Brubru on or after (ISO date or datetime; UTC when no zone). Matches `creation_date`."),
    created_to: Optional[UpperBoundDatetime] = Query(None, description="First stored by Brubru on or before; a bare date covers the whole day."),
    include_orphans: bool = Query(False, description="Include rows with no CELEX (orphaned annexes). Default false."),
    include_body: bool = Query(True, description="Include each row's body_txt and body_html, stored from Cellar. Pass false to page the corpus for metadata only."),
    sector: Optional[str] = Query(None, description="CELEX sector: `3`, legal acts, the only sector this corpus holds (another sector returns no law)."),
    year: Optional[int] = Query(None, ge=1900, le=2100, description="The year in the CELEX (e.g. 2024)"),
    number: Optional[int] = Query(None, ge=1, description="The number in the CELEX (e.g. 1689 for the AI Act)"),
    document_type: Optional[str] = Query(None, description="CELEX descriptor (R, L, D, E...) or its EUR-Lex label (regulation, directive, ...)"),
    alias: Optional[str] = Query(None, description="Common name or acronym, exact and case-insensitive (GDPR, Digital Services Act)"),
    author: Optional[str] = Query(None, description="Creating body, Publications Office code: COM, CONSIL, EP, or a department such as SANTE"),
    in_force: Optional[bool] = Query(None, description="true: in force (see `in_force` on the item); false: not in force. Laws whose metadata carries no flag match neither."),
    procedure: Optional[str] = Query(None, description="Interinstitutional procedure number, YYYY/NNNN (2021/0106 or 2021/0106(COD))"),
    corrects: Optional[str] = Query(None, description="A CELEX: returns the corrigenda of that act"),
    limit: int = Query(50, ge=1, le=100, description="Items per page (default 50, max 100)"),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[LawItem]:
    # Bodies are stored (migration 269), so they come from the row. This used to default
    # to false, fetch live from Cellar and cap the page to 10 when true, while v1 served
    # the stored body whatever was asked: a caller sending include_body=true got 10 rows.
    resp = await _v1_laws.list_laws(
        request,
        q=q,
        celex=celex,
        doc_type=doc_type,
        policy_area=policy_area,
        published_from=published_from,
        published_to=published_to,
        published_end=published_end,
        updated_from=updated_from,
        updated_to=updated_to,
        updated_end=updated_end,
        created_from=created_from,
        created_to=created_to,
        include_orphans=include_orphans,
        include_body=include_body,
        sector=sector,
        year=year,
        number=number,
        document_type=document_type,
        alias=alias,
        author=author,
        in_force=in_force,
        procedure=procedure,
        corrects=corrects,
        limit=limit,
        page=page,
        user=user,
        db=db,
    )
    for it in resp.data:
        _nativise_law_links(it)
    return resp


@router.get(
    "/laws/{celex}",
    response_model=LawItem,
    summary="Look up one adopted EU law by its legal identifier",
    description="""**What it does**
Returns one adopted EU law identified by its CELEX (the EU's stable legal identifier, e.g. `32024R1689` for the AI Act): its metadata and its stored text (`body_txt`, `body_html`), the same item the list returns.

**When to use it**
To read one law by its identifier. The item carries the stored text when Brubru has fetched it from Cellar (null while the act waits in the fetch queue); `/api/v2/legislative/eur-lex/laws/{celex}/text` reads the text live from Cellar instead.

**Input**
- `celex` (path) — the EU legal identifier. Case-insensitive; uppercased internally. Format: 5 digits + 1-2 letters + 4 digits (e.g. `32024R1689`, `52026PC0321`).

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32024R1689
GET /api/v2/legislative/eur-lex/laws/32016R0679
```

**You get back**
A `LawItem` with `celex`, `title`, `doc_type`, `adopted_on`, `oj_reference`, what the CELEX states (`sector`, `year`, `number`, `document_type`, `corrected_act`...), `alias` and `acronym`, the Publications Office's metadata (`authors[]`, `in_force`, `eli`, `entry_into_force[]`, `application_dates[]`, `effect_dates[]`, `procedures[]`), `policy_area`, `legal_basis[]` (what the law is adopted under, as EU acts cite it: Treaty articles such as `Article 114 TFEU` first, then the acts it implements or is based on, from the Publications Office), `eurlex_url`, `text_url`, `body_txt` and `body_html`, plus the 5 envelope-level datapoints; the list route describes each field. HTTP 404 with `reason_code: not_found` if the CELEX isn't in our mirror.

**Data freshness**
Synced every 6 hours (hot tier) from EUR-Lex RSS feeds + Cellar SPARQL sector-3.""",
)
async def get_law_detail(
    celex: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> LawItem:
    item = await _v1_laws.get_law_detail(celex, user=user, db=db)
    return _nativise_law_links(item)


@router.get(
    "/laws/{celex}/text",
    response_model=LawTextResponse,
    summary="Full text of one adopted EU law — plain text or XHTML",
    description="""**What it does**
Returns the full text of one adopted EU law identified by its CELEX: the text Brubru stores for every law, the same `body_txt` (or, with `format=xml`, `body_html`) that the list and the single-law route serve. Only a law published in the last hours, whose text is not stored yet, is read live from the Publications Office (Cellar, `publications.europa.eu/resource/celex/{celex}`), with the page's hidden header left out.

**When to use it**
When you need the legal text alone, without the metadata: for citation, full-text analysis, or feeding a downstream LLM context. It is also the way to the text of the few laws a list page leaves out for their size (`body_withheld`).

**Input**
- `celex` (path) — EU legal identifier (case-insensitive).
- `format` — `plain` (default: the plain text) or `xml` (the XHTML as Cellar serves it).

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32024R1689/text
GET /api/v2/legislative/eur-lex/laws/32016R0679/text?format=xml
```

**You get back**
A `LawTextResponse` with `celex`, `title`, `doc_type`, `adopted_on`, `format`, `content` (the text), `content_length`, `eurlex_url`, plus the 5 envelope-level datapoints (`body_txt` mirrors `content` when format=plain, `body_html` when format=xml).

**Data freshness**
The stored text, read from Cellar for every law (all 30,868 on 20 October 2026) and for a new law within hours of its publication. A published act's text does not change; a correction is a separate CELEX (a corrigendum).""",
)
async def get_law_text(
    celex: str,
    format: str = Query("plain", pattern="^(plain|xml)$"),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> LawTextResponse:
    return await _v1_laws.get_law_text(celex, format=format, user=user, db=db)


# ---------------------------------------------------------------------------
# Legal-text intelligence on one act (LIVE — delegate to v1 legal-text)
# ---------------------------------------------------------------------------

@router.get(
    "/laws/{celex}/recital-article-map",
    response_model=RecitalArticleMapResponse,
    summary="Recital-to-article semantic mapping — which recitals explain each article",
    description="""**What it does**
For a given EU law, returns a mapping of each article to its top-3 most semantically related recitals, computed via TF-IDF cosine similarity over the act's preamble + body. Jump from "article 22" to the recitals that explain the drafter's intent.

**When to use it**
When interpreting a specific article and you need its explanatory recitals automatically — especially for GDPR / DSA / AI Act, where the preamble runs to hundreds of recitals.

**Input**
- `celex` (path) — legal identifier.

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32025R2149/recital-article-map
```

**You get back**
A `RecitalArticleMapResponse` with `celex`, `map` (article -> [recital, score] list), `public_url`, `creation_date`. HTTP 404 (`reason_code: not_found`) when the cache hasn't been computed for this CELEX (Formex XML is not deployed to production — use `/laws/{celex}/text`).

**Data freshness**
Cached deterministically; the underlying text doesn't change after adoption.""",
)
def recital_article_map(
    celex: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> RecitalArticleMapResponse:
    return _v1_legal_text.recital_article_map(celex, user=user, db=db)


@router.get(
    "/laws/{celex}/defined-terms",
    response_model=DefinedTermsResponse,
    summary="Legal definitions from one EU act — terms the law itself defines authoritatively",
    description="""**What it does**
Extracts the formal definitions article (typically Article 3 or 4) from an EU law — each defined term and its definition text. By default it reads the **latest consolidated version**, so definitions added or rewritten by later amendments are included.

**When to use it**
When you need to know exactly how a law defines terms like "very large online platform" (DSA), "AI system" (AI Act), "personal data" (GDPR) without reading the full text. Critical for compliance scope analysis.

**Input**
- `celex` (path) — legal identifier of the base act.
- `version` (query, default `latest`) — `latest` reads the newest consolidated text; `original` reads the act as adopted.
- `body_threshold` (default 500) — minimum body chars for `has_body=true`.

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32024R1689/defined-terms
GET /api/v2/legislative/eur-lex/laws/32024R1689/defined-terms?version=original
```

**You get back**
A `DefinedTermsResponse` with `celex`, `terms` (term -> definition), `version_requested`, `version_used`, `source_celex` (the consolidated version read, e.g. `02024R1689-20260727`), `version_date`, `source_url`, `fallback_reason`, `has_body`, `body_html`, `body_txt`, plus the 5 envelope-level datapoints.

**Data freshness**
Definitions change when an act is amended. The latest consolidated version is looked up in Cellar (refreshed every six hours) and definitions are cached per consolidated version. An act with no consolidation is answered from its original text, and `fallback_reason` says so.""",
)
def defined_terms(
    celex: str,
    version: str = Query("latest", pattern="^(latest|original)$",
                         description="`latest` (default): the newest consolidated text. `original`: the act as adopted."),
    body_threshold: int = Depends(body_threshold_param),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> DefinedTermsResponse:
    return _v1_legal_text.defined_terms(
        celex, version=version, body_threshold=body_threshold, user=user, db=db
    )


@router.post(
    "/resolve-references",
    summary="Resolve inline EU legal citations in free text — extract every embedded reference",
    description="""**What it does**
Scans a block of free text and extracts every embedded EU legal citation (e.g. "Article 7 of Regulation (EU) 2024/1234"), returning a structured list with the matched legal identifier and canonical EUR-Lex URL. Pass `annotate_html=true` to receive the original text with each citation wrapped in an `<a href=...>` link.

**When to use it**
Auto-link EU citations in briefings, opinion pieces, AI-generated answers, or Word-to-HTML conversion. Idempotent; POST is used only because the request body carries free text.

**Input**
JSON body: `{ "text": "<free text>", "annotate_html": false }`.

**Try it**
```
POST /api/v2/legislative/eur-lex/resolve-references
{ "text": "Article 5 of Regulation (EU) 2022/2065 prohibits..." }
```

**You get back**
With `annotate_html=false`: `{ refs: [{ alias, celex, url, public_url, ... }], + envelope datapoints }`. With `annotate_html=true`: `{ html: "<text with inserted links>" }`.

**Data freshness**
Live pass-through (regex extraction + URL composition; no upstream call).""",
)
def resolve_references(
    payload: ResolveRefsRequest,
    user: User = Depends(api_user_with_rate_limit),
):
    return _v1_legal_text.resolve_references(payload, user=user)


@router.post(
    "/resolve-aliases",
    summary="Resolve human names of EU laws (GDPR, DSA, AI Act, CBAM, ...) to their legal identifiers",
    description="""**What it does**
Scans free text for known human names of EU laws — GDPR, DSA, AI Act, CBAM, DORA, Solvency II, CRR, MiFID II, and 680+ more aliases — and returns each match with its legal identifier, canonical title, and the character offset where it was matched.

**When to use it**
When your users type "GDPR" but you need `32016R0679` to feed into other endpoints. Pairs with `/resolve-references` (which catches the formal "Regulation (EU) 2016/679" form).

**Input**
JSON body: `{ "text": "<free text>" }`.

**Try it**
```
POST /api/v2/legislative/eur-lex/resolve-aliases
{ "text": "Comparing GDPR and the AI Act on automated decisions" }
```

**You get back**
`{ aliases: [{ alias, celex, full_title, start, end, public_url, ... }], + envelope datapoints }`.

**Data freshness**
Live pass-through (regex match against a curated 680+ alias dictionary).""",
)
def resolve_aliases(
    payload: ResolveAliasesRequest,
    user: User = Depends(api_user_with_rate_limit),
):
    return _v1_legal_text.resolve_aliases(payload, user=user)


# ---------------------------------------------------------------------------
# Identifiers & citation verification (LIVE — delegate to v1)
# ---------------------------------------------------------------------------

@router.get(
    "/identify",
    response_model=IdentifyResult,
    summary="Recognise any single EU identifier — legal IDs, case-law IDs, DOIs, ISBNs, OJ refs",
    description="""**What it does**
Hand it any EU standard identifier (CELEX, ECLI, ELI, ISBN, ISSN, DOI, OJ reference, catalogue number, authority URI, EuroVoc URI) and get back its recognised type, the canonical EU URL, the matching Brubru endpoint, and a ShowVoc deep-link.

**When to use it**
When you have an identifier of unknown type and want one call that says "this is an X, here's where to find it".

**Input**
- `q` — the identifier string.

**Try it**
```
GET /api/v2/legislative/eur-lex/identify?q=32016R0679
GET /api/v2/legislative/eur-lex/identify?q=ECLI:EU:C:2014:317
```

**You get back**
An `IdentifyResult` with `kind`, `value`, `canonical_url`, `brubru_url`, `showvoc_url`, `parts`. HTTP 422 (`reason_code: unknown_identifier`) if no type matches.

**Data freshness**
Live pass-through (pure pattern recognition; no upstream call).""",
)
async def identify_one(
    request: Request,
    q: str = Query(..., min_length=1, description="Identifier string", example="32016R0679"),
    user: User = Depends(api_user_with_rate_limit),
) -> IdentifyResult:
    return await _v1_identify.identify_one(request, q=q, user=user)


@router.get(
    "/identify/scan",
    response_model=PaginatedResponse[IdentifyResult],
    summary="Scan free text and extract every embedded EU identifier — list of recognised matches",
    description="""**What it does**
Scans any free-text string and returns every embedded EU standard identifier it recognises — CELEX, ECLI, ELI, ISBN, ISSN, DOI, OJ refs, catalogue numbers — each as a fully-resolved match.

**When to use it**
When you have a chunk of free text (an article, an email, a chat message) and want every identifier in it extracted + resolved in one call.

**Input**
- `text` — the free-text string to scan (min 2 chars).

**Try it**
```
GET /api/v2/legislative/eur-lex/identify/scan?text=See%20Regulation%20(EU)%202016/679%20and%20Directive%202002/58/EC.
```

**You get back**
A `PaginatedResponse[IdentifyResult]` — each item is one match (same shape as `/identify`).

**Data freshness**
Live pass-through (pure pattern recognition).""",
)
async def identify_scan(
    request: Request,
    text: str = Query(..., min_length=2, description="Free text to scan", example="See Regulation (EU) 2016/679 and Directive 2002/58/EC."),
    user: User = Depends(api_user_with_rate_limit),
) -> PaginatedResponse[IdentifyResult]:
    return await _v1_identify.identify_scan(request, text=text, user=user)


@router.get(
    "/verify-citation/{ref:path}",
    response_model=VerifyCitationResponse,
    summary="Verify any EU legal reference — confirm it exists + return its full text and dates",
    description="""**What it does**
Given any EU legal reference, tells you whether it points at a real document on EUR-Lex / OEIL, and returns the canonical URLs plus the document's body and dates. Accepts CELEX (`32024R1689`), COM number (`COM(2021) 206`, auto-converted to CELEX), or OEIL procedure (`2021/0106(COD)`).

**When to use it**
Ground your own AI's citations, validate a regulatory feed, or detect hallucinated legal-identifier numbers before showing them to users.

**Input**
- `ref` (path) — the reference (URL-encoded if it contains spaces or parentheses).

**Try it**
```
GET /api/v2/legislative/eur-lex/verify-citation/32016R0679
```

**You get back**
A `VerifyCitationResponse` with `data` (`VerifyCitationItem`): `ref`, `kind`, `status` (ok/broken/unknown), `public_url`, `resolved_url`, `http_status`, `body_txt`, `body_html`, `creation_date`, `document_date`.

**Data freshness**
Cached 30 days on success, 24h on broken refs, 1h on transient errors; body fetched from Cellar XHTML on first call.""",
)
async def verify_citation(
    request: Request,
    ref: str = Path(..., description="The reference to verify (URL-encoded if it contains spaces or parentheses)"),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> VerifyCitationResponse:
    return await _v1_citations.verify_citation(request, ref=ref, user=user, db=db)


# ---------------------------------------------------------------------------
# Cellar live discovery, relationships & manifestations (LIVE — delegate)
# ---------------------------------------------------------------------------

@router.get(
    "/recent",
    response_model=PaginatedResponse[CellarRecentItem],
    summary="Recently published EU acts (live from the Publications Office)",
    description="""**What it does**
Live discovery of EU acts published in a date range, queried directly against the Publications Office Cellar SPARQL endpoint — covers the full corpus (incl. case law + proposals not in the local `eu_laws` mirror). Metadata-only by default; pass `include_body=true` for a concurrent body fetch (limit capped at 10).

**When to use it**
Daily polling of newly-published acts, sector-scoped discovery, or "what landed on EUR-Lex since date X".

**Input**
- `published_from` (required), `published_to` (defaults today).
- `sectors` — comma-separated CELEX sector codes (e.g. `3,5`).
- `language` — ISO-3 (default ENG).
- `limit` (1-200, default 50; forced <=10 with include_body), `page`, `include_body`.

**Try it**
```
GET /api/v2/legislative/eur-lex/recent?published_from=2026-05-01&sectors=3&limit=20
```

**You get back**
Paginated `CellarRecentItem` rows; each `public_url` deep-links to EUR-Lex.

**Data freshness**
Live SPARQL pass-through; Cellar publishes throughout the day.""",
)
async def recent(
    request: Request,
    published_from: date = Query(..., description="Lower bound (YYYY-MM-DD)", example="2026-05-01"),
    published_to: Optional[date] = Query(None, description="Upper bound (YYYY-MM-DD); defaults to today"),
    sectors: Optional[str] = Query(None, description="Comma-separated CELEX sector codes (e.g. '3,5')"),
    language: str = Query("ENG", description="ISO-3 language code (uppercase) for titles"),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    include_body: bool = Query(False, description="If true, fetch each row's Cellar XHTML body (limit capped at 10)."),
    user: User = Depends(api_user_with_rate_limit),
) -> PaginatedResponse[CellarRecentItem]:
    return await _v1_cellar.recent_cellar_acts(
        request,
        published_from=published_from,
        published_to=published_to,
        sectors=sectors,
        language=language,
        limit=limit,
        page=page,
        include_body=include_body,
        user=user,
    )


@router.get(
    "/laws/{celex}/cellar",
    response_model=CellarMetadata,
    summary="Live Publications Office metadata for one act — title, ELI, in-force, languages, EuroVoc",
    description="""**What it does**
Live fetch of full metadata for any EU act by CELEX from the Publications Office Cellar SPARQL graph — title, ELI URI, resource type, in-force status, validity dates, available languages, and EuroVoc subject concepts. Wider coverage than the `eu_laws`-backed `/laws/{celex}` (spans the full corpus incl. case law).

**When to use it**
When `/laws/{celex}` returns 404 (the act is outside Brubru's local mirror) or you need the live in-force flag + language list. Higher latency than the local cache (~2-3s vs ~50ms).

**Input**
- `celex` (path) — legal identifier.
- `language` (query, default ENG) — ISO-3 for the returned title.

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32016R0679/cellar
```

**You get back**
A `CellarMetadata` object with `celex`, `work_uri`, `title`, `document_date`, `eli`, `resource_type_label`, `in_force`, validity dates, `available_languages[]`, `eurovoc_concepts[]`, plus envelope datapoints.

**Data freshness**
Live pass-through (no cache; hits Cellar SPARQL on every request).""",
)
async def cellar_metadata(
    request: Request,
    celex: str = Path(..., description="CELEX number, e.g. 32016R0679"),
    language: str = Query("ENG", description="ISO-3 language code (uppercase) for titles"),
    user: User = Depends(api_user_with_rate_limit),
) -> CellarMetadata:
    return await _v1_cellar.cellar_celex_metadata(request, celex=require_celex(celex), language=language, user=user)


@router.get(
    "/laws/{celex}/relationships",
    response_model=PaginatedResponse[CellarRelation],
    summary="Acts that amend, repeal, or are amended by an act — the legal-relationship graph",
    description="""**What it does**
Returns the directed legal-relationship graph around one CELEX: outgoing edges (this act amends / repeals / is based on …) and incoming edges (other acts that amend / repeal / cite this one). The envelope also carries the parent act's body so you don't need a second round-trip.

**When to use it**
Render an amendment tree, find every act that cites or supersedes a law, or drive an "is this still in force, or amended by X?" check.

**Input**
- `celex` (path).

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32025R2158/relationships
```

**You get back**
A paginated envelope of `CellarRelation` edges (`relation`, `related_celex`, `direction`) + the parent act's body in the envelope-level fields.

**Data freshness**
Live SPARQL pass-through.""",
)
async def relationships(
    request: Request,
    celex: str = Path(...),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CellarRelation]:
    return await _v1_cellar.cellar_celex_relationships(request, celex=celex, user=user, db=db)


@router.get(
    "/laws/{celex}/languages",
    summary="Every language version + download format of an EU act — direct download URLs",
    description="""**What it does**
Returns every `(language, format, URL)` tuple for one EU act from the Cellar metadata graph — up to 24 EU languages x multiple formats (FMX4 structured XML, XHTML, PDF/A, DOCX).

**When to use it**
When you need a specific-language or specific-format version of an act for a downstream parser or translation memory.

**Input**
- `celex` (path).

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32016R0679/languages
```

**You get back**
A JSON object with `languages[]`, `manifestations[]` (each `language`, `format`, `url`), plus envelope datapoints.

**Data freshness**
Live SPARQL pass-through.""",
)
async def languages(
    request: Request,
    celex: str = Path(...),
    user: User = Depends(api_user_with_rate_limit),
) -> dict:
    return await _v1_cellar.cellar_celex_languages(request, celex=celex, user=user)


# ---------------------------------------------------------------------------
# Cross-reference graph (PROPOSED — the crown jewel, native v2 + law_xref cache)
# ---------------------------------------------------------------------------

class XrefResult(BaseModel):
    celex: str
    eli: Optional[str] = None
    oj_reference: Optional[str] = None
    procedure_ref: Optional[str] = Field(None, description="The OEIL procedure that produced this act (reverse-looked-up from legislative carriages).")
    resource_type: Optional[str] = None
    in_force: Optional[bool] = None
    document_date: Optional[date] = None
    eurovoc: list = Field(default_factory=list, description="EuroVoc subject concepts attached to the work.")
    legal_basis: list = Field(default_factory=list)
    authors: list = Field(default_factory=list)
    relation_counts: dict = Field(default_factory=dict, description="Edge counts keyed by '{relation}:{direction}' (e.g. 'amendment:incoming').")
    relation_total: int = 0
    eurlex_url: Optional[str] = None
    cached: bool = Field(False, description="True when served from the law_xref cache; false when freshly computed.")
    computed_at: Optional[datetime] = None
    # The 5 mandatory Brubru v1 datapoints.
    public_url: Optional[str] = Field(None, description="Citizen-facing EUR-Lex URL (alias of eurlex_url).")
    body_txt: Optional[str] = Field(None, description="Null — call /laws/{celex}/text for the body.")
    body_html: Optional[str] = Field(None, description="Null — call /laws/{celex}/text for the body.")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first ingested this CELEX (eu_laws.created_at).")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


@router.get(
    "/laws/{celex}/xref",
    response_model=XrefResult,
    summary="All the other names and links for one EU law",
    description="""**What it does**
Given one EU law's CELEX, returns every identifier and relationship the Publications Office holds for it: its ELI permalink, its Official Journal reference, the legislative procedure that produced it, its EuroVoc topics, its legal basis, whether it's still in force, and counts of the acts it repeals / amends / is cited by. The productised join key — the same data that backfills Brubru's law_xref table.

**When to use it**
When you have one identifier and need the others, or to join a law across EUR-Lex, OEIL and your own records. The backbone for citation, deduplication, and "show me the full context of this act". For the full edge list (not counts), call `/laws/{celex}/relationships`.

**Input**
- `celex` (path) — the real CELEX (call `/laws/resolve` first if you hold a different identifier).

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32016R0679/xref
```

**You get back**
An `XrefResult` with `celex`, `eli`, `oj_reference`, `procedure_ref`, `resource_type`, `in_force`, `document_date`, `eurovoc[]`, `legal_basis[]`, `relation_counts{}`, `relation_total`, `eurlex_url`, `cached`, `computed_at`. HTTP 404 (`reason_code: not_found`) if the CELEX is in neither Cellar nor the local mirror.

**Data freshness**
Cache-first: served from law_xref when present, else aggregated live from Cellar (metadata + relationships + EuroVoc) and written through to the cache.""",
)
async def law_xref(
    request: Request,
    celex: str = Path(..., description="CELEX number, e.g. 32016R0679"),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> XrefResult:
    celex = require_celex(celex)

    if not _admin_asks_to_refresh(request, user):
        # Look up created_at BEFORE the raw law_xref SELECT (ORM query after a
        # raw db.execute on the same session can come back empty).
        cd = _law_created_at(db, celex)
        # the law's own citation, not the cache's copy: the cache keeps what it read when it was computed, and
        # eu_laws.oj_reference was rewritten into one form on 17 Oct 2026 (GDPR's cache still said "L 119/1")
        live = db.query(EULaw.oj_reference).filter(EULaw.celex == celex).first()
        cached = _read_law_xref(db, celex)
        if cached:
            if live is not None:
                cached["oj_reference"] = live[0]
            held = _held_in_force(db, celex)
            if held is not None:
                cached["in_force"] = held
            return XrefResult(
                celex=celex,
                cached=True,
                eurlex_url=_eurlex(celex),
                public_url=_eurlex(celex),
                creation_date=cd,
                **cached,
            )

    meta: dict = {}
    rels: list = []
    eurovoc: list = []
    type_label: Optional[str] = None
    asked = True
    try:
        async with CellarSPARQLClient() as client:
            meta = await client.get_celex_metadata(celex, language="ENG", strict=True) or {}
            if meta:
                rels = await client.get_related_acts(celex, strict=True)
                eurovoc = await client.get_eurovoc_concepts(celex)
                if meta.get("resourceTypeUri"):
                    type_label = await client.resolve_resource_type(meta["resourceTypeUri"])
    except Exception:
        asked = False

    row = db.query(EULaw).filter(EULaw.celex == celex).first()
    if not asked and not row:
        raise unavailable("its cross-references")
    if not meta and not row:
        raise HTTPException(
            status_code=404,
            detail={"error": f"CELEX {celex} not found", "reason_code": "not_found", "resource": "law", "id": celex},
        )

    # Reverse-lookup the procedure that produced this act (best-effort).
    procedure_ref: Optional[str] = None
    try:
        car = (
            db.query(LegislativeCarriage)
            .filter(LegislativeCarriage.celex_numbers.contains([celex]))
            .first()
        )
        if car:
            procedure_ref = car.oeil_procedure_ref
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass

    # Bucket relationship edges by '{relation}:{direction}'.
    counts: dict = {}
    for r in rels:
        rel = (r.get("relation") or "").rstrip("/").split("/")[-1].split("#")[-1] or "related"
        direction = r.get("direction", "outgoing")
        counts[f"{rel}:{direction}"] = counts.get(f"{rel}:{direction}", 0) + 1

    doc_date: Optional[date] = None
    if meta.get("date"):
        try:
            doc_date = date.fromisoformat(meta["date"].split("T")[0])
        except (ValueError, AttributeError):
            doc_date = None
    if doc_date is None and row:
        doc_date = row.date

    result = {
        "eli": meta.get("eli"),
        "oj_reference": row.oj_reference if row else None,
        "procedure_ref": procedure_ref,
        "resource_type": type_label or (row.doc_type_normalized if row else None),
        "in_force": row.in_force if row is not None and row.in_force is not None else meta.get("in_force"),
        "document_date": doc_date,
        "eurovoc": eurovoc,
        "legal_basis": list(row.legal_basis or []) if row else [],
        "authors": [],
        "relation_counts": counts,
        "relation_total": len(rels),
    }
    if asked:          # a partial answer must not be cached as the act's cross-references
        _write_law_xref(db, celex, result)

    return XrefResult(
        celex=celex,
        cached=False,
        eurlex_url=_eurlex(celex),
        public_url=_eurlex(celex),
        computed_at=datetime.utcnow(),
        creation_date=row.created_at if row else None,
        updated_date=row_updated(row),
        **result,
    )


# ---------------------------------------------------------------------------
# Permanent links, lifecycle, consolidated (PROPOSED — native v2)
# ---------------------------------------------------------------------------

class ViewsResult(_DataPoints):
    celex: str
    eli: Optional[str] = None
    views: dict = Field(..., description="EUR-Lex permanent-link views keyed by code (txt, all, his, nim, lsu, pdf).")
    xml_notice: str
    cellar_resource: str


@router.get(
    "/laws/{celex}/views",
    response_model=ViewsResult,
    summary="Deterministic permanent-link set for one act — TXT / ALL / HIS / NIM / LSU + XML notice",
    description="""**What it does**
Builds the full set of EUR-Lex permanent-link views for one CELEX — TXT (text), ALL (all formats), HIS (procedure history), NIM (national transposition), LSU (legislative summary), PDF — plus the Cellar XML notice and resource URIs. Pure construction; no upstream fetch.

**When to use it**
When you want every canonical link for an act in one call, to render a "view this law on EUR-Lex" link set without composing URLs yourself.

**Input**
- `celex` (path) — legal identifier.

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32016R0679/views
```

**You get back**
A `ViewsResult` with `celex`, `eli` (from cache when present), `views{}` (the link set), `xml_notice`, `cellar_resource`, `public_url`.

**Data freshness**
Live: deterministic URL construction (ELI is read from the law_xref cache when available).""",
)
async def law_views(
    celex: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> ViewsResult:
    celex = require_celex(celex)
    await require_act(db, celex)
    base = "https://eur-lex.europa.eu/legal-content/EN"
    views = {
        "txt": f"{base}/TXT/?uri=CELEX:{celex}",
        "all": f"{base}/ALL/?uri=CELEX:{celex}",
        "his": f"{base}/HIS/?uri=CELEX:{celex}",
        "nim": f"{base}/NIM/?uri=CELEX:{celex}",
        "lsu": f"{base}/LSU/?uri=CELEX:{celex}",
        "pdf": f"{base}/PDF/?uri=CELEX:{celex}",
    }
    cached = _read_law_xref(db, celex)
    eli = cached.get("eli") if cached else None
    return ViewsResult(
        celex=celex,
        eli=eli,
        views=views,
        xml_notice=f"https://publications.europa.eu/resource/celex/{celex}?language=eng",
        cellar_resource=f"http://publications.europa.eu/resource/celex/{celex}",
        public_url=views["txt"],
        creation_date=datetime.utcnow(),
    )


class LifecycleResult(_DataPoints):
    celex: str
    in_force: Optional[bool] = None
    date_in_force: Optional[str] = None
    date_end_validity: Optional[str] = None
    repealed_or_expired: Optional[bool] = Field(None, description="True when an end-of-validity date is set.")


@router.get(
    "/laws/{celex}/lifecycle",
    response_model=LifecycleResult,
    summary="In-force status + entry-into-force / end-of-validity dates for one act",
    description="""**What it does**
Returns the temporal lifecycle of one act from the Cellar legal-status graph: whether it is in force, its earliest entry-into-force date, its end-of-validity date (when stated; `9999-12-31` means no end), the document date, and whether that end has passed (`repealed_or_expired`). `in_force` is false once the end of validity has passed and true from the entry into force while it has not, even while the Publications Office flag lags; otherwise it is that flag. In force is not the same as applicable.

**When to use it**
For an "is this law still in force?" check, or to drive a compliance timeline.

**Input**
- `celex` (path) — legal identifier.

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32016R0679/lifecycle
```

**You get back**
A `LifecycleResult` with `celex`, `in_force`, `date_in_force`, `date_end_validity`, `document_date`, `repealed_or_expired`, `public_url`. HTTP 404 if the CELEX is in neither Cellar nor the local mirror.

**Data freshness**
Live SPARQL pass-through against the Cellar legal-status graph.""",
)
async def law_lifecycle(
    celex: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> LifecycleResult:
    celex = require_celex(celex)
    row = await require_act(db, celex)
    try:
        async with CellarSPARQLClient() as client:
            status = await client.get_force_status(celex) or {}
    except Exception as exc:
        status = {"error": str(exc)}
    if status.get("error"):
        # "in_force: false" for a question that was never answered would be a wrong statement of law.
        status = {}
        if row is None:
            raise unavailable("its status")
    end_validity = status.get("date_end_validity")
    flag = status.get("in_force")
    return LifecycleResult(
        celex=celex,
        in_force=in_force_rule(flag, celex, [status.get("date_in_force")], status.get("end_dates")),
        date_in_force=status.get("date_in_force"),
        date_end_validity=end_validity,
        document_date=row.date if row else None,
        repealed_or_expired=str(end_validity)[:10] < date.today().isoformat() if end_validity else None,
        public_url=_eurlex(celex),
        creation_date=row.created_at if row else None,
        updated_date=row_updated(row),
    )


class ConsolidatedResult(_DataPoints):
    base_celex: str
    count: int
    latest: Optional[dict] = None
    versions: list = Field(default_factory=list, description="All consolidated versions, newest first: {celex, date, uri}.")


@router.get(
    "/laws/{celex}/consolidated",
    response_model=ConsolidatedResult,
    summary="Consolidated versions of one act — every dated consolidation, newest first",
    description="""**What it does**
Returns every consolidated version of a base act (each consolidation folds in subsequent amendments and gets its own CELEX), newest first, with the latest highlighted.

**When to use it**
When you need the current consolidated text rather than the original as-adopted version — the consolidated CELEX is what you then feed to `/laws/{celex}/text`.

**Input**
- `celex` (path) — the base act's legal identifier.

**Try it**
```
GET /api/v2/legislative/eur-lex/laws/32016R0679/consolidated
```

**You get back**
A `ConsolidatedResult` with `base_celex`, `count`, `latest` ({celex, date, uri}), `versions[]`, `public_url`. Empty `versions` when the act has no consolidations.

**Data freshness**
Live SPARQL pass-through against the Cellar consolidation graph.""",
)
async def law_consolidated(
    celex: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> ConsolidatedResult:
    celex = require_celex(celex)
    try:
        async with CellarSPARQLClient() as client:
            rows = await client.get_consolidated_versions(celex, strict=True)
    except Exception as exc:
        raise unavailable("its consolidated versions") from exc
    if not rows:             # no consolidation: an empty list only for an act that exists
        await require_act(db, celex)
    versions = [{"celex": r.get("consolidatedCelex"), "date": r.get("date"), "uri": r.get("consolidated")}
                for r in rows]
    return ConsolidatedResult(
        base_celex=celex,
        count=len(versions),
        latest=versions[0] if versions else None,
        versions=versions,
        public_url=_eurlex(celex),
        creation_date=datetime.utcnow(),
    )


# ---------------------------------------------------------------------------
# Official Journal (PROPOSED — native v2)
# ---------------------------------------------------------------------------

# Published OJ acts never change, so a fetched body is kept for the life of the process.
_OJ_BODY_CACHE: dict[tuple[str, str], tuple[Optional[str], Optional[str]]] = {}


class OJDailyItem(BaseModel):
    id: str = Field(..., description="Official Journal reference: series/year/number, e.g. L/2026/2251.")
    celex: Optional[str] = Field(None, description="CELEX number. Null for notices the OJ publishes without one.")
    oj_reference: Optional[str] = Field(None, description="The OJ's own reference, e.g. 2026/2251 or C/2026/5167.")
    series: str = Field(..., description="L (legislation) or C (information and notices).")
    publication_date: date = Field(..., description="Date the Official Journal published the act.")
    document_date: Optional[date] = Field(None, description="Date of the act itself (adoption or signature).")
    title: Optional[str] = None
    language: str = Field(..., description="Language of title and body: English when the act has an English version, otherwise the act's own language.")
    work_uri: str = Field(..., description="Cellar work URI.")
    eurlex_url: str
    public_url: str = Field(..., description="The act on EUR-Lex, in `language`.")
    body_txt: Optional[str] = None
    body_html: Optional[str] = None
    creation_date: Optional[datetime] = Field(None, description="When Cellar created the record.")
    updated_date: Optional[datetime] = Field(None, description="When Cellar last modified the record.")


def _oj_clean_text(txt: str) -> str:
    """Trim every line and keep at most one blank line between blocks: the OJ's layout
    tables otherwise leave runs of whitespace-only lines in the text (7 Oct 2026)."""
    lines = [ln.strip() for ln in (txt or "").splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _oj_fragment(html: str) -> str:
    """The act's own content as an HTML fragment, like every other body we serve: the
    <body> only, without the XML prolog, DOCTYPE and <head>, and without the two assets
    the OJ refers to by relative path (oj-convex-act.css, europeanflag.gif), which
    resolve only on the Publications Office's server."""
    m = re.search(r"<body\b[^>]*>(.*)</body>", html, flags=re.S | re.I)
    inner = m.group(1) if m else html
    inner = re.sub(r"<!--.*?-->", "", inner, flags=re.S)
    inner = re.sub(r"<img\b[^>]*europeanflag[^>]*/?>", "", inner, flags=re.I)
    inner = re.sub(r"<link\b[^>]*>", "", inner, flags=re.I)
    return f"<article>{inner.strip()}</article>"


def _oj_pdf_blocks(content: bytes) -> list[str]:
    """Text blocks of a PDF with PyMuPDF. pypdf split words inside lines ("Forestr y",
    "schem eillycaffè" on C/2026/5167, 7 Oct 2026); PyMuPDF keeps them whole and returns
    the paragraphs as blocks."""
    import fitz

    doc = fitz.open(stream=content, filetype="pdf")
    try:
        return [" ".join(b[4].split()) for page in doc for b in page.get_text("blocks")
                if b[4].strip()]
    finally:
        doc.close()


async def _oj_body(client, work: str, lang3: str, fmts: dict[str, str]) -> tuple[Optional[str], Optional[str]]:
    """(body_html, body_txt) from Cellar: the XHTML manifestation through the work URI in
    the act's language, else the PDF item (state-aid and other C notices are PDF only)."""
    import asyncio
    import html as _html
    from api.v1.citations import _strip_html_to_text

    key = (work, lang3)
    if key in _OJ_BODY_CACHE:
        return _OJ_BODY_CACHE[key]
    from services.api_clients.cellar_sparql_client import OJ_LANGUAGES
    lang2 = OJ_LANGUAGES.get(lang3, "en")
    result: tuple[Optional[str], Optional[str]] = (None, None)
    if not any(f in fmts for f in ("xhtml", "html")) and not any(f.startswith("pdf") for f in fmts):
        return result  # no readable manifestation published
    for attempt in range(3):
        r = None
        try:
            if any(f in fmts for f in ("xhtml", "html")):
                r = await client.get(work, headers={"Accept": "application/xhtml+xml, text/html",
                                                    "Accept-Language": lang2})
                if r.status_code == 200 and len(r.text) > 200:
                    fragment = _oj_fragment(r.text)
                    result = (fragment, _oj_clean_text(_strip_html_to_text(fragment)))
            else:
                pdf_manif = next((fmts[f] for f in fmts if f.startswith("pdf")), None)
                if pdf_manif:
                    r = await client.get(f"{pdf_manif}/DOC_1", headers={"Accept": "*/*"})
                    if r.status_code == 200 and r.content[:4] == b"%PDF":
                        blocks = await asyncio.to_thread(_oj_pdf_blocks, r.content)
                        if blocks:
                            result = ("<article>" + "".join(f"<p>{_html.escape(b)}</p>" for b in blocks)
                                      + "</article>", "\n\n".join(blocks))
            if result[1] or (r is not None and r.status_code == 404):
                break
        except Exception:  # noqa: BLE001 -- a transient Cellar failure; retried, then null
            pass
        await asyncio.sleep(1.5 * (attempt + 1))
    if result[1]:
        _OJ_BODY_CACHE[key] = result
    return result


@router.get(
    "/oj/daily",
    response_model=PaginatedResponse[OJDailyItem],
    summary="Acts published in the Official Journal on a given date",
    description="""**What it does**
Lists every act the Official Journal of the EU published on a given day, in series L (legislation) or C (information and notices), with each act's full text. Read live from the Publications Office (Cellar) by the OJ publication date, so it returns exactly that day's Official Journal: regular acts, corrigenda, and C notices that carry no CELEX number.

**When to use it**
Daily monitoring of the Official Journal, for example collecting the morning's OJ.

**Input**
- `date` — the OJ publication date (YYYY-MM-DD).
- `series` — `L` (legislation, default) or `C` (information and notices).
- `include_body` — full text of each act (default true).
- `limit` (1-200, default 50), `page`.

**Try it**
```
GET /api/v2/legislative/eur-lex/oj/daily?date=2026-10-07&series=L
```

**You get back**
A `PaginatedResponse[OJDailyItem]`. `language` says which language the title and body are in: English when the act has an English version; some corrigenda exist only in the language version they correct, and are served in that language. `public_url` opens the act on EUR-Lex in that language. `updated_date` is when the Publications Office last modified the record. `celex` can be null in the first hours after publication, until the Publications Office assigns the number in Cellar (measured 16 October 2026: null for every act at 07:25 UTC, filled for all by 08:25 UTC); read the date again later for it.

**Data freshness**
Live from Cellar; bodies are cached once fetched (published acts do not change).""",
)
async def oj_daily(
    request: Request,
    date: date = Query(..., description="OJ publication date (YYYY-MM-DD)", example="2026-10-07"),  # noqa: A002
    series: str = Query("L", pattern="^[LC]$", description="OJ series: L (legislation) or C (information)"),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    include_body: bool = Query(True, description="Include each act's full text (default true)."),
    user: User = Depends(api_user_with_rate_limit),
) -> PaginatedResponse[OJDailyItem]:
    import asyncio
    import httpx
    from services.api_clients.cellar_sparql_client import CellarSPARQLClient, group_oj_acts

    async with CellarSPARQLClient() as client:
        rows = await client.oj_acts_published_on(date, series)

    def _dt(v):
        if not v:
            return None
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None

    items: list[tuple[OJDailyItem, str, dict]] = []
    for a in group_oj_acts(rows, series):
        doc = _dt(a["document_date"])
        items.append((OJDailyItem(
            id=f"{series}/{a['year']}/{a['number']}", celex=a["celex"], oj_reference=a["oj_reference"],
            series=series, publication_date=date, document_date=doc.date() if doc else None,
            title=a["title"], language=a["language"], work_uri=a["work"],
            eurlex_url=a["url"], public_url=a["url"],
            creation_date=_dt(a["created"]), updated_date=_dt(a["modified"]),
        ), a["lang3"], a["fmts"]))
    total = len(items)
    page_items = items[(page - 1) * limit: page * limit]

    if include_body and page_items:
        sem = asyncio.Semaphore(6)
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as http:
            async def _one(entry):
                async with sem:
                    item, lang3, fmts = entry
                    item.body_html, item.body_txt = await _oj_body(http, item.work_uri, lang3, fmts)
            await asyncio.gather(*(_one(e) for e in page_items))

    data = [t[0] for t in page_items]
    return build_envelope(
        data, total=total, page=page, limit=limit,
        published_from=date, published_to=date,
        coverage_complete=(not include_body) or all(d.body_txt for d in data),
        op_core_title=f"Official Journal of the EU, series {series}, {date.isoformat()}",
        op_core_type="Official Journal act",
        op_core_identifier=str(request.url),
    )


def oj_reference_patterns(series: str, year: int, number: str) -> tuple[str, str, str]:
    """(act by act, issue with its date, yearless issue): regexes valid in Python and PostgreSQL.

    A supplement letter matches with or without its space ("OJ L 445 I", stored "L 322I/614"); series P (before
    1968) is cited without its letter ("OJ 56, 4.4.1964, p. 850"). The yearless issue is the export's issue/page
    ("L 119/1") only: "L 2025/40, p. 1" read as issue 2025 made /oj/L/2025/2025 return 1,252 unrelated acts."""
    m = re.fullmatch(r"0*([0-9]*)([A-Z]?)", number)
    n = (m.group(1) or "0") + (f" ?{m.group(2)}" if m.group(2) else "")
    head = "OJ (P )?" if series == "P" else f"OJ {series} "
    return (rf"^(OJ {series}, |{series} ){year}/0*{n}(,|$)",
            rf"^{head}0*{n}(/[0-9]+)?, ([0-9]{{1,2}}\.[0-9]{{1,2}}\.{year}|{year}-)",
            rf"^{series} 0*{n}/[0-9]+$")


def oj_reference_match(series: str, year: int, number: str):
    """SQL condition for the acts an OJ reference (series, year, number) designates.

    The route matched "L 2024/1689" while every act since October 2023 is stored as
    "OJ L, 2024/1689, 12.7.2024", so it found none of them (May to 7 Oct 2026); from the
    13 Oct 2026 import to 17 Oct it found none of the 3,565 acts the export stored as
    "L 2025/40, p. 1" (PPWR, the Data Act). Since 17 Oct 2026 every law carries the citation
    of services/oj_citation.py where Cellar gives one: "OJ L, 2024/1689, 12.7.2024" (act by
    act), "OJ L 119, 4.5.2016, p. 1", "OJ L 445 I, 13.12.2021, p. 1" (supplement),
    "OJ 56, 4.4.1964, p. 850" (series P). Still matched for a row Cellar did not resolve:
    "L 2025/40, p. 1", "L 119/1" and "C 022/8" (issue/page, zero-padded, no year),
    "L 455I/1", "OJ L 130/52, 16.5.2023" and "OJ R 272, 2011-10-18".

    The yearless issue form takes its year from the OJ publication date when stored, else
    from the CELEX: Cellar agrees for 14,664 of 14,687 such acts, and the 23 published the
    January after their CELEX year carry extra_metadata.oj_publication_date. The CELEX
    string, not celex_year, which reads 1151 or 1049 on a few rows.
    """
    act_by_act, dated_issue, issue = oj_reference_patterns(series, year, number)
    oj_year = text(
        "coalesce(left(nullif(eu_laws.extra_metadata->>'oj_publication_date', ''), 4), "
        "substr(eu_laws.celex, 2, 4)) = :oj_year"
    ).bindparams(oj_year=str(year))
    return (EULaw.oj_reference.op("~")(act_by_act)
            | EULaw.oj_reference.op("~")(dated_issue)
            | (EULaw.oj_reference.op("~")(issue) & oj_year))


@router.get(
    "/oj/{series}/{year}/{number}",
    response_model=PaginatedResponse[LawItem],
    summary="Look up acts by an Official Journal reference (series / year / number)",
    description="""**What it does**
Resolves an Official Journal reference to the act(s) carrying it, from Brubru's `eu_laws` mirror. Handles both the post-1-Oct-2023 act-by-act form (`L 2024/1689`: one act per number) and the earlier issue form (`L 119`: every act in that issue, including zero-padded and supplement issues such as `455I`). The year of an issue is the year it was published, read from Cellar.

**When to use it**
When you hold an OJ citation (from a footnote or a press release) and need the act's CELEX + metadata.

**Input**
- `series` (path) — `L` or `C`.
- `year` (path) — 4-digit year.
- `number` (path) — the act number (since Oct 2023) or the issue number (before), with an optional supplement letter (`455I`).

**Try it**
```
GET /api/v2/legislative/eur-lex/oj/L/2024/1689
GET /api/v2/legislative/eur-lex/oj/L/2016/119
```

**You get back**
A `PaginatedResponse[LawItem]` of the acts carrying that reference, each as `/laws` serves it (`id`, `celex`, `title`, `doc_type`, `policy_area`, `eurovoc[]`, `body_txt`, `body_html`, plus the 5 envelope-level datapoints). Empty when no local row carries that reference. HTTP 422 when series or number is malformed.

**Data freshness**
Synced every 6 hours (hot tier) from EUR-Lex + Cellar.""",
)
def oj_by_reference(
    request: Request,
    series: str,
    year: PkInt,
    number: str,
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[LawItem]:
    series = series.upper()
    number = number.upper()
    if not re.fullmatch(r"[A-Z]{1,2}", series) or not re.fullmatch(r"[0-9]{1,6}[A-Z]?", number):
        raise HTTPException(status_code=422, detail={
            "error": "series is one or two letters (L, C) and number is digits with an optional "
                     "supplement letter (1689, 455I).",
            "reason_code": "invalid_oj_reference"})
    q = db.query(EULaw).filter(EULaw.celex.isnot(None), oj_reference_match(series, year, number))
    total = q.count()
    rows = stable(q.order_by(EULaw.date.desc().nullslast())).offset((page - 1) * limit).limit(limit).all()
    # The shared builder, so this route carries id, body and EuroVoc like /laws: its own
    # copy had drifted (no id, null body, the classifier's policy_area).
    data = [_nativise_law_links(_v1_laws._law_item(r)) for r in rows]
    return build_envelope(
        data,
        total=total,
        page=page,
        limit=limit,
        coverage_complete=True,
        op_core_title=f"Official Journal {series} {year}/{number}",
        op_core_type="EU legislation",
        op_core_identifier=str(request.url),
    )


@router.get(
    "/xref",
    response_model=PaginatedResponse[XrefResult],
    summary="Browse the whole cross-reference index — every law whose links have been computed",
    description="""**What it does**
Lists the complete cross-reference index — every CELEX whose ELI / OJ ref / procedure / EuroVoc / relationship graph has been computed and cached in `law_xref`. The browse-all sibling of `/laws/{celex}/xref`: where the single-act endpoint resolves one law, this one shows everything the index holds.

**When to use it**
To enumerate the cross-reference corpus, sync it into your own store, or sample what Brubru has joined across EUR-Lex / OEIL / EuroVoc. Each `/laws/{celex}/xref` call adds to this index, and a backfill populates it in bulk.

**Input**
- `q` — optional CELEX prefix filter (e.g. `32024`).
- `limit` (1-200, default 50), `page`.

**Try it**
```
GET /api/v2/legislative/eur-lex/xref?limit=50
GET /api/v2/legislative/eur-lex/xref?q=32024
```

**You get back**
A `PaginatedResponse[XrefResult]`, newest-computed first — each item is the same shape as the single-act `/xref` (celex, eli, oj_reference, procedure_ref, eurovoc[], relation_counts{}, ...).

**Data freshness**
Reads the `law_xref` cache, which grows as `/laws/{celex}/xref` is called and via bulk backfill.""",
)
def list_xref(
    request: Request,
    q: Optional[str] = Query(None, description="Filter by CELEX prefix (e.g. 32024)"),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[XrefResult]:
    where = ""
    params: dict = {}
    if q:
        where = "WHERE celex ILIKE :q"
        params["q"] = f"{q.upper()}%"
    total = 0
    rows = []
    try:
        total = int(
            db.execute(text(f"SELECT COUNT(*) FROM public.law_xref {where}"), params).scalar() or 0
        )
        rows = db.execute(
            text(
                f"SELECT celex, {', '.join(_XREF_COLS)} FROM public.law_xref {where} "
                "ORDER BY computed_at DESC NULLS LAST, celex DESC LIMIT :lim OFFSET :off"
            ),
            {**params, "lim": limit, "off": (page - 1) * limit},
        ).mappings().all()
    except Exception:
        logger.exception("[ERROR] cross-reference list query failed")
        try:
            db.rollback()
        except Exception:
            pass
        raise HTTPException(status_code=503, detail={"error": "The cross-references could not be read. Try again.", "reason_code": "query_failed"})
    items = [
        XrefResult(
            celex=r["celex"],
            cached=True,
            eurlex_url=_eurlex(r["celex"]),
            public_url=_eurlex(r["celex"]),
            **{k: r[k] for k in _XREF_COLS},
        )
        for r in rows
    ]
    return build_envelope(
        items=items,
        total=total,
        page=page,
        limit=limit,
        op_core_title="EU law cross-reference index",
        op_core_type="EU legislation",
        op_core_identifier=str(request.url),
    )
