"""
/api/v1/discover — Cellar SPARQL discovery surface.

Live queries against the EU Publications Office Cellar metadata graph
(http://publications.europa.eu/webapi/rdf/sparql).

Distinct from /api/v1/laws, which queries Brubru's local eu_laws table
(8,710-law subset enriched for retrieval). /api/v1/discover/* hits the
full corpus (3.79M works including case law, proposals, opinions, treaties)
in real time.

Endpoints:
    GET /api/v1/discover/cellar/recent
    GET /api/v1/discover/cellar/celex/{celex}
    GET /api/v1/discover/cellar/celex/{celex}/relationships
    GET /api/v1/discover/cellar/celex/{celex}/languages
    GET /api/v1/discover/cellar/eurovoc
    GET /api/v1/discover/cellar/eurovoc/{concept_id}/acts
"""

import logging
import re
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text as _sql
from sqlalchemy.orm import Session

from core.database import get_db

from models.eu_law import EULaw
from models.user import User
from services.api_clients.cellar_sparql_client import CellarSPARQLClient

from ._act_ids import not_found, require_celex, unavailable
from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope

logger = logging.getLogger(__name__)
_CONCEPT_RE = re.compile(r"^(?:https?://eurovoc\.europa\.eu/)?(\d{1,9})$")

router = APIRouter(prefix="/discover/cellar", tags=["v1-discover"])


# ----------------------------- response shapes -----------------------------

class CellarRecentItem(BaseModel):
    celex: str
    work_uri: Optional[str] = Field(None, description="Cellar work URI (used for FMX4 retrieval)")
    document_date: Optional[date] = Field(None, description="cdm:work_date_document")
    title: Optional[str] = None
    eurlex_url: Optional[str] = None
    # The 5 mandatory Brubru v1 datapoints (this is a live list endpoint, so
    # body fields are not fetched per-item to avoid 50 Cellar round-trips per
    # request — use /api/v1/citations/verify or /api/v1/laws/{celex}/text to
    # pull body for a specific CELEX).
    public_url: Optional[str] = Field(None, description="Citizen-facing EUR-Lex URL (alias of eurlex_url).")
    body_txt: Optional[str] = Field(None, description="Plain-text body. Null by default; populated when /recent is called with include_body=true (other list endpoints stay metadata-only — use /api/v1/citations/verify for body on demand).")
    body_html: Optional[str] = Field(None, description="HTML body (Cellar XHTML manifestation). Null by default; populated when /recent is called with include_body=true.")
    creation_date: Optional[datetime] = Field(None, description="Time of this Cellar discovery call (live endpoint).")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


class CellarMetadata(BaseModel):
    celex: str
    work_uri: Optional[str] = None
    title: Optional[str] = None
    document_date: Optional[date] = None
    eli: Optional[str] = None
    resource_type_uri: Optional[str] = None
    resource_type_label: Optional[str] = None
    in_force: bool
    date_in_force: Optional[str] = None
    date_end_validity: Optional[str] = None
    available_languages: list[str] = Field(default_factory=list)
    eurovoc_concepts: list[str] = Field(default_factory=list)
    eurlex_url: str
    # The 5 mandatory Brubru v1 datapoints
    public_url: Optional[str] = Field(None, description="Citizen-facing EUR-Lex URL (alias of eurlex_url).")
    body_txt: Optional[str] = Field(None, description="Null on this metadata-only endpoint. Use /api/v1/citations/verify for body.")
    body_html: Optional[str] = Field(None, description="Null on this metadata-only endpoint.")
    creation_date: Optional[datetime] = Field(None, description="Time of this Cellar discovery call (live endpoint).")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


