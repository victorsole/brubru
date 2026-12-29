"""
Brubru Databases API (MEUB Section 4.2 - Analysis & Strategy).

Powers the "Brubru Databases" tab: the knowledge libraries (EU Canon, Knowledge
Guides, Deep Dives, Catalan law) and the Policy Areas Explorer ("who does what"
across the EU institutions, through the shared PI crosswalk). Read: authenticated.
No Anthropic. All URLs are verified-real (filesystem / committed manifest).
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.database import get_db
from models.user import User
from knowledge_base.eu_calendar_institutions import (
    COMMISSION_DG_NAME, COUNCIL_CONFIGURATIONS, EP_COMMITTEES,
)
from services.tracking.tracked_files_seeder import _interest_list
from services.tracking.pi_committee_crosswalk import (
    PI_TO_COMMITTEES, committees_for_interests, dgs_for_interests,
    council_configs_for_interests, policy_areas_for_interests,
)
from services.partners import beresol_monitors_service as beresol
from services.research import research_sources, document_summariser
from .auth import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/databases", tags=["Brubru Databases"])

# Anchor on the backend/ dir, NOT the repo root: on Railway the deploy app-root
# IS backend/ (Dockerfile lives there), so a repo-root assumption overshoots and
# the canon manifest + guides resolve to a non-existent path -> 0 counts. Same
# pattern as services/ai/context_builder.py. (frontend/public only exists in dev;
# on Railway _PUBLIC simply won't resolve and the disk-based "featured items"
# degrade to empty, which the callers already guard with .is_dir().)
_BACKEND = Path(__file__).resolve().parents[1]
_REPO = _BACKEND.parent
_PUBLIC = _REPO / "frontend" / "public"
_MANIFEST = _BACKEND / "knowledge_base" / "canon_reports.json"
_GUIDES = _BACKEND / "knowledge_base" / "guides"
_KB_CHANGELOG = _BACKEND / "knowledge_base" / "kb_changelog.json"

# Friendly titles for the (few) Catalan translations that exist on disk.
_CATALAN_TITLES = {
    "32016R0679": "RGPD (Reglament general de protecció de dades)",
    "32019D1194": "Decisió (UE) 2019/1194",
    "32019D1194-softcatala": "Decisió (UE) 2019/1194 (Softcatalà)",
    "eu-andorra": "Acord UE-Andorra",
    "tjue-amnistia-catalunya": "La llei d'amnistia per als polítics independentistes catalans davant el Tribunal de Justícia (C-523/24 i C-666/24)",
}


def _rel(url: Optional[str]) -> Optional[str]:
    """Relative path so links work in dev + prod (strip the production host)."""
    if not url:
        return None
    return url.replace("https://brubru.beresol.eu", "").replace("http://brubru.beresol.eu", "") or url


def _manifest() -> List[dict]:
    try:
        return (json.loads(_MANIFEST.read_text(encoding="utf-8")) or {}).get("reports", [])
    except Exception as e:
        logger.warning("[databases] canon manifest unreadable: %s", e)
        return []


def _clean_title(title: Optional[str]) -> str:
    """Drop the SEO suffix some canon titles carry (" | Brubru EU Canon")."""
    if not title:
        return ""
    return re.split(r"\s*\|\s*Brubru", title)[0].strip()


_FAMILY_LABELS = {
    "eu_pharmaceutical": "Pharmaceutical",
    "banking_prudential_basel": "Banking / Basel III",
    "eu_animal_health_sps": "Animal health / SPS",
    "eu_financial_supervision_architecture": "Financial supervision",
    "anti_subsidy_trade_remedies": "Anti-subsidy",
    "anti_dumping_trade_remedies": "Anti-dumping",
    "eu_crypto_digital_finance": "Crypto / digital finance",
    "eu_artificial_intelligence": "Artificial intelligence",
}


def _family_label(family: Optional[str]) -> Optional[str]:
    if not family:
        return None
    return _FAMILY_LABELS.get(family) or family.replace("_", " ").strip().capitalize()


def _eucanon_index_cards() -> Dict[str, dict]:
    """Parse the published eucanon/index.html to enrich canon cards with the
    chips and article/title stats the manifest does not carry. Keyed by CELEX
    and by 'slug:<slug>'. Degrades to {} if the file is missing or changes shape."""
    out: Dict[str, dict] = {}
    idx = _PUBLIC / "eucanon" / "index.html"
    try:
        html = idx.read_text(encoding="utf-8")
    except Exception:
        return out
    for m in re.finditer(r'<article class="canon-card">(.*?)</article>', html, re.S):
        block = m.group(1)
        celex_m = re.search(r'canon-card__celex">\s*CELEX:\s*([0-9A-Za-z]+)', block)
        href_m = re.search(r'href="([^"]+?)/?(?:index\.html)?"\s+class="canon-card__cta"', block)
        chips = [c.strip() for c in re.findall(r'class="chip[^"]*">([^<]+)</span>', block)]
        stats: Dict[str, int] = {}
        for sm in re.finditer(
            r'stat-mini__value">.*?(\d[\d,]*)\s*</div>\s*<div class="stat-mini__label">([^<]+)</div>',
            block, re.S,
        ):
            try:
                stats[sm.group(2).strip().lower()] = int(sm.group(1).replace(",", ""))
            except ValueError:
                continue
        rec = {"chips": chips, "articles": stats.get("articles"), "titles": stats.get("titles")}
        if celex_m:
            out[celex_m.group(1)] = rec
        if href_m:
            out.setdefault("slug:" + href_m.group(1).rstrip("/").split("/")[-1], rec)
    return out


@router.get("/library-stats", summary="Knowledge-library counts + featured items (verified URLs)")
def library_stats(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Counts and a few featured, real-URL items for each Brubru knowledge library:
    EU Canon, Deep Dives, Knowledge Guides, Catalan EU law."""
    reports = _manifest()
    canon = [r for r in reports if r.get("report_type") == "canon"]
    deep = [r for r in reports if r.get("report_type") == "deep_dive"]

    def _items(rows, n=6):
        return [{
            "slug": r.get("slug"), "title": r.get("title"),
            "url": _rel(r.get("public_url")), "languages": r.get("languages") or ["en"],
            "celex": r.get("celex"),
        } for r in rows[:n]]

    # Catalan: featured items = the pages that actually exist on disk (no 404s);
    # the COUNT is the authoritative DB total (matches the public landing page).
    catalan = []
    cat_dir = _PUBLIC / "legislacio-ue-catala"
    if cat_dir.is_dir():
        for d in sorted(cat_dir.iterdir()):
            if d.is_dir() and (d / "index.html").exists():
                catalan.append({"name": d.name,
                                "title": _CATALAN_TITLES.get(d.name, d.name),
                                "url": f"https://brubru.beresol.eu/legislacio-ue-catala/{d.name}/index.html"})
    catalan_count = len(catalan)
    try:
        from models.catalan_translation import CatalanTranslation
        catalan_count = db.query(CatalanTranslation).count() or catalan_count
    except Exception:
        db.rollback()

    guides_count = len(list(_GUIDES.glob("*.md"))) if _GUIDES.is_dir() else 0

    return {
        # A law is an entry with a CELEX: the DPP hub explainer is listed but is not a law.
        "canon": {"count": sum(1 for r in canon if r.get("celex")), "url": "/eucanon/index.html", "items": _items(canon)},
        "deep_dive": {"count": len(deep), "url": "/eucanon/index.html", "items": _items(deep)},
        "guides": {"count": guides_count, "url": "/guides/index.html"},
        "catalan": {"count": catalan_count, "url": "https://brubru.beresol.eu/legislacio-ue-catala/", "items": catalan},
    }


