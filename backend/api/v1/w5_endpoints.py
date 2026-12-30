"""
W5 P2 endpoints: /research-publications (unified), /officials, /tenders.

- /research-publications  — unified EPRS + STOA + JRC + ART + ECA. Backed by
                            eprs_publications today; STOA/JRC/ART/ECA tracked
                            via the `source` filter when ingested.
- /officials              — EU Who is Who registry.
- /tenders                — TED public-procurement notices (existing tenders table).
"""

from core.identifiers import resolve_row
from core.identifiers import PkInt
import logging
from datetime import date, datetime, time
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, func, or_, text
from sqlalchemy.orm import Session, defer

from core.database import get_db
from models.eprs_publication import EPRSPublication
from models.eu_official import EUOfficial
from models.tender import Tender
from models.user import User

from ._row_dates import row_updated
from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope
from services.funding.shared_fields import (
    AMOUNT_EUR_RULE, amount_eur_sql, amount_range_orm, brussels_day, cut_summary, item_amount_eur, legacy,
    page_amounts_eur,
)
from ._search import text_match
from api.v1._date_bounds import UpperBoundDatetime
from api.v1._pagination import stable
from api.v1._change_window import orm_order

logger = logging.getLogger(__name__)

research_router = APIRouter(prefix="/research-publications", tags=["v1-research-publications"])
officials_router = APIRouter(prefix="/officials", tags=["v1-officials"])
tenders_router = APIRouter(prefix="/tenders", tags=["v1-tenders"])


# ============================================================================
# /research-publications — unified EPRS + STOA + JRC + ART + ECA
# ============================================================================


class ResearchPublicationItem(BaseModel):
    id: str
    source: str  # eprs | stoa | jrc | art | eca
    publication_id: Optional[str] = None
    title: str
    publication_type: Optional[str] = None
    publication_date: Optional[datetime] = None
    authors: list = Field(default_factory=list)
    summary: Optional[str] = None
    policy_areas: list = Field(default_factory=list)
    committees: list = Field(default_factory=list)
    related_celex_numbers: list = Field(default_factory=list)
    related_procedures: list = Field(default_factory=list)
    html_url: Optional[str] = None
    pdf_url: Optional[str] = None
    last_updated: Optional[datetime] = None


@research_router.get(
    "",
    response_model=PaginatedResponse[ResearchPublicationItem],
    summary="EU in-house research publications — Parliament, Commission, Council, Court of Auditors",
    description="""**What it does**
Returns a unified feed of research publications from the five major EU in-house research services: (1) EPRS — the European Parliament's Research Service, (2) STOA — Panel for the Future of Science and Technology (also EP), (3) JRC — Joint Research Centre (Commission's in-house science service), (4) ART — Analysis and Research Team (Council Secretariat), (5) ECA — European Court of Auditors. Each row carries the source, the publication title and type, the authors, the summary, the policy-area tags, related procedures + CELEX cross-references, and both HTML + PDF URLs.

**When to use it**
Research outputs from these five services are the highest-quality input into EU policymaking before formal proposals drop — they signal what the EP / Commission / Council think is policy-relevant. Use this endpoint to monitor a specific service (filter by `source`), search for research on a topic (`q`), or cross-reference a regulation (`celex`) with the research that anticipated it.

**Input**
- `source` — `eprs` / `stoa` / `jrc` / `art` / `eca`.
- `q` — substring search on title + summary.
- `publication_type` — service-specific (e.g. `briefing`, `study`, `at-a-glance`, `in-depth_analysis`).
- `committee` — 4-letter EP committee code (for EPRS/STOA, the requesting committee).
- `procedure_ref` — OEIL reference for cross-linked publications.
- `celex` — CELEX cross-link.
- `published_from`, `published_to` — date filter.
- `updated_from` — incremental sync.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/research-publications?source=jrc&q=climate
GET /api/v1/research-publications?committee=ENVI&published_from=2026-01-01
```

**You get back**
A `PaginatedResponse[ResearchPublicationItem]` envelope. Each item carries `source`, `publication_id`, `title`, `publication_type`, `publication_date`, `authors`, `summary`, `policy_areas`, `committees`, `related_celex_numbers`, `related_procedures`, `html_url`, `pdf_url`, `last_updated`.

**Data freshness**
Synced once per week (Sunday 05:00 UTC, weekly tier) — STOA/JRC/ART publish a handful of pieces per week each. EPRS is currently fully populated; STOA/JRC/ART/ECA are tracked via the `source` field as ingestion ships. Backed by `backend/scripts/sync_eprs_publications.py` + future `sync_research.py`.""",
)
def list_research_publications(
    request: Request,
    source: Optional[str] = Query(None, description="eprs | stoa | jrc | art | eca"),
    q: Optional[str] = Query(None),
    publication_type: Optional[str] = Query(None),
    committee: Optional[str] = Query(None),
    procedure_ref: Optional[str] = Query(None),
    celex: Optional[str] = Query(None),
    published_from: Optional[date] = Query(None),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ResearchPublicationItem]:
    # All four sources (eprs, stoa, jrc, art, eca) live in eprs_publications,
    # discriminated by the `source` column (migration 041).
    query = db.query(EPRSPublication)
    filters = []
    if source:
        filters.append(EPRSPublication.source == source.lower())
    if publication_type:
        filters.append(EPRSPublication.publication_type == publication_type.lower())
    if committee:
        filters.append(EPRSPublication.committees.any(committee.upper()))
    if procedure_ref:
        filters.append(EPRSPublication.related_procedures.any(procedure_ref))
    if celex:
        filters.append(EPRSPublication.related_celex_numbers.any(celex.upper()))
    if published_from:
        filters.append(EPRSPublication.publication_date >= published_from)
    if published_to:
        filters.append(EPRSPublication.publication_date <= datetime.combine(published_to, time.max))
    if updated_from:
        filters.append(EPRSPublication.last_updated >= updated_from)
    if q:
        like = f"%{q}%"
        filters.append(or_(EPRSPublication.title.ilike(like), EPRSPublication.summary.ilike(like)))
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    rows = (
        # id breaks ties: 521 rows share 255 dates, and OFFSET over a tie is unstable.
        stable(query.order_by(EPRSPublication.publication_date.desc().nullslast(), EPRSPublication.id.desc()))
        .offset((page - 1) * limit).limit(limit).all()
    )
    data = [
        ResearchPublicationItem(
            id=str(r.id), source=getattr(r, "source", "eprs") or "eprs",
            publication_id=r.publication_id, title=r.title,
            publication_type=r.publication_type.value if hasattr(r.publication_type, "value") else (str(r.publication_type) if r.publication_type else None),
            publication_date=r.publication_date,
            authors=list(r.authors or []), summary=r.summary,
            policy_areas=list(r.policy_areas or []), committees=list(r.committees or []),
            related_celex_numbers=list(r.related_celex_numbers or []),
            related_procedures=list(r.related_procedures or []),
            html_url=r.html_url, pdf_url=r.pdf_url, last_updated=r.last_updated,
        )
        for r in rows
    ]
    return build_envelope(data, total=total, page=page, limit=limit,
                          published_from=published_from, published_to=published_to,
                          updated_from=updated_from)