class CellarRelation(BaseModel):
    relation: str = Field(..., description="CDM relationship predicate URI")
    related_celex: str
    direction: str = Field(..., description="'outgoing' (this work -> other) or 'incoming' (other -> this work)")
    # The 5 mandatory Brubru v1 datapoints — these describe the RELATED act
    # the edge points to (not this row's parent CELEX, which is in the path).
    public_url: Optional[str] = Field(None, description="EUR-Lex citizen URL of the related act.")
    body_txt: Optional[str] = Field(None, description="Null on this graph-edge endpoint — fetch via /citations/verify on the related_celex.")
    body_html: Optional[str] = Field(None, description="Null on this graph-edge endpoint.")
    document_date: Optional[date] = Field(None, description="Null on this graph-edge endpoint — Cellar relationship metadata doesn't carry the related act's date inline.")
    creation_date: Optional[datetime] = Field(None, description="Time of this Cellar relationship discovery call.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


class EuroVocConcept(BaseModel):
    concept_uri: str
    label: str
    # The 5 mandatory Brubru v1 datapoints
    public_url: Optional[str] = Field(None, description="ShowVoc citizen URL for the EuroVoc concept.")
    body_txt: Optional[str] = Field(None, description="Concept label (taxonomy nodes don't have a body).")
    body_html: Optional[str] = Field(None, description="Null — taxonomy nodes are labels not documents.")
    document_date: Optional[date] = Field(None, description="Null — EuroVoc concepts are taxonomy entries without an adoption date.")
    creation_date: Optional[datetime] = Field(None, description="Time of this Cellar EuroVoc search call.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


# ----------------------------- helpers -----------------------------

def _eurlex_url(celex: str) -> str:
    return f"https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{celex}"


def _to_date(s: Optional[str]) -> Optional[date]:
    if not s:
        return None
    try:
        return date.fromisoformat(s.split("T")[0])
    except (ValueError, AttributeError):
        return None


# ----------------------------- endpoints -----------------------------

@router.get(
    "/recent",
    response_model=PaginatedResponse[CellarRecentItem],
    summary="Recently published EU acts (live)",
    description="""**What it does**
Live discovery of EU acts published in a date range. Queries the EU Publications Office Cellar SPARQL endpoint directly — covers the full 3.79M-work corpus, including case law and proposals that are NOT in the local `eu_laws` table.

By default the endpoint returns metadata-only rows (celex, title, document_date, eurlex_url) — body fields are null. The metadata call is one SPARQL round-trip and returns fast. Bodies require one Cellar XHTML fetch per CELEX, so fetching them for a 50-row page would take 30-150s sequentially.

Pass `include_body=true` to opt into a concurrent body fetch (`limit` is forced down to ≤ 10 when this flag is on to keep total latency under ~15s).

**When to use it**
- Daily polling of newly-published EU acts.
- Sector-scoped discovery (regulation/directive vs proposal vs case law).
- Quickly listing what landed on EUR-Lex since a given date.

**Input**
- `published_from` — lower bound on `cdm:work_date_document` (required).
- `published_to` — upper bound (defaults to today).
- `sectors` — comma-separated CELEX sector codes (e.g. `3,5` for legislation in force + proposals).
- `language` — ISO-3 (default `ENG`) for titles.
- `limit` (1-200, default 50). Forced to ≤ 10 when `include_body=true`.
- `page` (default 1).
- `include_body` — when `true`, also fetch each row's Cellar XHTML body + plain-text strip. Default `false` for performance.

**Try it**
```
GET /api/v1/discover/cellar/recent?published_from=2026-05-01
GET /api/v1/discover/cellar/recent?published_from=2026-05-01&sectors=3&limit=20
GET /api/v1/discover/cellar/recent?published_from=2026-05-01&limit=5&include_body=true
```

**You get back**
Paginated envelope of `CellarRecentItem` rows. With `include_body=true`, each row's `body_txt` + `body_html` are populated from the Cellar XHTML manifestation in English. Each row's `public_url` deep-links to EUR-Lex.

**Data freshness**
Synced every 6 hours (00:00 / 06:00 / 12:00 / 18:00 UTC) from Cellar SPARQL (latest entries across all sectors). Cellar publishes throughout the day.
""",
)
async def recent_cellar_acts(
    request: Request,
    published_from: date = Query(..., description="Lower bound (YYYY-MM-DD)", example="2026-04-01"),
    published_to: Optional[date] = Query(None, description="Upper bound (YYYY-MM-DD); defaults to today"),
    sectors: Optional[str] = Query(
        None,
        description=(
            "Comma-separated CELEX sector codes to filter on "
            "(e.g. '3' = legislation in force, '5' = proposals, '6' = case law). "
            "Default: all sectors."
        ),
    ),
    language: str = Query("ENG", description="ISO-3 language code (uppercase) for titles"),
    limit: int = Query(50, ge=1, le=200),
    page: int = Query(1, ge=1),
    include_body: bool = Query(
        False,
        description="If true, fetch each row's Cellar XHTML body + plain-text strip concurrently. Limit is capped at 10 when this flag is on to bound latency. Default false (fast metadata-only).",
    ),
    user: User = Depends(api_user_with_rate_limit),
) -> PaginatedResponse[CellarRecentItem]:
    if published_to is None:
        published_to = date.today()
    if published_from > published_to:
        raise HTTPException(
            status_code=422,
            detail={"error": "published_from must be <= published_to", "reason_code": "invalid_range"},
        )

    # When body fetch is on, keep the per-page work bounded.
    if include_body and limit > 10:
        limit = 10

    sector_list = [s.strip() for s in sectors.split(",")] if sectors else None
    offset = (page - 1) * limit

    async with CellarSPARQLClient() as client:
        rows = await client.discover_by_date_range(
            date_from=published_from,
            date_to=published_to,
            sectors=sector_list,
            language=language.upper(),
            limit=limit,
            offset=offset,
        )

    _now = datetime.utcnow()
    # Optional concurrent body fetch — uses the same Cellar XHTML path
    # /citations/verify and /discover/relationships use, with 4-attempt
    # retry on 202/503. We fan out via asyncio.gather and tolerate failures
    # (any single row that 5xxs falls back to None body).
    body_by_celex: dict[str, tuple[Optional[str], Optional[str]]] = {}
    if include_body and rows:
        import asyncio as _asyncio
        from api.v1.citations import _fetch_cellar_xhtml, _strip_html_to_text

        async def _one(celex: str) -> tuple[str, Optional[str], Optional[str]]:
            try:
                html = await _fetch_cellar_xhtml(celex)
            except Exception as exc:  # pragma: no cover — defensive
                logger.warning("[recent] body fetch failed for %s: %s", celex, exc)
                return celex, None, None
            if not html:
                return celex, None, None
            return celex, html, _strip_html_to_text(html)

        celexes = [r["celex"] for r in rows if r.get("celex")]
        results = await _asyncio.gather(*(_one(c) for c in celexes), return_exceptions=False)
        for celex, html, txt in results:
            body_by_celex[celex] = (html, txt)

    items = []
    for r in rows:
        celex = r.get("celex")
        if not celex:
            continue
        body_html, body_txt = body_by_celex.get(celex, (None, None))
        items.append(CellarRecentItem(
            celex=celex,
            work_uri=r.get("work"),
            document_date=_to_date(r.get("date")),
            title=r.get("title"),
            eurlex_url=_eurlex_url(celex),
            public_url=_eurlex_url(celex),
            body_txt=body_txt,
            body_html=body_html,
            creation_date=_now,
        ))

    # SPARQL doesn't give us a cheap exact total. We use the page size as a hint.
    total = offset + len(items) + (limit if len(items) == limit else 0)
    return build_envelope(
        items=items,
        total=total,
        page=page,
        limit=limit,
        published_from=published_from,
        published_to=published_to,
        coverage_complete=False,  # SPARQL is live; pagination is approximate
    )


@router.get(
    "/celex/{celex}",
    response_model=CellarMetadata,
    summary="Look up any EU act in the Publications Office knowledge graph — live metadata from Cellar",
    description="""**What it does**
Live fetch of full metadata for any EU act by its legal identifier — title, ELI URI, resource type (with English label), in-force status, validity dates, available language versions, and EuroVoc subject concepts attached to the work. Queries the Publications Office Cellar SPARQL endpoint directly, so coverage spans the full 3.79M-work corpus (much wider than Brubru's local `eu_laws` cache).

**When to use it**
When `/api/v1/laws/{celex}` returns 404 (the act is outside Brubru's local cache — typically case law, very recent acts, or non-mainstream resource types). This endpoint always has the answer if the act exists on Cellar at all. Higher latency than the local cache (~2-3s vs ~50ms).

**Input**
- `celex` (path) — legal identifier (5 digits + 1-2 letters + 4 digits).
- `language` (query, default `ENG`) — ISO-3 language code uppercase for the returned title.

**Try it**
```
GET /api/v1/discover/cellar/celex/32016R0679
GET /api/v1/discover/cellar/celex/62022CJ0511?language=FRA
```

**You get back**
A `CellarMetadata` object with `celex`, `work_uri`, `title`, `document_date`, `eli_uri`, `resource_type_uri`, `resource_type_label`, `in_force`, `validity_start_date`, `validity_end_date`, `languages[]`, `eurovoc_concepts[]`, plus the 5 envelope-level datapoints.

**Data freshness**
Live pass-through (no cache; hits the Cellar SPARQL endpoint on every request). The Publications Office is the authoritative source — anything Cellar says is canonical.""",
)
async def cellar_celex_metadata(
    request: Request,
    celex: str = Path(..., pattern=r"^[0-9CEce][0-9]{4}[A-Za-z]{1,2}[A-Za-z0-9()_/-]{0,40}$",
                      description="CELEX number, e.g. 32016R0679"),
    language: str = Query("ENG", description="ISO-3 language code (uppercase) for titles"),
    user: User = Depends(api_user_with_rate_limit),
) -> CellarMetadata:
    async with CellarSPARQLClient() as client:
        try:
            meta = await client.get_celex_metadata(celex, language=language.upper(), strict=True)
        except Exception as exc:
            raise unavailable("this act's metadata") from exc
        if not meta:
            raise HTTPException(status_code=404, detail={"error": f"CELEX {celex} not found in Cellar", "reason_code": "not_found"})

        # Parallel-friendly enrichment
        languages = await client.get_available_languages(celex)
        eurovoc = await client.get_eurovoc_concepts(celex)

        type_label = None
        if meta.get("resourceTypeUri"):
            type_label = await client.resolve_resource_type(meta["resourceTypeUri"])

    return CellarMetadata(
        celex=celex,
        work_uri=meta.get("work"),
        title=meta.get("title"),
        document_date=_to_date(meta.get("date")),
        eli=meta.get("eli"),
        resource_type_uri=meta.get("resourceTypeUri"),
        resource_type_label=type_label,
        in_force=meta.get("in_force", False),
        date_in_force=meta.get("dateInForce"),
        date_end_validity=meta.get("dateEnd"),
        available_languages=languages,
        eurovoc_concepts=eurovoc,
        eurlex_url=_eurlex_url(celex),
        public_url=_eurlex_url(celex),
        creation_date=datetime.utcnow(),
    )


@router.get(
    "/celex/{celex}/relationships",
    response_model=PaginatedResponse[CellarRelation],
    summary="Acts that amend, repeal, or are amended by an act",
    description="""**What it does**
Returns the directed legal-relationship graph around one CELEX: outgoing edges (this act amends / repeals / is based on …) and incoming edges (other acts that amend / repeal / cite this one). Each row is one edge — `relation` is the CDM predicate URI, `related_celex` is the other act, `direction` tells you which way the arrow points.

The envelope itself carries the PARENT act's body (body_txt + body_html composed from the Cellar XHTML manifestation in English) so callers don't need a second round-trip to read what this act actually says before walking its graph.

**When to use it**
- Render an amendment-tree visualisation around a regulation.
- Find every act that cites or supersedes a given law.
- Drive an "is this law still in force, or has it been amended by X?" check.

**Input**
- `celex` (path) — e.g. `32025R2158`.

**Try it**
```
GET /api/v1/discover/cellar/celex/32025R2158/relationships
```

**You get back**
A paginated envelope of `CellarRelation` edges + the parent act's body in the envelope-level fields (`public_url`, `body_txt`, `body_html`, `document_date`, `creation_date`). Each edge row has its own `public_url` pointing to the related act on EUR-Lex.

**Data freshness**
Live pass-through (no cache; hits upstream on every request). Per-CELEX fetches are live (cached in eu_laws after first fetch). /recent is precomputed every 6h.
""",
)
async def cellar_celex_relationships(
    request: Request,
    celex: str = Path(...),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CellarRelation]:
    celex = require_celex(celex)
    # The body fetch + relationship discovery are independent, so kick them
    # off concurrently to keep latency similar to the metadata-only version.
    import asyncio as _asyncio
    from api.v1.citations import _fetch_cellar_xhtml, _strip_html_to_text

    async def _body_pair() -> tuple[Optional[str], Optional[str]]:
        try:
            html = await _fetch_cellar_xhtml(celex)
        except Exception as exc:  # pragma: no cover — defensive
            logger.warning("[relationships] body fetch failed for %s: %s", celex, exc)
            return None, None
        if not html:
            return None, None
        return html, _strip_html_to_text(html)

    async with CellarSPARQLClient() as client:
        try:
            in_cellar = await client.celex_exists(celex)
        except Exception as exc:
            raise unavailable("its relationships") from exc
        if not in_cellar:
            # Brubru serves acts before Cellar has a record of them (same-day corrigenda).
            if db.query(EULaw.celex).filter(EULaw.celex == celex).first() is None:
                raise not_found(celex)
            return build_envelope(items=[], total=0, page=1, limit=1, coverage_complete=False,
                                  public_url=_eurlex_url(celex), creation_date=datetime.utcnow(),
                                  coverage_note="The Publications Office holds no record of this act yet, "
                                                "so its relationships are not known.")
        rows_task = _asyncio.create_task(client.get_related_acts(celex, strict=True))
        meta_task = _asyncio.create_task(client.get_celex_metadata(celex, language="ENG"))
        body_task = _asyncio.create_task(_body_pair())
        try:
            rows = await rows_task
        except Exception as exc:
            meta_task.cancel()
            body_task.cancel()
            raise unavailable("its relationships") from exc
        meta = await meta_task
        body_html, body_txt = await body_task

    _now = datetime.utcnow()
    items = [
        CellarRelation(
            relation=r["relation"],
            related_celex=r["relatedCelex"],
            direction=r.get("direction", "outgoing"),
            public_url=_eurlex_url(r["relatedCelex"]),
            creation_date=_now,
        )
        for r in rows
        if r.get("relation") and r.get("relatedCelex")
    ]
    doc_date = _to_date((meta or {}).get("date"))
    return build_envelope(
        items=items, total=len(items), page=1, limit=max(1, len(items)),
        coverage_complete=False,
        public_url=_eurlex_url(celex),
        body_txt=body_txt,
        body_html=body_html,
        document_date=doc_date,
        creation_date=_now,
    )


@router.get(
    "/celex/{celex}/languages",
    summary="Every language version + download format of an EU act — direct download URLs",
    description="""**What it does**
Returns every `(language, format, URL)` tuple for one EU act — sourced directly from the Cellar metadata graph via SPARQL. The Publications Office holds each act in up to 24 EU languages × multiple formats (FMX4 canonical structured XML, XHTML, PDF/A-1a, PDF/A-2a, DOCX).

**When to use it**
When you need a specific-language or specific-format version of an act — e.g. the French XHTML of GDPR for a downstream parser, the German DOCX for a translation memory, the Catalan version (which is NOT among the 24 official languages, so you'd find it via `/api/v1/catalan-translations` instead).

**Input**
- `celex` (path) — legal identifier.

**Try it**
```
GET /api/v1/discover/cellar/celex/32016R0679/languages
```

**You get back**
A JSON object with `manifestations[]` — each entry has `language` (ISO-3 uppercase), `format` (FMX4 / XHTML / PDF / DOCX), `url` (direct download). Plus the 5 envelope-level datapoints.

**Data freshness**
Live pass-through (SPARQL query on every call). Historical note: this endpoint used to fetch the Formex notice via EUR-Lex's HTTP endpoint which routinely returned HTTP 202 and timed out; the SPARQL path is faster and more reliable.""",
)
async def cellar_celex_languages(
    request: Request,
    celex: str = Path(...),
    user: User = Depends(api_user_with_rate_limit),
) -> dict:
    celex = require_celex(celex)
    async with CellarSPARQLClient() as client:
        # First confirm the CELEX exists in Cellar (else 404).
        try:
            meta = await client.get_celex_metadata(celex, language="ENG", strict=True)
        except Exception as exc:
            raise unavailable("its language versions") from exc
        if not meta:
            raise HTTPException(
                status_code=404,
                detail={"error": f"CELEX {celex} not found in Cellar", "reason_code": "not_found"},
            )
        # Pass the work URI we just resolved so the manifestations query
        # skips the CELEX→work join (orders of magnitude faster).
        manifestations = await client.get_manifestations(celex, work_uri=meta.get("work"))

    languages = sorted({m["language"] for m in manifestations if m.get("language")})
    return {
        "celex": celex,
        "cellar_uri": meta.get("work"),
        "eli": meta.get("eli"),
        "languages": languages,
        "language_count": len(languages),
        "manifestations": manifestations,
        "manifestation_count": len(manifestations),
        # The 5 mandatory Brubru v1 datapoints (about the parent CELEX)
        "public_url": _eurlex_url(celex),
        "body_txt": None,  # use /api/v1/citations/verify or /laws/{celex}/text for body
        "body_html": None,
        "document_date": _to_date(meta.get("date")).isoformat() if _to_date(meta.get("date")) else None,
        "creation_date": datetime.utcnow().isoformat(),
    }


@router.get(
    "/eurovoc",
    response_model=PaginatedResponse[EuroVocConcept],
    summary="Search the EU subject thesaurus (EuroVoc) — find concept IDs to feed /eurovoc/{concept_id}/acts",
    description="""**What it does**
Free-text search against the EuroVoc thesaurus — the EU's official multilingual subject vocabulary. Returns matching concepts with their `concept_uri`, human-readable `label`, and a deep-link to the concept page on ShowVoc (op.europa.eu).

**When to use it**
- Discover the **concept_id** to feed `/api/v1/discover/cellar/eurovoc/{concept_id}/acts`. The id is the trailing digits of `concept_uri` (e.g. `http://eurovoc.europa.eu/3030` → `3030`).
- Translate a topic in plain English into the EU's canonical subject tag.
- Build a topic picker / autocomplete.

**Input**
- `q` — search term (min 2 chars; multilingual matching).
- `language` — ISO-2 (default `en`).
- `limit` (1-100, default 20).

**Try it**
```
GET /api/v1/discover/cellar/eurovoc?q=artificial%20intelligence
GET /api/v1/discover/cellar/eurovoc?q=data%20protection&language=fr
```

**You get back**
Paginated envelope of `EuroVocConcept` rows. The trailing digits of each `concept_uri` are the IDs you pass to the `/acts` route.

**Data freshness**
Live pass-through (no cache; hits upstream on every request). Per-CELEX fetches are live (cached in eu_laws after first fetch). /recent is precomputed every 6h.
""",
)
async def search_eurovoc(
    request: Request,
    q: str = Query(..., min_length=2, description="Free-text search term", example="artificial intelligence"),
    language: str = Query("en", description="ISO-2 language code for labels"),
    limit: int = Query(20, ge=1, le=100),
    user: User = Depends(api_user_with_rate_limit),
) -> PaginatedResponse[EuroVocConcept]:
    async with CellarSPARQLClient() as client:
        rows = await client.search_eurovoc_concepts(keyword=q, language=language, limit=limit)

    _now = datetime.utcnow()
    # Derive ShowVoc deep-link from concept URI.
    # EuroVoc URIs look like http://eurovoc.europa.eu/2517 ; ShowVoc opens at
    # https://showvoc.op.europa.eu/#/datasets/EuroVoc/data?resId=http%3A//eurovoc.europa.eu/2517
    def _showvoc_url(uri: str) -> str:
        from urllib.parse import quote
        return f"https://showvoc.op.europa.eu/#/datasets/EuroVoc/data?resId={quote(uri, safe='')}"

    items = [
        EuroVocConcept(
            concept_uri=r["concept"],
            label=r["label"],
            public_url=_showvoc_url(r["concept"]),
            body_txt=r.get("label"),  # the human-readable label IS the concept's content
            creation_date=_now,
        )
        for r in rows if r.get("concept")
    ]
    return build_envelope(items=items, total=len(items), page=1, limit=limit, coverage_complete=False)


@router.get(
    "/eurovoc/{concept_id}/acts",
    response_model=PaginatedResponse[CellarRecentItem],
    summary="EU acts tagged with one EuroVoc concept (e.g. AI, data protection, climate)",
    description="""**What it does**
Returns every EU legal act in the Cellar metadata graph that is tagged with the given EuroVoc subject concept. Driven by `cdm:work_is_about_concept_eurovoc`. Optional date floor + language.

**When to use it**
To enumerate "every EU act about X" where X is a curated EuroVoc subject — e.g. all acts about artificial intelligence (concept 3030), all acts about data protection (5181), all acts about renewable energy (754). More precise than free-text search because EuroVoc is the EU's authoritative subject thesaurus assigned by Publications Office cataloguers.

**How to obtain a `concept_id`**
- Call `/api/v1/discover/cellar/eurovoc?q=<topic>` to search EuroVoc by free text. The trailing digits of each `concept_uri` are the IDs you pass here.
- Or paste the full URI directly — both forms are accepted (`3030` or `http://eurovoc.europa.eu/3030`).

**Worked examples (real, live)**
| concept_id | EuroVoc label |
|---|---|
| `3030`  | artificial intelligence |
| `5181`  | data protection |
| `5482`  | climate change |
| `2836`  | consumer protection |
| `754`   | renewable energy |

**Input**
- `concept_id` (path) — digits (e.g. `3030`) or full EuroVoc URI.
- `published_from` (optional) — lower bound on `cdm:work_date_document`.
- `language` (default `ENG`) — ISO-3 for the act title.
- `limit` (1-200, default 50).

**Try it**
```
GET /api/v1/discover/cellar/eurovoc/3030/acts?limit=5
GET /api/v1/discover/cellar/eurovoc/5181/acts?published_from=2024-01-01
```

**You get back**
Paginated envelope of `CellarRecentItem` rows (celex, work_uri, document_date, title, eurlex_url). Each row's `public_url` deep-links to the act on EUR-Lex.

**Data freshness**
Live pass-through (no cache; hits upstream on every request). Per-CELEX fetches are live (cached in eu_laws after first fetch). /recent is precomputed every 6h.
""",
)
async def acts_by_eurovoc(
    request: Request,
    concept_id: str = Path(..., description="EuroVoc concept ID (digits, e.g. `3030`) or full URI (e.g. `http://eurovoc.europa.eu/3030`). Discover IDs via /api/v1/discover/cellar/eurovoc?q=..."),
    published_from: Optional[date] = Query(None, description="Lower bound on document date"),
    language: str = Query("ENG", description="ISO-3 language code for titles"),
    limit: int = Query(50, ge=1, le=200),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CellarRecentItem]:
    match = _CONCEPT_RE.match(concept_id.strip())
    if not match or not re.match(r"^[A-Z]{3}$", language.upper()):
        raise HTTPException(status_code=422, detail={
            "error": "concept_id must be a EuroVoc concept number or URI, and language three letters",
            "reason_code": "invalid_query", "field": "concept_id" if not match else "language"})
    concept_uri = f"http://eurovoc.europa.eu/{match.group(1)}"
    async with CellarSPARQLClient() as client:
        try:
            rows = await client.get_acts_by_eurovoc(
                eurovoc_concept=concept_uri,
                date_from=published_from,
                language=language.upper(),
                limit=limit,
                strict=True,
            )
        except Exception as exc:
            raise unavailable("the acts under this concept") from exc
    # No act: an empty answer only for a concept that exists.
    if not rows and not db.execute(_sql("SELECT 1 FROM eurovoc_concepts WHERE concept_uri = :u LIMIT 1"),
                                   {"u": concept_uri}).first():
        raise HTTPException(status_code=404, detail={
            "error": f"EuroVoc concept {match.group(1)} not found", "reason_code": "not_found",
            "resource": "eurovoc_concept", "id": match.group(1)})

    _now = datetime.utcnow()
    items = [
        CellarRecentItem(
            celex=r["celex"],
            work_uri=r.get("work"),
            document_date=_to_date(r.get("date")),
            title=r.get("title"),
            eurlex_url=_eurlex_url(r["celex"]),
            public_url=_eurlex_url(r["celex"]),
            creation_date=_now,
        )
        for r in rows
        if r.get("celex")
    ]
    return build_envelope(
        items=items,
        total=len(items),
        page=1,
        limit=limit,
        published_from=published_from,
        coverage_complete=False,
    )