@router.get("/policy-areas", summary="Policy Areas Explorer: who does what across the EU institutions")
def policy_areas(
    my_interests: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """For each EU policy domain, the responsible EP committees, Commission DGs and
    Council configurations (via the shared PI crosswalk + institutional name maps).
    my_interests flags the domains that match the user's policy interests."""
    pi = set(_interest_list(current_user)) if my_interests else set()
    pi_active = bool(pi)

    areas = []
    for domain in PI_TO_COMMITTEES.keys():
        coms = sorted(committees_for_interests([domain]))
        dgs = sorted(dgs_for_interests([domain]))
        cfgs = sorted(council_configs_for_interests([domain]))
        tags = sorted(policy_areas_for_interests([domain]))
        areas.append({
            "name": domain,
            "is_pi_match": domain in pi,
            "committees": [{"code": c, "name": EP_COMMITTEES.get(c, c)} for c in coms],
            "dgs": [{"code": d, "name": COMMISSION_DG_NAME.get(d, d)} for d in dgs],
            "council_configs": [{"code": c, "name": COUNCIL_CONFIGURATIONS.get(c, c)} for c in cfgs],
            "policy_tags": tags,
            "body_count": len(coms) + len(dgs) + len(cfgs),
        })
    # PI matches first, then by breadth of institutional footprint.
    areas.sort(key=lambda a: (a["is_pi_match"], a["body_count"]), reverse=True)
    return {"pi_active": pi_active, "areas": areas}


@router.get("/canon", summary="EU Canon library: the binding-law explainers, newest first")
def canon(current_user: User = Depends(get_current_user)):
    """All EU Canon entries (binding-law explainers) from the committed manifest,
    enriched with the category chips and article/title counts parsed from the
    published index. Each item deep-links to its own explainer page; per-language
    URLs are included where translations exist."""
    reports = [r for r in _manifest() if r.get("report_type") == "canon"]
    enrich = _eucanon_index_cards()
    items = []
    langs_seen = set()
    for r in reports:
        celex = r.get("celex")
        ex = enrich.get(celex or "") or enrich.get("slug:" + (r.get("slug") or "")) or {}
        langs = r.get("languages") or ["en"]
        langs_seen.update(langs)
        items.append({
            "slug": r.get("slug"),
            "title": _clean_title(r.get("title")),
            "celex": celex,
            "doc_type": r.get("doc_type"),
            "year": (r.get("publication_date") or "")[:4] or None,
            "family_label": _family_label(r.get("legal_family")),
            "languages": langs,
            "url": _rel(r.get("public_url")),
            "lang_urls": {k: _rel(v) for k, v in (r.get("lang_urls") or {}).items()},
            "chips": ex.get("chips") or [],
            "articles": ex.get("articles"),
            "titles": ex.get("titles"),
        })
    items.sort(key=lambda x: (x.get("year") or "", x.get("title") or ""), reverse=True)
    return {
        "count": sum(1 for i in items if i.get("celex")),   # laws explained; hubs are listed, not counted
        "site_url": "/eucanon/",
        "languages": len(langs_seen),
        "items": items,
    }


@router.get("/guides", summary="Knowledge Guides library: counts by category")
def guides(current_user: User = Depends(get_current_user)):
    """The knowledge guides that ground Brubru's answers, grouped by category with
    each category's icon, brand colour and guide count parsed from the published
    guides index (kept in sync whenever the index is regenerated)."""
    categories: List[dict] = []
    total = 0
    idx = _PUBLIC / "guides" / "index.html"
    try:
        html = idx.read_text(encoding="utf-8")
        for m in re.finditer(
            r'section__icon" style="background:\s*(#[0-9a-fA-F]{6})[^>]*>\s*'
            r'<span class="mdi (mdi-[a-z0-9-]+)"[^>]*></span>.*?'
            r'section__title">([^<]+)</h2>.*?'
            r'section__subtitle">\s*(\d+)\s*guide',
            html, re.S,
        ):
            count = int(m.group(4))
            categories.append({
                "title": m.group(3).strip(),
                "count": count,
                "color": m.group(1),
                "icon": m.group(2),
            })
            total += count
    except Exception as e:
        logger.warning("[databases] guides index unreadable: %s", e)
    file_count = len(list(_GUIDES.glob("*.md"))) if _GUIDES.is_dir() else 0
    return {
        "count": total or file_count,
        "file_count": file_count,
        "categories": categories,
        "url": "/guides/index.html",
    }


class GuideSummary(BaseModel):
    slug: str
    title: str
    category: str
    summary: str
    procedure_ref: Optional[str] = None
    status: Optional[str] = None
    chars: int
    updated: Optional[str] = None


class GuideListResult(BaseModel):
    count: int
    guides: List[GuideSummary]


class GuideDetail(BaseModel):
    slug: str
    title: str
    category: str
    markdown: str
    chars: int
    updated: Optional[str] = None
    procedure_ref: Optional[str] = None
    status: Optional[str] = None


def _guide_index() -> List[dict]:
    """Every knowledge guide, read from the markdown files themselves.

    The /guides endpoint above derives its category counts by regex-scraping the
    published guides/index.html. That is fine for a headline number but cannot
    name a single guide, which is why the library was browsable only as category
    tiles that bounced the reader out to a static page.

    This reads the source of truth instead: the .md files. Categorisation reuses
    scripts/generate_guides_html.py so a guide lands in the same category here
    as it does on the published index; there is one rule, not two.
    """
    if not _GUIDES.is_dir():
        return []
    try:
        from scripts.generate_guides_html import (
            categorise_guide,
            extract_guide_metadata,
        )
    except Exception as exc:  # pragma: no cover - keeps the tab alive
        logger.warning("[databases] guide metadata helpers unavailable: %s", exc)
        return []

    out: List[dict] = []
    for path in sorted(_GUIDES.glob("*.md")):
        try:
            content = path.read_text(encoding="utf-8")
        except Exception:
            continue
        try:
            meta = extract_guide_metadata(path.stem, content)
            category = meta.get("category") or categorise_guide(
                path.stem, meta.get("title", ""), content
            )
        except Exception:
            meta, category = {"title": path.stem}, "Institutional"

        out.append({
            "slug": path.stem,
            "title": _guide_title(path.stem, content, meta.get("title")),
            "category": category,
            "summary": _guide_summary(content),
            "procedure_ref": meta.get("procedure_ref") or None,
            "status": meta.get("status") or None,
            "chars": len(content),
            "updated": _mtime_iso(path),
        })
    return out


def _guide_title(slug: str, content: str, extracted: Optional[str]) -> str:
    """The guide's real title, whichever shape the file uses.

    Most guides open with a single H1. Two do not, and the shared extractor
    reads line 1 blindly: one file starting at '## QUICK FACTS' surfaced in the
    library as a guide literally called "#QUICK FACTS", and one using YAML
    frontmatter fell back to a title-cased slug. Both are now read properly,
    and anything else degrades to a humanised slug rather than markup.
    """
    first = content.split("\n", 1)[0].strip()
    if first.startswith("# "):
        return first[2:].strip()

    if first == "---":                                  # YAML frontmatter
        for line in content.split("\n")[1:40]:
            if line.strip() == "---":
                break
            m = re.match(r"\s*title:\s*(.+?)\s*$", line)
            if m:
                return m.group(1).strip().strip('"').strip("'")

    if extracted and not extracted.lstrip().startswith("#"):
        return extracted
    return slug.replace("_", " ").replace("-", " ").strip().title()


def _guide_summary(content: str, limit: int = 220) -> str:
    """One plain-sentence gist, taken from the first QUICK FACTS bullet.

    Guides open with a '# Title' then a '## QUICK FACTS' list, so the first
    bullet is the most newsworthy line about the file. Markdown emphasis and
    links are stripped: this is a card subtitle, not a document.
    """
    first = ""
    in_qf = False
    for line in content.split("\n"):
        if "QUICK FACTS" in line:
            in_qf = True
            continue
        if in_qf and line.startswith("##"):
            break
        stripped = line.strip()
        if in_qf and stripped.startswith("- "):
            first = stripped[2:]
            break
    if not first:
        # No QUICK FACTS block: fall back to the first real paragraph.
        for line in content.split("\n"):
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                first = stripped
                break

    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", first)   # links -> label
    text = re.sub(r"[*_`]+", "", text)                       # emphasis
    text = re.sub(r"https?://\S+", "", text)                 # bare urls
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text[:limit].rstrip() + ("..." if len(text) > limit else "")


def _mtime_iso(path: Path) -> Optional[str]:
    try:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(
            path.stat().st_mtime, tz=timezone.utc
        ).date().isoformat()
    except Exception:
        return None


@router.get("/guides/list", response_model=GuideListResult,
            summary="Every knowledge guide, browsable",
            description=(
                "**What it does**\n\n"
                "Lists all of Brubru's knowledge guides individually, with the "
                "category each belongs to, a one-line gist and the date it was "
                "last revised. The companion `/guides` endpoint returns only "
                "counts per category.\n\n"
                "**When to use it**\n\n"
                "The Knowledge Guides library in My EU Bubble > Brubru "
                "Databases, to let a reader search and open a single guide "
                "instead of being sent to a static index page.\n\n"
                "**Input**\n\n"
                "Authentication via Bearer JWT. Optional `category` to filter "
                "and `q` to match against title and summary.\n\n"
                "**Try it**\n\n"
                "`GET /api/databases/guides/list?q=packaging`\n\n"
                "**You get back**\n\n"
                "`count` and `guides`, each with `slug`, `title`, `category`, "
                "`summary`, `chars`, `updated` and, where the guide names one, "
                "`procedure_ref` and `status`. Read one with "
                "`/guides/{slug}`."
            ))
def guides_list(
    category: Optional[str] = Query(None, description="Exact category name"),
    q: Optional[str] = Query(None, description="Match title or summary"),
    current_user: User = Depends(get_current_user),
):
    items = _guide_index()
    if category:
        items = [g for g in items if g["category"] == category]
    if q:
        needle = q.strip().lower()
        items = [
            g for g in items
            if needle in g["title"].lower() or needle in g["summary"].lower()
        ]
    items.sort(key=lambda g: g["title"].lower())
    return {"count": len(items), "guides": items}


@router.get("/guides/{slug}", response_model=GuideDetail,
            summary="Read one knowledge guide",
            description=(
                "**What it does**\n\n"
                "Returns a single knowledge guide's full markdown, so it can be "
                "rendered and read inside the product rather than downloaded as "
                "a file.\n\n"
                "**When to use it**\n\n"
                "When a reader opens a guide from the Knowledge Guides "
                "library.\n\n"
                "**Input**\n\n"
                "Authentication via Bearer JWT. `slug` is the guide's file name "
                "without the .md extension, as returned by `/guides/list`.\n\n"
                "**Try it**\n\n"
                "`GET /api/databases/guides/28th_regime_innovation_act`\n\n"
                "**You get back**\n\n"
                "`slug`, `title`, `category`, `markdown`, `chars`, `updated`, "
                "and `procedure_ref` / `status` where the guide names them. "
                "404 if no guide has that slug."
            ))
def guide_detail(slug: str, current_user: User = Depends(get_current_user)):
    # Resolve against the known slugs rather than building a path from user
    # input, so a crafted slug cannot walk out of the guides directory.
    entry = next((g for g in _guide_index() if g["slug"] == slug), None)
    if entry is None:
        raise HTTPException(status_code=404, detail="Guide not found")
    try:
        markdown = (_GUIDES / f"{slug}.md").read_text(encoding="utf-8")
    except Exception as exc:
        logger.warning("[databases] guide %s unreadable: %s", slug, exc)
        raise HTTPException(status_code=404, detail="Guide not found")
    return {**entry, "markdown": markdown}


class KbChangelogEntry(BaseModel):
    date: str
    action: str            # added | updated | canon | deep_dive
    guide: str
    title: str
    summary: str
    refs: List[str] = []


class KbChangelogResult(BaseModel):
    count: int             # total entries on file
    entries: List[KbChangelogEntry]


@router.get("/kb-changelog", response_model=KbChangelogResult,
            summary="What's new in the knowledge base: dated feed of guide additions and updates")
def kb_changelog(limit: int = Query(20, ge=1, le=200),
                 current_user: User = Depends(get_current_user)):
    """A dated changelog of knowledge-base activity — every guide added or
    materially updated, newest first. Powers the "What's new" strip on the
    Knowledge Guides sub-tab so KB work is visible in the product, not only in
    the chatbot. Source: `knowledge_base/kb_changelog.json`, appended by
    `scripts/kb_changelog.py` whenever the KB changes. Fail-soft to empty."""
    entries: List[dict] = []
    try:
        doc = json.loads(_KB_CHANGELOG.read_text(encoding="utf-8"))
        entries = [e for e in (doc.get("entries") or []) if isinstance(e, dict) and e.get("date")]
    except Exception as e:
        logger.warning("[databases] kb_changelog unreadable: %s", e)
    total = len(entries)
    return {"count": total, "entries": entries[:limit]}


@router.get("/catalan", summary="Dret europeu en català: EU law translated into Catalan")
def catalan(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Catalan translations of EU law. The KPI count is the AUTHORITATIVE total
    from the `catalan_translations` DB (the same source the public landing page
    uses) — NOT a count of the few HTML deep-dives committed to disk. Featured
    items are the on-disk pages that render in-app (no 404s); the CTA opens the
    full public catalogue."""
    # Authoritative count: every translated text in the DB (matches the landing
    # page's total_translations, ~14.9k). Fail-soft to 0 if the table is absent.
    count = 0
    try:
        from models.catalan_translation import CatalanTranslation
        count = db.query(CatalanTranslation).count()
    except Exception:
        db.rollback()

    # Featured items = the verified on-disk deep-dive pages (no dead links).
    items = []
    cat_dir = _PUBLIC / "legislacio-ue-catala"
    if cat_dir.is_dir():
        for d in sorted(cat_dir.iterdir()):
            if d.is_dir() and (d / "index.html").exists():
                items.append({
                    "name": d.name,
                    "title": _CATALAN_TITLES.get(d.name, d.name),
                    "url": f"https://brubru.beresol.eu/legislacio-ue-catala/{d.name}/index.html",
                })
    # Absolute URL so the "Obre les traduccions" CTA always lands on the public
    # static catalogue (a relative path can fall back to the SPA root).
    return {"count": count, "url": "https://brubru.beresol.eu/legislacio-ue-catala/", "items": items}



def _dist_label(url: str, fmt: str) -> str:
    """A short name for the chip.

    Six chips all reading "JSON" tell a reader nothing: on the digital product
    passport card they were legal-framework, sectors, registry, standards,
    data-points and guidance, and nothing on screen distinguished them. The
    endpoint's own last path segment does, and it is also exactly what a
    developer types, so it needs no translation.
    """
    tail = [p for p in (url or "").split("?")[0].rstrip("/").split("/") if p]
    seg = tail[-1] if tail else ""
    # A bare host or a host-root path carries no name of its own.
    if not seg or "." in seg and seg.count(".") > 1:
        return fmt or "link"
    if seg == "dpp" and (fmt or "").upper().startswith("JSON-RPC"):
        return "MCP"
    if seg in ("api", "docs"):
        return {"api": "API", "docs": "docs"}[seg]
    return seg


def _needs_api_key(url: str) -> bool:
    """True when opening this URL in a browser would 401.

    The v1 and v2 surfaces take an API key and nothing else. Everything served
    from the SiteGround host (the guides index, the Catalan legislation, the API
    documentation) is public HTML, and the MCP endpoint answers a plain GET with
    its probe payload.
    """
    return "/api/v1/" in url or "/api/v2/" in url


@router.get("/datasets", summary="Brubru open datasets: the DCAT catalogue of what Brubru publishes")
def datasets_catalogue(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The DCAT catalogue in brubru_dataset_catalog: every dataset Brubru
    publishes, with its distributions (API endpoints, HTML renderings, MCP
    servers), EuroVoc themes, licence and refresh cadence.

    The table existed and was serving DCAT metadata to the outside world while
    nothing in the product read it, so a user could not see what Brubru
    publishes. Descriptions are multilingual; the caller's language is served
    with an English fallback.
    """
    lang = (getattr(current_user, "language", None) or "en")[:2]
    rows = db.execute(text(
        "SELECT dcat_uri, title, title_i18n, description, dcat_theme, distribution, "
        "       license, accrual_periodicity, last_validated_at "
        "FROM brubru_dataset_catalog ORDER BY title"
    )).fetchall()

    out = []
    for r in rows:
        desc = r.description or {}
        titles = r.title_i18n or {}
        out.append({
            "uri": r.dcat_uri,
            # title and description both follow the reader; an English heading
            # over a Catalan body is what this table shipped before 216
            "title": titles.get(lang) or titles.get("en") or r.title,
            # served in the reader's language, English if we have not translated it
            "description": desc.get(lang) or desc.get("en") or "",
            "languages": sorted(desc.keys()),
            "themes": list(r.dcat_theme or []),
            "distributions": [
                {# the tooltip follows the reader too: it was English for
                 # everyone, so hovering a Catalan card produced English
                 "title": ((d.get("title_i18n") or {}).get(lang)
                           or (d.get("title_i18n") or {}).get("en")
                           or d.get("title")),
                 "format": d.get("format"),
                 "label": _dist_label(d.get("access_url") or "", d.get("format") or ""),
                 "url": d.get("access_url"),
                 # /api/v1/* and /api/v2/* authenticate by brubru_live_ API key
                 # ONLY: they reject a session token, so a browser click on one
                 # returns a raw 401 JSON blob. The UI must not render these as
                 # if they were downloads. Flagged here rather than sniffed in
                 # the frontend, because the rule belongs with the auth it
                 # describes.
                 "requires_api_key": _needs_api_key(d.get("access_url") or "")}
                for d in (r.distribution or [])
            ],
            "license": r.license,
            "updated": (r.accrual_periodicity or ""),
            "last_validated": r.last_validated_at.isoformat() if r.last_validated_at else None,
        })
    return {"count": len(out), "lang": lang, "datasets": out}

@router.get("/beresol-monitors", summary="Beresol Monitors: the partner policy-intelligence feed index")
def beresol_monitors(current_user: User = Depends(get_current_user)):
    """The list of Beresol policy-intelligence monitors (defence, capital markets,
    tariffs, AI, quantum, startups, gold...). Each links to its public dashboard
    and, via /beresol-monitors/{slug}, to a full digest. Live from the Beresol
    Monitor API (Bearer auth). Returns available:false when the key is unset or the
    upstream is unreachable, so the UI can show an honest state."""
    if not beresol.has_key():
        return {"available": False, "reason": "no_key", "monitors": []}
    try:
        data = beresol.list_monitors()
        return {"available": True, "source_url": "https://beresol.eu",
                "count": len(data["monitors"]), **data}
    except Exception as e:  # noqa: BLE001 - degrade gracefully for the UI
        logger.warning("[databases] beresol index failed: %s", e)
        return {"available": False, "reason": "unreachable", "monitors": []}


@router.get("/beresol-monitors/{slug}", summary="Beresol Monitors: one monitor's digest")
def beresol_monitor_detail(slug: str, current_user: User = Depends(get_current_user)):
    """A single Beresol monitor's digest: title, dashboard URL, scrape date and the
    sanitised HTML/plain-text body. available:false when missing or unreachable."""
    if not beresol.has_key():
        return {"available": False, "reason": "no_key"}
    if not re.fullmatch(r"[a-z0-9-]{1,40}", slug or ""):
        return {"available": False, "reason": "bad_slug"}
    try:
        data = beresol.get_monitor(slug)
    except Exception as e:  # noqa: BLE001
        logger.warning("[databases] beresol monitor %s failed: %s", slug, e)
        return {"available": False, "reason": "unreachable"}
    if data is None:
        return {"available": False, "reason": "not_found"}
    return {"available": True, **data}


@router.get("/research-sources", summary="Research & Evidence: curated, PI-aware source launchpad")
def research_sources_catalogue(
    my_interests: bool = Query(False),
    current_user: User = Depends(get_current_user),
):
    """The curated Tier-1 catalogue of EU research/evidence publishers (foresight
    anchors + CORDIS, JRC Knowledge Centres, the Publications Office catalogue and
    flagship DG publishers). Each card is PI-tagged and its search link PI-seeded."""
    pi = _interest_list(current_user) if my_interests else []
    return research_sources.build_catalogue(pi)


@router.get("/research-feed/{source_id}", summary="Research & Evidence: recent documents from one source (read-through)")
def research_feed(source_id: str, current_user: User = Depends(get_current_user)):
    """Live read-through of a source's publications RSS feed (no storage). Returns
    recent documents the user can open or summarise. Empty for deep-link-only sources."""
    if not re.fullmatch(r"[a-z0-9_-]{1,40}", source_id or ""):
        return {"items": []}
    return {"items": research_sources.read_through(source_id)}


class _SummaryRequest(BaseModel):
    url: str


@router.post("/research-summary", summary="Research & Evidence: full-document AI summary (non-Anthropic)")
async def research_summary(
    req: _SummaryRequest,
    current_user: User = Depends(get_current_user),
):
    """Fetch a publication (HTML or PDF), summarise the whole document in plain
    language, and add a personalised 'how this is useful to you' tied to the user's
    policy interests. Mistral -> GPT-4 -> Gemini (no Anthropic); cached per URL."""
    if not re.match(r"^https?://", req.url or ""):
        return {"available": False, "reason": "bad_url"}
    pi = _interest_list(current_user)
    try:
        return {"available": True, **(await document_summariser.summarise(req.url, pi))}
    except Exception as e:  # noqa: BLE001 - honest UI state on any failure
        logger.warning("[databases] research summary failed for %s: %s", req.url, e)
        return {"available": False, "reason": "failed"}