# ============================================================================
# /officials — EU Who is Who
# ============================================================================


class OfficialItem(BaseModel):
    id: str
    slug: str
    name: str
    title: Optional[str] = None
    role: Optional[str] = None
    institution_slug: str
    dg: Optional[str] = None
    cabinet: Optional[str] = None
    country: Optional[str] = None
    city: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    bio_url: Optional[str] = None
    photo_url: Optional[str] = None
    portfolio: Optional[str] = None
    policy_areas: list = Field(default_factory=list)
    is_active: bool = True
    last_updated: Optional[datetime] = None
    # The 5 mandatory Brubru v1 datapoints. Officials are person records,
    # not documents — public_url is the bio page; body_txt/html are composed
    # from name + title + role + institution + DG + cabinet + portfolio +
    # contact details; document_date is null (people aren't dated);
    # creation_date stamps the API call.
    public_url: Optional[str] = Field(None, description="Canonical citizen URL — the bio page (or Whoiswho profile).")
    body_txt: Optional[str] = Field(None, description="Plain-text composition: name + title + role + institution + DG + cabinet + portfolio + contact details.")
    body_html: Optional[str] = Field(None, description="HTML composition of the same fields. Includes the photo when available.")
    document_date: Optional[date] = Field(None, description="Null — officials are not dated documents.")
    creation_date: Optional[datetime] = Field(None, description="Time of this fetch.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


def _official_public_url(r) -> Optional[str]:
    """Return the citizen URL for an official. ONLY the cached bio_url —
    we don't synthesise fallbacks because every alternative we tried just
    lands on the generic Whoiswho landing page (the SPA is fully JS-rendered
    and the search query string is decorative on first load). Honest null
    until a Whoiswho re-scrape populates bio_url for every official."""
    return r.bio_url or None


def _compose_official_body(r) -> tuple:
    """Compose body_txt + body_html from an EUOfficial row. No upstream HTTP."""
    import html as _html
    parts_txt: list = []
    parts_html: list = []
    parts_html.append(f"<h2>{_html.escape(r.name or '?')}</h2>")
    if r.photo_url:
        parts_html.append(f'<img src="{_html.escape(r.photo_url)}" alt="Official portrait" />')
    if r.name:
        parts_txt.append(r.name)
    kv = []
    if r.title:
        kv.append(("Title", r.title))
    if r.role:
        kv.append(("Role", r.role))
    if r.institution_slug:
        kv.append(("Institution", r.institution_slug))
    if r.dg:
        kv.append(("Directorate-General", r.dg))
    if r.cabinet:
        kv.append(("Cabinet", r.cabinet))
    if r.portfolio:
        kv.append(("Portfolio", r.portfolio))
    if r.country:
        kv.append(("Country", r.country))
    if r.city:
        kv.append(("City", r.city))
    if r.email:
        kv.append(("Email", r.email))
    if r.phone:
        kv.append(("Phone", r.phone))
    if r.policy_areas:
        kv.append(("Policy areas", ", ".join(r.policy_areas)))
    for k, v in kv:
        parts_txt.append(f"{k}: {v}")
        parts_html.append(f"<p><strong>{_html.escape(k)}:</strong> {_html.escape(str(v))}</p>")
    body_txt = "\n".join(parts_txt) if parts_txt else None
    body_html = "<article>" + "".join(parts_html) + "</article>" if parts_html else None
    return body_txt, body_html


@officials_router.get(
    "",
    response_model=PaginatedResponse[OfficialItem],
    summary="EU officials directory — who runs each institution, DG, cabinet (Whoiswho)",
    description="""**What it does**
Returns a directory of EU officials across the institutional landscape — Commissioners, Heads of Cabinet, Directors-General, Deputy DGs, Directors, Heads of Unit — sourced from the Publications Office's Whoiswho directory. Each row carries the official's name, title, role, institution / DG / cabinet, country of nationality, posting city, contact details (email / phone when public), bio page URL, photo, portfolio, and active-status flag. Scrape-noise rows (filter-bar labels, postal-address artifacts, alternate-script duplicates) are filtered out at query time.

**When to use it**
To find the right contact for an outreach campaign ("who heads the AI unit in DG CNECT?"), build an org-chart visualisation, or look up who recently moved to a new role. The bio URLs deep-link to the official's Whoiswho page where the full posting history is available.

**Input**
- `institution_slug` — e.g. `european-commission`, `european-parliament`.
- `dg` — DG code uppercased (e.g. `COMP`, `CLIMA`).
- `cabinet` — cabinet name (e.g. `Ribera`).
- `country` — ISO-2 of nationality.
- `is_active` — boolean (defaults to true; pass `false` to include retired officials).
- `q` — substring search on name + role + title.
- `updated_from` — incremental sync.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/officials?dg=COMP&q=director
GET /api/v1/officials?institution_slug=european-parliament&country=NL
```

**You get back**
A `PaginatedResponse[OfficialItem]` envelope sorted alphabetically by name. Each item carries `slug`, `name`, `title`, `role`, `institution_slug`, `dg`, `cabinet`, `country`, `city`, `email`, `phone`, `bio_url`, `photo_url`, `portfolio`, `policy_areas`, `is_active`, plus a composed `body_txt`/`body_html` (full contact-card) and the 5 envelope-level datapoints (`public_url = bio_url`).

**Data freshness**
Synced once per month (1st of month, 02:00 UTC, monthly tier) from op.europa.eu/en/web/who-is-who. Senior officials change at cabinet reshuffles (once per Von der Leyen term) + a handful of mid-cycle moves; monthly sync is enough. Scraper queued for full re-ingest; current data reflects a partial backfill.""",
)
async def list_officials(
    request: Request,
    institution_slug: Optional[str] = Query(None),
    dg: Optional[str] = Query(None),
    cabinet: Optional[str] = Query(None),
    country: Optional[str] = Query(None),
    is_active: Optional[bool] = Query(True),
    q: Optional[str] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[OfficialItem]:
    query = db.query(EUOfficial)
    # Filter out scrape-noise rows. The original Whoiswho JSON-LD scrape
    # picked up several patterns of non-person text:
    #   1. "— Committees Afet, Sede,"  (filter-bar UI label)
    #   2. "(postal office Box: ...)"  (institution header rendered as name)
    #   3. "(NATURE & Circular"        (truncated section heading)
    #   4. "(Έλενα Κουντουρα)"          (alternate-script name shown in
    #                                    parentheses next to the real Latin
    #                                    name; produces duplicate rows for
    #                                    the same person)
    # Hide all of those by default. The underlying rows stay in DB so a
    # future PDF-based re-ingest from the Publications Office Whoiswho
    # PDFs (op.europa.eu/webpub/wiw/pdf/EUWhoiswho_*_EN.pdf) can replace
    # them cleanly.
    filters = [
        ~EUOfficial.name.op("~")(r"^[—–\-]"),
        ~EUOfficial.name.op("~")(r"^[a-z]"),
        # Names starting with "(" are the noise patterns 2/3/4 above.
        ~EUOfficial.name.op("~")(r"^\("),
        # Defensive: explicit "postal office" / "Postal address" matches
        # in case the leading paren is stripped somewhere upstream.
        ~EUOfficial.name.ilike("%postal office%"),
        ~EUOfficial.name.ilike("%Postal address%"),
        func.length(EUOfficial.name) >= 4,
    ]
    if institution_slug:
        filters.append(EUOfficial.institution_slug == institution_slug)
    if dg:
        filters.append(EUOfficial.dg == dg.upper())
    if cabinet:
        filters.append(EUOfficial.cabinet == cabinet)
    if country:
        filters.append(EUOfficial.country == country.upper())
    if is_active is not None:
        filters.append(EUOfficial.is_active == is_active)
    if q:
        like = f"%{q}%"
        filters.append(or_(EUOfficial.name.ilike(like), EUOfficial.role.ilike(like), EUOfficial.title.ilike(like)))
    if updated_from:
        filters.append(EUOfficial.last_updated >= updated_from)
    if filters:
        query = query.filter(and_(*filters))

    total = query.count()
    # id breaks ties: names repeat (7,898 rows, 7,491 names); OFFSET over a tie is unstable.
    rows = stable(query.order_by(EUOfficial.name.asc(), EUOfficial.id.asc())).offset((page - 1) * limit).limit(limit).all()
    now = datetime.utcnow()
    data: list = []
    for r in rows:
        body_txt, body_html = _compose_official_body(r)
        data.append(OfficialItem(
            id=str(r.id), slug=r.slug, name=r.name, title=r.title, role=r.role,
            institution_slug=r.institution_slug, dg=r.dg, cabinet=r.cabinet,
            country=r.country, city=r.city, email=r.email, phone=r.phone,
            bio_url=r.bio_url, photo_url=r.photo_url,
            portfolio=r.portfolio, policy_areas=list(r.policy_areas or []),
            is_active=bool(r.is_active), last_updated=r.last_updated,
            # 5 mandatory datapoints
            public_url=_official_public_url(r),
            body_txt=body_txt,
            body_html=body_html,
            creation_date=now,
            updated_date=row_updated(r),
        ))
    return build_envelope(data, total=total, page=page, limit=limit, updated_from=updated_from)


@officials_router.get(
    "/{slug}",
    response_model=OfficialItem,
    summary="Look up one EU official by their slug — full contact card with photo + portfolio",
    description="""**What it does**
Fetches a single EU official by their stable slug. Returns the same shape as the list endpoint, including the composed contact-card body and the link to their Whoiswho bio page.

**When to use it**
After locating an official via the list endpoint, use this to fetch the full record (with photo + composed body) for embedding in a contact card or briefing note.

**Input**
- `slug` (path) — stable slug for the official (returned in `slug` from the list endpoint, derived from name + role).

**Try it**
```
GET /api/v1/officials/jean-eric-paquet-director-general-dg-rtd
```

**You get back**
A single `OfficialItem` (same shape as the list endpoint's `data[i]`), or HTTP 404 with `reason_code: not_found`.

**Data freshness**
Same as the list endpoint — monthly 1st-of-month 02:00 UTC sync from op.europa.eu/en/web/who-is-who.""",
)
def get_official_detail(
    slug: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> OfficialItem:
    # The list publishes `id`; the slug keeps working.
    r = resolve_row(db, EUOfficial, slug, natural_keys=("slug",))
    if not r:
        raise HTTPException(status_code=404, detail={
            "error": f"Official slug={slug} not found",
            "reason_code": "not_found",
            "resource": "official",
            "id": slug,
        })
    body_txt, body_html = _compose_official_body(r)
    return OfficialItem(
        id=str(r.id), slug=r.slug, name=r.name, title=r.title, role=r.role,
        institution_slug=r.institution_slug, dg=r.dg, cabinet=r.cabinet,
        country=r.country, city=r.city, email=r.email, phone=r.phone,
        bio_url=r.bio_url, photo_url=r.photo_url,
        portfolio=r.portfolio, policy_areas=list(r.policy_areas or []),
        is_active=bool(r.is_active), last_updated=r.last_updated,
        public_url=r.bio_url,
        body_txt=body_txt,
        body_html=body_html,
        creation_date=datetime.utcnow(),
        updated_date=row_updated(r),
    )


# ============================================================================
# /tenders — TED public procurement
# ============================================================================


class TenderItem(BaseModel):
    id: int
    publication_number: str
    notice_id: Optional[str] = None
    form_type: Optional[str] = Field(None, description="TED form type: planning (prior information notices), competition, result, cont-modif, dir-awa-pre, consultation, completion; legacy for pre-eForms notices.")
    notice_subtype: Optional[str] = Field(None, description="The eForms notice type: pin-only, pin-rtl, cn-standard, cn-social, can-standard ...")
    title: str
    description: Optional[str] = None
    contracting_authority: Optional[str] = Field(None, description="The buyer, as the notice names it (the funding standard's name, also on the F&T Portal tenders and the award notices).")
    official_name: Optional[str] = Field(None, **legacy("contracting_authority"))
    buyer_country: Optional[str] = None
    buyer_legal_type: Optional[str] = Field(None, description="The buyer's eForms legal type (BT-11): la (local authority), ra (regional authority), cga (central government authority), eu-ins-bod-ag (EU institution, body or agency), body-pl-la (body governed by public law controlled by a local authority) ...")
    buyer_level: Optional[str] = Field(None, description="local | regional | national | eu | international, from buyer_legal_type; null when the notice's legal type does not say (a plain body governed by public law, public undertaking, defence contractor...).")
    procedure_type: Optional[str] = None
    cpv_codes: list = Field(default_factory=list)
    cpv_main: Optional[str] = None
    contract_nature: Optional[str] = None
    estimated_value: Optional[float] = None
    estimated_value_currency: str = "EUR"
    deadline: Optional[datetime] = Field(None, description="The submission deadline (the funding standard's name, as on every other tender and call list).")
    questions_deadline: Optional[datetime] = Field(None, description="The last day to ask the buyer questions about the call (TED BT-13, first lot), where the notice states one. It is NOT the submission deadline, which is `deadline` and usually falls later.")
    documents_url: Optional[str] = Field(None, description="The procurement documents' page, where the notice gives one (held for the notices Brubru reads from the Funding & Tenders Portal).")
    publication_date: Optional[datetime] = Field(None, **legacy("document_date"))
    submission_deadline: Optional[datetime] = Field(None, **legacy("deadline"))
    has_lots: bool = False
    lot_count: Optional[int] = None
    ted_url: Optional[str] = Field(None, **legacy("public_url"))
    summary: Optional[str] = Field(None, description="The start of the notice's description, cut at a word end near 300 characters (TED's own summary is empty on every notice).")
    # The funding standard's shared fields (28 Oct 2026)
    item_type: str = Field("tender", description="Always tender: a TED notice.")
    body_code: Optional[str] = Field(None, description="Null: TED notices come from buyers across Europe, not from one EU body; the buyer is official_name.")
    body_name: Optional[str] = Field(None, description="Null, as body_code.")
    amount_eur: Optional[float] = Field(None, description=f"estimated_value in euros: {AMOUNT_EUR_RULE}.")
    sme_suitability_score: Optional[float] = None
    source: Optional[str] = Field(None, description=(
        "ted: a TED notice. ft_portal: an EU institution's notice from the Funding & Tenders Portal, copied into "
        "this list for the Tenderator on 29 Sep 2026; the same notice is on /ft-calls-for-tenders (see same_as) "
        "and leaves this list on the legacy date (Phase 4)."))
    same_as: List[str] = Field(default_factory=list, description=(
        "The same notice on another Brubru list (its item URL): the F&T Portal's copy of a TED notice, the "
        "portal notice an ft_portal item copies, or the portal's tender of the procedure the notice states "
        "(`contract_folder_id`, since 30 Oct 2026). Empty when Brubru holds it once."))
    contract_folder_id: Optional[str] = Field(None, description=(
        "The procedure id the notice states (eForms ContractFolderID); an EU institution's F&T Portal tender is "
        "this id with -CN, -PIN ... (since 30 Oct 2026)."))
    status: Optional[str] = Field(None, description=(
        "open | closed | forthcoming | unknown. TED publishes none: it is set daily from the notice type and "
        "its own deadline (award and modification notices closed, a passed deadline closed, a prior "
        "information notice without a deadline forthcoming, a call for competition whose notice states no "
        "deadline unknown)."))
    last_synced_at: Optional[datetime] = Field(None, **legacy("updated_date", note="not the same value: when Brubru last re-read the notice, whether or not it changed; null on notices not re-read since the field was added"))
    updated_at: Optional[datetime] = Field(None, **legacy("updated_date"))
    # The contracted datapoints. Until 1 October 2026 this model carried none of
    # them, so /api/v2/funding/tenders returned public_url and document_date null
    # on EVERY row while the TED notice link and the publication date sat on the
    # same item as ted_url and publication_date.
    public_url: Optional[str] = Field(
        None, description="The notice's page on TED (its ted_url).")
    document_date: Optional[datetime] = Field(
        None, description="The date the notice was published on TED.")
    creation_date: Optional[datetime] = Field(
        None, description="When Brubru first captured this notice.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Same value as updated_at; updated_date is the name every Brubru item uses.")
    # Absent from the payload on all 39,423 rows until 2 Oct 2026 (GovClipping walk):
    # the notice's own text sat in description/summary but no body field carried it.
    body_txt: Optional[str] = Field(None, description="The notice's text: its description and summary as published on TED, with buyer, procedure and value.")
    body_html: Optional[str] = Field(None, description="The same text as HTML.")

    @model_validator(mode="after")
    def _standard_names(self):
        # One name per concept (Phase 2 step 4, 28 Oct 2026): the standard fields carry the legacy ones' values.
        self.contracting_authority = self.contracting_authority or self.official_name
        self.deadline = self.deadline or self.submission_deadline
        return self


def _tender_body(r) -> tuple:
    """(body_txt, body_html) from the notice's own published fields, nothing added."""
    from api.v1._body import compose_html_from_sections
    value = (f"{r.estimated_value:,.0f} {r.estimated_value_currency or 'EUR'}"
             if r.estimated_value else None)
    html, txt, _ = compose_html_from_sections([
        ("Description", r.description),
        ("Summary", r.summary if (r.summary or "") != (r.description or "") else None),
        ("Buyer", r.official_name),
        ("Buyer country", r.buyer_country),
        ("Procedure", r.procedure_type),
        ("Contract nature", r.contract_nature),
        ("Estimated value", value),
        ("Submission deadline", str(r.submission_deadline) if r.submission_deadline else None),
        ("Questions deadline", str(r.questions_deadline) if getattr(r, "questions_deadline", None) else None),
    ], threshold=1)
    if txt and r.title:
        txt = f"{r.title}\n\n{txt}"
    return txt, html


# A notice's value in euros (amount_eur): at the ECB reference rate of its publication day (Phase 2 step 6).
_TED_AMOUNT = dict(table="tenders", key="id", amount="estimated_value", currency="estimated_value_currency",
                   day=brussels_day("publication_date", "timestamptz"))
# The same figure in the query, for min_amount_eur / max_amount_eur and order=amount (step 6b).
_TED_EUR = amount_eur_sql(_TED_AMOUNT["amount"], _TED_AMOUNT["currency"], _TED_AMOUNT["day"])


def _tender_order(order: Optional[str]):
    """The list's order: recent (default) | oldest | deadline (the nearest first) | amount (the largest
    value in euros first), or a sync order."""
    sync = orm_order(order, Tender.created_at, Tender.updated_at, Tender.id) if order else None
    if sync:
        return sync
    return {
        "oldest": (Tender.publication_date.asc().nullslast(), Tender.id.asc()),
        "deadline": (Tender.submission_deadline.asc().nullslast(), Tender.id.asc()),
        "amount": (text(f"{_TED_EUR} DESC NULLS LAST"), Tender.id.desc()),
    }.get(order or "recent", (Tender.publication_date.desc().nullslast(), Tender.id.desc()))


def ted_list_deferred() -> tuple:
    """The columns a TED list never serves, left in the database: the stored eForms XML (57 KB a notice
    on average) and its parsed copies sent ~6 MB a page out of the database for nothing (23 Oct 2026)."""
    return (defer(Tender.xml_content), defer(Tender.raw_json), defer(Tender.lots), defer(Tender.sme_analysis),
            defer(Tender.award_criteria), defer(Tender.selection_criteria), defer(Tender.exclusion_grounds),
            defer(Tender.minimum_requirements))


def tender_item(r, converted: dict, same_as: Optional[dict] = None) -> TenderItem:
    """One TED notice as the list serves it (also built by /funding/opportunities, Phase 3b).
    `converted`: the page's euro figures from page_amounts_eur(db, rows, **_TED_AMOUNT); `same_as`: the
    page's copies from ted_same_as()."""
    return TenderItem(
        source="ft_portal" if getattr(r, "source", None) == "ft_portal" else "ted",
        same_as=(same_as or {}).get(r.id, []),
        id=r.id, publication_number=r.publication_number, notice_id=r.notice_id,
        form_type=r.form_type, notice_subtype=r.notice_subtype, contract_folder_id=getattr(r, "contract_folder_id", None),
        title=r.title, description=r.description,
        official_name=r.official_name, buyer_country=r.buyer_country,
        buyer_legal_type=r.buyer_legal_type, buyer_level=r.buyer_level,
        procedure_type=r.procedure_type, cpv_codes=list(r.cpv_codes or []),
        cpv_main=r.cpv_main, contract_nature=r.contract_nature,
        estimated_value=r.estimated_value, estimated_value_currency=r.estimated_value_currency or "EUR",
        publication_date=r.publication_date, submission_deadline=r.submission_deadline,
        questions_deadline=getattr(r, "questions_deadline", None),
        has_lots=bool(r.has_lots), lot_count=r.lot_count, ted_url=r.ted_url, documents_url=r.documents_url,
        summary=r.summary or cut_summary(r.description), sme_suitability_score=r.sme_suitability_score,
        amount_eur=item_amount_eur(r.estimated_value, r.estimated_value_currency, converted, r.id),
        status=r.status, last_synced_at=r.last_synced_at, updated_at=r.updated_at,
        public_url=r.ted_url, document_date=r.publication_date,
        creation_date=getattr(r, "first_seen", None) or getattr(r, "created_at", None),
        updated_date=row_updated(r),
        **dict(zip(("body_txt", "body_html"), _tender_body(r))),
    )


def ted_same_as(db: Session, rows, base: str) -> dict:
    """TED row id -> the same notice's item on /ft-calls-for-tenders (O104, exact keys): the portal's
    re-listing of a TED notice under its TED number, or the portal notice an ft_portal row copies
    (publication_number 'FT-<reference>'). One query a page."""
    ids = [r.id for r in rows]
    if not ids:
        return {}
    out: dict = {}
    for tid, fid in db.execute(text(
            "SELECT t.id, x.id FROM tenders t JOIN ft_calls_for_tenders x ON NOT x.is_test AND "
            "((x.tender_reference = t.publication_number AND x.source_url LIKE '%ted.europa.eu%') OR "
            "(t.source = 'ft_portal' AND t.publication_number = 'FT-' || x.tender_reference) OR "
            # the portal's tender of the procedure the notice states (ContractFolderID, O104 c)
            "(t.contract_folder_id IS NOT NULL AND regexp_replace(x.tender_reference, '-[A-Z]+$', '') = t.contract_folder_id)) "
            "WHERE t.id = ANY(:ids)"), {"ids": ids}).fetchall():
        out.setdefault(tid, []).append(f"{base.rstrip('/')}/api/v2/funding/ft-calls-for-tenders/{fid}")
    return out


async def tenders_page(
    request: Request,
    q: Optional[str] = Query(None, description="Substring on title + description + summary + official_name (the contracting authority, so you can search by buyer)."),
    buyer_country: Optional[str] = Query(None, description="ISO 3166-1 alpha-2"),
    procedure_type: Optional[str] = Query(None),
    contract_nature: Optional[str] = Query(None, description="works | supplies | services"),
    cpv_main: Optional[str] = Query(None),
    cpv_code: Optional[str] = Query(None, description="Match any CPV in cpv_codes"),
    form_type: Optional[str] = Query(None, description="planning | competition | result | cont-modif | dir-awa-pre | consultation | completion | bri | legacy"),
    notice_subtype: Optional[str] = Query(None, description="eForms notice type, e.g. pin-only, cn-standard"),
    buyer_level: Optional[str] = Query(None, description="local | regional | national | eu | international"),
    buyer_legal_type: Optional[str] = Query(None, description="eForms buyer legal type code, e.g. la, ra, cga, eu-ins-bod-ag"),
    currency: Optional[str] = Query(None, description="ISO 4217 code of estimated_value, e.g. EUR"),
    min_value: Optional[float] = Query(None, description="estimated_value >= value, in the notice's own currency"),
    max_value: Optional[float] = Query(None, description="estimated_value <= value, in the notice's own currency"),
    deadline_from: Optional[date] = Query(None, description="submission_deadline >= value"),
    deadline_to: Optional[date] = Query(None),
    published_from: Optional[date] = Query(None, description="publication_date >= value"),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
    status: Optional[str] = None,
    created_from: Optional[datetime] = None,
    created_to: Optional[datetime] = None,
    order: Optional[str] = None,
    min_amount_eur: Optional[float] = None,
    max_amount_eur: Optional[float] = None,
) -> PaginatedResponse[TenderItem]:
    # The stored eForms XML (57 KB a notice on average) and its parsed copies are never served by
    # the list; loading them sent ~6 MB a page out of the database for nothing (23 Oct 2026).
    query = db.query(Tender).options(*ted_list_deferred())
    filters = []
    if buyer_country:
        filters.append(Tender.buyer_country == buyer_country.upper())
    if procedure_type:
        filters.append(Tender.procedure_type == procedure_type)
    if contract_nature:
        filters.append(Tender.contract_nature == contract_nature.lower())
    if cpv_main:
        filters.append(Tender.cpv_main == cpv_main)
    if cpv_code:
        filters.append(Tender.cpv_codes.any(cpv_code))
    if form_type:
        filters.append(Tender.form_type == form_type)
    if notice_subtype:
        filters.append(Tender.notice_subtype == notice_subtype)
    if buyer_level:
        filters.append(Tender.buyer_level == buyer_level.lower())
    if buyer_legal_type:
        filters.append(Tender.buyer_legal_type == buyer_legal_type.lower())
    if currency:
        filters.append(Tender.estimated_value_currency == currency.upper())
    if min_value is not None:
        filters.append(Tender.estimated_value >= min_value)
    if max_value is not None:
        filters.append(Tender.estimated_value <= max_value)
    if deadline_from:
        filters.append(Tender.submission_deadline >= deadline_from)
    if deadline_to:
        filters.append(Tender.submission_deadline <= datetime.combine(deadline_to, time.max))
    if published_from:
        filters.append(Tender.publication_date >= published_from)
    if published_to:
        filters.append(Tender.publication_date <= datetime.combine(published_to, time.max))
    if updated_from:
        filters.append(Tender.updated_at >= updated_from)
    if updated_to:
        filters.append(Tender.updated_at <= updated_to)
    if status:
        filters.append(Tender.status == status)
    if created_from:
        filters.append(Tender.created_at >= created_from)
    if created_to:
        filters.append(Tender.created_at <= created_to)
    if q:
        # official_name is the CONTRACTING AUTHORITY, and profiling by organisation is
        # the commonest thing a caller does with a tender API. It was returned in every
        # response but not searchable, so q="High-Performance Computing Joint
        # Undertaking" found 0 while both of that body's notices sat in the corpus.
        #
        # text_match adds the other half: accent-folding (4,158 of 9,146 buyer names
        # carry diacritics, so an unaccented spelling found nothing) and word
        # boundaries for short terms (q=CAD returned 280 ACCORD-CADRE and Fassade
        # hits, none of them about CAD). See api/v1/_search.py.
        cond = text_match(q, Tender.title, Tender.description, Tender.summary,
                          Tender.official_name)
        if cond is not None:
            filters.append(cond)
    if filters:
        query = query.filter(and_(*filters))
    query = amount_range_orm(query, min_amount_eur, max_amount_eur, _TED_EUR)

    total = query.count()
    rows = (
        # id breaks ties. TED stamps a whole day with one publication_date, so
        # without it OFFSET pages overlapped: a 2,014-row harvest held 1,446 ids.
        stable(query.order_by(*_tender_order(order)))
        .offset((page - 1) * limit).limit(limit).all()
    )
    converted = page_amounts_eur(db, rows, **_TED_AMOUNT)
    same = ted_same_as(db, rows, str(request.base_url))
    data = [tender_item(r, converted, same) for r in rows]
    return build_envelope(data, total=total, page=page, limit=limit,
                          published_from=published_from, published_to=published_to,
                          updated_from=updated_from, updated_to=updated_to)


# The route: v1's parameters; its query is tenders_page, which /api/v2/funding/tenders also calls
# with the funding standard's filters (28 Oct 2026).
@tenders_router.get(
    "",
    response_model=PaginatedResponse[TenderItem],
    summary="EU public procurement tenders (TED — Tenders Electronic Daily)",
    description="""**What it does**
Returns public-procurement tender notices from TED (Tenders Electronic Daily) — the EU's official journal for procurement, where every supplement to the OJ for above-threshold contracts is published. Covers tenders from the Commission, EP, Council, agencies, and Member State buyers obliged to publish at EU level. Each row carries the publication number, the title + description, the buying authority, the procedure type, the CPV codes (Common Procurement Vocabulary), the estimated value, the publication date, the submission deadline, lots information, and an SME-suitability score.

**When to use it**
For consultancies / SMEs looking for EU funding opportunities — filter by `cpv_main` for your sector, set `min_value` / `max_value` for relevant contract sizes, and use `deadline_from` / `deadline_to` to scope to bidding-feasible windows. The `sme_suitability_score` (0-1) is Brubru's heuristic on how SME-friendly a tender is based on value + lots + complexity.

**Input**
- `q` — substring search on title + description + summary + `official_name`, so a buyer name such as `European High Performance Computing Joint Undertaking` matches.
- `buyer_country` — ISO-2.
- `procedure_type` — TED procedure type code.
- `contract_nature` — `works` / `supplies` / `services`.
- `cpv_main`, `cpv_code` — CPV filter.
- `form_type` — TED form type: `planning` (prior information notices), `competition`, `result`, `cont-modif`; `legacy` for pre-eForms notices.
- `notice_subtype` — eForms notice type, e.g. `pin-only`, `cn-standard`.
- `buyer_level` — `local` / `regional` / `national` / `eu` / `international`; `buyer_legal_type` — the eForms code itself (`la`, `ra`, `cga`, `eu-ins-bod-ag` ...).
- `min_value`, `max_value` — estimated-value range, in the notice's OWN currency (`estimated_value_currency`: SEK, PLN, CZK ... as well as EUR). Add `currency=EUR` to compare euros with euros.
- `currency` — ISO 4217 code of the estimated value.
- `deadline_from`, `deadline_to` — submission_deadline window.
- `published_from`, `published_to` — publication date window.
- `updated_from`, `updated_to` — incremental sync.
- `limit` (default 50, max 100), `page` (1-indexed).

**Try it**
```
GET /api/v1/tenders?cpv_main=72000000&min_value=50000
GET /api/v1/tenders?buyer_country=BE&contract_nature=services
```

**You get back**
A `PaginatedResponse[TenderItem]` envelope. Each item carries `publication_number`, `notice_id`, `form_type`, `notice_subtype`, `title`, `description`, `contracting_authority`, `buyer_country`, `buyer_legal_type`, `buyer_level`, `procedure_type`, `cpv_codes`, `cpv_main`, `contract_nature`, `estimated_value` + `estimated_value_currency`, `deadline`, `questions_deadline` (the last day to ask the buyer questions, TED BT-13; not the submission deadline), `documents_url`, `has_lots`, `lot_count`, `summary`, `sme_suitability_score`, `status`, plus `public_url`, `document_date` and `updated_date`. `source` is `ted` for a TED notice and `ft_portal` for an EU institution's Funding & Tenders Portal notice copied into this list for the Tenderator (306 on 29 Oct 2026; they leave this list on the legacy date); `same_as` links the same notice on `/api/v2/funding/ft-calls-for-tenders`, so a client reading both lists can keep one. The older names stay beside them, marked legacy in the schema: `official_name` (= `contracting_authority`), `submission_deadline` (= `deadline`), `publication_date` (= `document_date`), `ted_url` (= `public_url`), `updated_at` (= `updated_date`) and `last_synced_at` (when Brubru last re-read the notice).

**Data freshness**
Synced once per day at 04:00 UTC (daily tier) from ted.europa.eu — TED publishes daily by definition (the "Daily" in the name). Backed by `backend/scripts/backfill_tenders_description.py`.""",
)
async def list_tenders(
    request: Request,
    q: Optional[str] = Query(None, description="Substring on title + description + summary + official_name (the contracting authority, so you can search by buyer)."),
    buyer_country: Optional[str] = Query(None, description="ISO 3166-1 alpha-2"),
    procedure_type: Optional[str] = Query(None),
    contract_nature: Optional[str] = Query(None, description="works | supplies | services"),
    cpv_main: Optional[str] = Query(None),
    cpv_code: Optional[str] = Query(None, description="Match any CPV in cpv_codes"),
    form_type: Optional[str] = Query(None, description="planning | competition | result | cont-modif | dir-awa-pre | consultation | completion | bri | legacy"),
    notice_subtype: Optional[str] = Query(None, description="eForms notice type, e.g. pin-only, cn-standard"),
    buyer_level: Optional[str] = Query(None, description="local | regional | national | eu | international"),
    buyer_legal_type: Optional[str] = Query(None, description="eForms buyer legal type code, e.g. la, ra, cga, eu-ins-bod-ag"),
    currency: Optional[str] = Query(None, description="ISO 4217 code of estimated_value, e.g. EUR"),
    min_value: Optional[float] = Query(None, description="estimated_value >= value, in the notice's own currency"),
    max_value: Optional[float] = Query(None, description="estimated_value <= value, in the notice's own currency"),
    deadline_from: Optional[date] = Query(None, description="submission_deadline >= value"),
    deadline_to: Optional[date] = Query(None),
    published_from: Optional[date] = Query(None, description="publication_date >= value"),
    published_to: Optional[date] = Query(None),
    updated_from: Optional[datetime] = Query(None),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Upper bound of the incremental-sync window, on the same change date as updated_from. A bare date covers that whole day."),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TenderItem]:
    return await tenders_page(request=request, q=q, buyer_country=buyer_country, procedure_type=procedure_type, contract_nature=contract_nature, cpv_main=cpv_main, cpv_code=cpv_code, form_type=form_type, notice_subtype=notice_subtype, buyer_level=buyer_level, buyer_legal_type=buyer_legal_type, currency=currency, min_value=min_value, max_value=max_value, deadline_from=deadline_from, deadline_to=deadline_to, published_from=published_from, published_to=published_to, updated_from=updated_from, updated_to=updated_to, limit=limit, page=page, user=user, db=db)


@tenders_router.get(
    "/{tender_id}",
    response_model=TenderItem,
    summary="Look up one TED tender by its internal numeric id",
    description="""**What it does**
Fetches a single TED tender by its Brubru-internal integer id. Returns the same shape as the list endpoint, including CPV codes + lot details + the TED URL for the official notice.

**When to use it**
After locating a tender via the list endpoint, use this to fetch the full record (with description + all CPV codes) for embedding in a bid-tracker UI.

**Input**
- `tender_id` (path) — Brubru integer id (returned in `id` from the list endpoint).

**Try it**
```
GET /api/v1/tenders/12345
```

**You get back**
A single `TenderItem` (same shape as the list endpoint's `data[i]`), or HTTP 404 with `reason_code: not_found`.

**Data freshness**
Same as the list endpoint — daily 04:00 UTC sync from ted.europa.eu.""",
)
async def get_tender_detail(
    request: Request,
    tender_id: PkInt,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> TenderItem:
    r = db.query(Tender).filter(Tender.id == tender_id).first()
    if not r:
        raise HTTPException(status_code=404, detail={
            "error": f"Tender id={tender_id} not found",
            "reason_code": "not_found",
            "resource": "tender",
            "id": str(tender_id),
        })
    converted = page_amounts_eur(db, [r], **_TED_AMOUNT)
    return tender_item(r, converted, ted_same_as(db, [r], str(request.base_url)))
