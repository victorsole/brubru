"""
Council Watch API (MEUB Section 3) - what the Council of the EU is doing on the
user's topics, through the shared Policy-Interest lens.

A unified timeline of Council activity: configuration MEETINGS (from the calendar,
PI-matched by Council configuration) + OUTCOMES / press (from the EU news feed,
PI-matched by keyword). Complements the Votes tab (how member states voted) and
My EU Calendar (when). Read: Yellow+. No Anthropic.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import date, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import or_, func
from sqlalchemy.orm import Session, defer

from core.database import get_db
from models.user import User
from models.eu_calendar import EUCalendarEvent
from models.eu_news_item import EuNewsItem
from models.ep_vote import EpVote
from services.tracking.tracked_files_seeder import _interest_list
from services.tracking.pi_committee_crosswalk import (
    committees_for_interests, council_configs_for_interests, keywords_for_interests,
)
from services.linking.emeeting_links import count_council_watch_documents, council_watch_documents
from .auth import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/council-watch", tags=["Council Watch"])

_COUNCIL_INST = ("COUNCIL", "EUROPEAN_COUNCIL")


def _require_yellow(user: User):
    if not user or user.subscription_tier == "white":
        raise HTTPException(status_code=403, detail="Council Watch requires Yellow or Blue tier.")


def _pi(user: User):
    interests = _interest_list(user)
    return (council_configs_for_interests(interests) if interests else set(),
            keywords_for_interests(interests) if interests else set())


# The lists show the newest rows only, so each tile counts its list's own query, never the rows fetched.
_REGISTER_LISTED = 2000
_REGISTER = "source_slug = 'consilium_register' AND category = 'document'"
# The interest lens reads a short document whole and only the head of a long one: a long report mentions
# everything (a 72,000-character macro-financial paper reached a copper refiner on "energy" and "nature"),
# so it must match on its title. _LENS_TSV is the expression of idx_inst_pub_council_lens (migration 403):
# change them together, or the database reads every document again (about 50 s a load, B212).
_LENS_WHOLE_BELOW, _LENS_HEAD = 15000, 3000
_LENS_TSV = ("to_tsvector('simple'::regconfig, CASE WHEN octet_length(html_content) < "
             f"{_LENS_WHOLE_BELOW} THEN html_content ELSE left(html_content, {_LENS_HEAD}) END)")
_SHORT_KEYWORDS = 3                       # distinct interest words that make a short document relevant
# The list and the tiles are asked for together and need the same matching: done once, kept a few minutes.
_LENS_SECONDS, _LENS_KEPT = 300, 64
_LENS_CACHE: dict = {}
_LENS_LOCKS: dict = {}


def _meeting_query(db, user, my_interests, search):
    q = db.query(EUCalendarEvent).filter(EUCalendarEvent.institution.in_(_COUNCIL_INST))
    if my_interests:
        configs, kws = _pi(user)
        clauses = []
        if configs:
            clauses.append(EUCalendarEvent.council_configuration.in_(list(configs)))
        for kw in kws:
            clauses.append(EUCalendarEvent.title.ilike(f"%{kw}%"))
        if clauses:
            q = q.filter(or_(*clauses))
    if search:
        q = q.filter(EUCalendarEvent.title.ilike(f"%{search}%"))
    return q


def _meeting_items(db, user, my_interests, search) -> List[dict]:
    q = _meeting_query(db, user, my_interests, search)
    rows = q.order_by(EUCalendarEvent.start_date.desc()).limit(120).all()
    return [{
        "kind": "meeting",
        "date": r.start_date.isoformat() if r.start_date else None,
        "title": r.title,
        "configuration": r.council_configuration,
        "summary": r.description,
        "url": r.agenda_url or r.source_url,
        "institution": r.institution.value if hasattr(r.institution, "value") else r.institution,
    } for r in rows]


def _outcome_query(db, user, my_interests, search):
    q = db.query(EuNewsItem).options(defer(EuNewsItem.body_txt), defer(EuNewsItem.body_html)).filter(
        EuNewsItem.institution == "COUNCIL")
    if my_interests:
        _configs, kws = _pi(user)
        if kws:
            clauses = []
            for kw in kws:
                clauses.append(EuNewsItem.title.ilike(f"%{kw}%"))
                clauses.append(EuNewsItem.summary.ilike(f"%{kw}%"))
            q = q.filter(or_(*clauses))
    if search:
        q = q.filter(EuNewsItem.title.ilike(f"%{search}%"))
    return q


def _outcome_items(db, user, my_interests, search) -> List[dict]:
    q = _outcome_query(db, user, my_interests, search)
    rows = q.order_by(EuNewsItem.news_date.desc()).limit(80).all()
    return [{
        "kind": "outcome",
        "date": r.news_date.isoformat() if r.news_date else None,
        "title": r.title,
        "configuration": None,
        "summary": r.summary,
        "url": r.source_url,
        "image_url": r.image_url,
    } for r in rows]


def _document_lens(user, my_interests):
    committees, kws = set(), set()
    if my_interests:
        interests = _interest_list(user)
        if interests:
            committees = committees_for_interests(interests)
            kws = keywords_for_interests(interests)
    return committees, kws


def _document_items(db, user, my_interests, search) -> List[dict]:
    """Council texts transmitted to EP committees (eMeeting `council_document`):
    the Council's decisions under consent procedures, its first-reading positions,
    its budget position. Lens: the committees and keywords of the user's interests."""
    committees, kws = _document_lens(user, my_interests)
    rows = council_watch_documents(db, committees, kws, search, limit=80)
    return [{
        "kind": "document",
        "date": r["meeting_date"].isoformat() if r["meeting_date"] else None,
        "title": r["title"] or r["item_title"] or r["reference"] or "Council document",
        "configuration": None,
        "summary": r["item_title"] if r["item_title"] and r["item_title"] != r["title"] else None,
        "url": r["url"],
        "reference": r["reference"],
        "committee": r["committee_code"],
        "procedure_ref": r["procedure_ref"],
        "is_pdf": bool(r["is_pdf"]),
    } for r in rows]


# Council configuration code -> the name its agendas are headed with.
_CONFIG_NAME = {
    "AGRIFISH": "Agriculture and Fisheries", "COMPET": "Competitiveness",
    "ECOFIN": "Economic and Financial Affairs", "EPSCO": "Employment, Social Policy",
    "ENVI": "Environment", "ENV": "Environment", "EYCS": "Education, Youth, Culture",
    "EDUC": "Education, Youth, Culture", "FAC": "Foreign Affairs", "GAC": "General Affairs",
    "JHA": "Justice and Home Affairs", "TTE": "Transport, Telecommunications and Energy",
}


def _tsquery(keyword: str) -> tuple:
    """A keyword as (a text-search query, whether its pattern must confirm it). One word is exact in the index,
    as a stem ("industr" finds "industry") unless padded with spaces (" ai "). Several words are asked for
    anywhere in the text and the pattern then checks they stand together: asking the index for the phrase made
    the database rebuild each candidate's index entry, 1.7 s for "data act" alone."""
    words = re.findall(r"[a-z0-9]+", keyword.lower())
    if not words:
        return "", False
    words[-1] += "" if keyword != keyword.strip() else ":*"
    return " & ".join(words), len(words) > 1


def _lens_sql(configs, kws) -> tuple:
    """(WITH clause, condition, parameters) of the documents that are relevant to these interests: an interest
    word in the title, one of the user's Council configurations (its name in the title, or its code in the
    document header), or a short document whose text holds three distinct interest words."""
    params: dict = {}
    ors, ctes = [], []
    # Word-boundary regex, not ILIKE: "sme" matched inside "assessment" (28 Sep 2026). \y is PostgreSQL's
    # boundary. Boundary at the start only, so stems match; at both ends for keywords padded with spaces.
    alts, queries = [], []
    for kw in sorted(kws):
        core = re.escape(kw.strip().lower())
        if not core:
            continue
        alts.append(rf"\y{core}\y" if kw != kw.strip() else rf"\y{core}")
        query, confirm = _tsquery(kw)
        if query:
            queries.append((query, alts[-1] if confirm else None))
    if alts:
        ors.append("title ~* :kwrx")
        params["kwrx"] = "(" + "|".join(alts) + ")"
    codes = []
    for j, code in enumerate(sorted(configs)):
        ors.append(f"title ILIKE :cn{j}")
        params[f"cn{j}"] = f"%{_CONFIG_NAME.get(code, code)}%"
        codes.append(f"(oj <-> cons <-> {code.lower()})")
    if codes:
        ctes.append(f"code_hits AS (SELECT id FROM institutional_publications WHERE {_REGISTER} "
                    f"AND {_LENS_TSV} @@ to_tsquery('simple', :codes))")
        ors.append("id IN (SELECT id FROM code_hits)")
        params["codes"] = " | ".join(codes)
    if len(queries) >= _SHORT_KEYWORDS:
        each = " UNION ALL ".join(
            f"SELECT id FROM institutional_publications WHERE {_REGISTER} "
            f"AND octet_length(html_content) < {_LENS_WHOLE_BELOW} AND {_LENS_TSV} @@ to_tsquery('simple', :q{i})"
            + (f" AND html_content ~* :p{i}" if pattern else "")
            for i, (_, pattern) in enumerate(queries))
        ctes.append(f"short_hits AS (SELECT id FROM ({each}) h GROUP BY id HAVING count(*) >= {_SHORT_KEYWORDS})")
        ors.append("id IN (SELECT id FROM short_hits)")
        params.update({f"q{i}": q for i, (q, _) in enumerate(queries)})
        params.update({f"p{i}": p for i, (_, p) in enumerate(queries) if p})
    return ("WITH " + ", ".join(ctes) if ctes else ""), "(" + " OR ".join(ors) + ")" if ors else "", params


def _register_query(db, search, today: str, lens=None) -> tuple:
    """(the newest rows, how many match, how many of those meet from today on)."""
    from sqlalchemy import text as _text
    with_, condition, params = lens or ("", "", {})
    where, params = _REGISTER + (f" AND {condition}" if condition else ""), {**params, "today": today}
    if search:
        where += " AND (title ILIKE :s OR external_id ILIKE :s)"
        params["s"] = f"%{search}%"
    rows = db.execute(_text(f"""
        {with_}
        SELECT external_id, title, url, published_date, extra_metadata->>'meeting_date' AS meeting_date,
               left(coalesce(summary, ''), 600) AS summary, count(*) OVER () AS matched,
               count(CASE WHEN extra_metadata->>'meeting_date' >= :today THEN 1 END) OVER () AS upcoming
          FROM institutional_publications
         WHERE {where}
         ORDER BY coalesce((extra_metadata->>'meeting_date')::date, published_date) DESC NULLS LAST, external_id
         LIMIT {_REGISTER_LISTED}"""), params).mappings().all()
    return (rows, int(rows[0]["matched"]), int(rows[0]["upcoming"])) if rows else ([], 0, 0)


def _lens_register(db, user, search) -> tuple:
    """_register_query under the user's interests, shared by the list and the tiles for a few minutes."""
    configs, kws = _pi(user)
    if not configs and not kws:
        return [], 0, 0
    today = date.today().isoformat()
    key = (frozenset(configs), frozenset(kws), search or "", today)
    with _LENS_LOCKS.setdefault(key, threading.Lock()):      # the second caller waits for the first's answer
        held = _LENS_CACHE.get(key)
        if held and time.monotonic() - held[0] < _LENS_SECONDS:
            return held[1]
        lens = _lens_sql(configs, kws)
        found = _register_query(db, search, today, lens) if lens[1] else ([], 0, 0)
        if len(_LENS_CACHE) >= _LENS_KEPT:
            _LENS_CACHE.clear()
            _LENS_LOCKS.clear()
        _LENS_CACHE[key] = (time.monotonic(), found)
        return found


def _register_items(db, user, my_interests, search, seen: Optional[dict] = None) -> List[dict]:
    """The Council's OWN register (28 Sep 2026): working-party meeting notices,
    Council and Coreper agendas and standard documents, discovered by reference on
    data.consilium (scripts/discover_council_documents.py). The layer below the
    ministerial meetings: which working party meets on what, and when.

    `seen` receives how many match and how many of those are still to meet."""
    rows, matched, upcoming = (_lens_register(db, user, search) if my_interests
                               else _register_query(db, search, date.today().isoformat()))
    if seen is not None:
        seen.update(matched=matched, upcoming=upcoming)
    out = []
    for r in rows:          # the list endpoint paginates
        when = r["meeting_date"] or (r["published_date"].isoformat() if r["published_date"] else None)
        out.append({
            "kind": "register",
            "date": (when or "")[:10] or None,
            # Listing-route titles carry page furniture ("... Also available in: BG SV").
            "title": re.sub(r"\s+Also available in:.*$", "", r["title"] or "").strip() or r["external_id"],
            "configuration": None,
            "summary": r["summary"] or None,
            "url": r["url"],
            "reference": r["external_id"],
            "meeting_date": r["meeting_date"],
            "is_pdf": bool(r["url"] and r["url"].endswith("/pdf")),
        })
    return out


def _register_count(db, search, today: str):
    """(documents, upcoming) of the register without the interest lens: the list's own filter, counted."""
    from sqlalchemy import text as _text
    where, params = "source_slug = 'consilium_register' AND category = 'document'", {"today": today}
    if search:
        where += " AND (title ILIKE :s OR external_id ILIKE :s)"
        params["s"] = f"%{search}%"
    row = db.execute(_text(
        "SELECT count(*), count(CASE WHEN extra_metadata->>'meeting_date' >= :today THEN 1 END) "
        f"FROM institutional_publications WHERE {where}"), params).fetchone()
    return int(row[0]), int(row[1])


def _register_figures(db, user, my_interests, today: str):
    """(documents, upcoming): every document that matches, not the rows the list holds."""
    if not my_interests:
        return _register_count(db, None, today)
    seen: dict = {}
    _register_items(db, user, my_interests, None, seen)
    return seen["matched"], seen["upcoming"]


@router.get("")
def list_activity(
    my_interests: bool = Query(True),
    kind: str = Query("all", description="all | meeting | outcome | document | register"),
    search: Optional[str] = Query(None),
    limit: int = Query(60, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Unified Council activity feed (meetings, outcomes, Council documents and the Council's own register), PI-filtered, newest first.

    `total` counts everything that matches; `listed` is how many of them paging reaches (the newest of each kind)."""
    _require_yellow(user)
    items: List[dict] = []
    total, seen = 0, {}
    if kind in ("all", "meeting"):
        items += _meeting_items(db, user, my_interests, search)
        total += _meeting_query(db, user, my_interests, search).count()
    if kind in ("all", "outcome"):
        items += _outcome_items(db, user, my_interests, search)
        total += _outcome_query(db, user, my_interests, search).count()
    if kind in ("all", "document"):
        items += _document_items(db, user, my_interests, search)
        total += count_council_watch_documents(db, *_document_lens(user, my_interests), search)
    if kind in ("all", "register"):
        register = _register_items(db, user, my_interests, search, seen)
        items += register
        total += seen.get("matched", 0) if my_interests else _register_count(db, search, date.today().isoformat())[0]
    items.sort(key=lambda x: x["date"] or "", reverse=True)
    pi_active = my_interests and bool(any(_pi(user)))
    return {"total": total, "listed": len(items), "pi_active": pi_active,
            "items": items[offset:offset + limit]}


class SummariseRequest(BaseModel):
    title: str
    summary: Optional[str] = None
    kind: str = "meeting"
    configuration: Optional[str] = None
    lang: str = "en"


_SUM_CACHE: dict = {}  # content-hash -> summary (in-process)


@router.post("/summarise")
async def summarise(
    payload: SummariseRequest,
    user: User = Depends(get_current_user),
):
    """AI 'what this means' for a Council item, in the user's language. Qwen via HF
    (NO Anthropic). Cached in-process by content + language."""
    _require_yellow(user)
    from services.transcript_summary_service import LANG_NAMES
    lang = (payload.lang or "en").lower()
    lname = LANG_NAMES.get(lang, "English")
    import hashlib
    key = hashlib.md5(f"{payload.title}|{payload.summary}|{lang}".encode("utf-8")).hexdigest()
    if key in _SUM_CACHE:
        return {"summary": _SUM_CACHE[key], "lang": lang, "cached": True}

    kind = {"meeting": "meeting",
            "document": "document transmitted to the European Parliament (such as a "
                        "Council decision, a first-reading position or its budget position)",
            "register": "document from its public register (a working party's notice of "
                        "meeting and agenda, a Council or Coreper agenda, or a standard document)",
            }.get(payload.kind, "outcome / press item")
    cfg = f" ({payload.configuration} configuration)" if payload.configuration else ""
    prompt = (
        f"This is a Council of the EU {kind}{cfg}. In 2-3 sentences, written in "
        f"{lname}, explain what it concerns and why it matters for an EU policy "
        "professional. Be concrete and factual; no preamble, no quotes.\n\n"
        f"Title: {payload.title}\n\nDetails: {(payload.summary or '')[:3000]}"
    )
    try:
        from services.ai.huggingface_service import get_huggingface_service
        out = await get_huggingface_service().chat_completion(
            model="Qwen/Qwen3-30B-A3B-Instruct-2507:featherless-ai",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=220, temperature=0.2,
        )
        out = (out or "").strip()
    except Exception as e:
        logger.warning("[council-watch] summarise failed: %s", e)
        out = None
    if not out:
        # Hugging Face is out of credits (HTTP 402 since ~24 Sep 2026), which made this
        # button fail for every item. The chat chain's open-model lanes take over.
        import services.ai.multi_provider_service as mps
        for name in ("CerebrasProvider", "GeminiProvider", "MistralProvider", "ScalewayProvider"):
            try:
                prov = getattr(mps, name)()
                if not prov.is_available:
                    continue
                resp = await prov.generate(system_prompt="You explain EU Council documents plainly.",
                                           messages=[{"role": "user", "content": prompt}],
                                           max_tokens=260, temperature=0.2)
                out = (getattr(resp, "message", "") or "").strip()
                if out:
                    break
            except Exception as e:  # noqa: BLE001
                logger.info("[council-watch] %s failed: %s", name, str(e)[:120])
    if not out:
        raise HTTPException(status_code=502, detail="Could not generate summary.")
    _SUM_CACHE[key] = out
    return {"summary": out, "lang": lang, "cached": False}


@router.get("/permreps")
def permreps(user: User = Depends(get_current_user)):
    """The 27 Member State Permanent Representations to the EU (+ Catalonia) - the
    member states' working level at the Council. Curated directory, links only."""
    _require_yellow(user)
    from knowledge_base.permanent_representations import PERMREPS
    return {"items": PERMREPS, "total": sum(1 for p in PERMREPS if not p.get("region"))}


@router.get("/stats")
def stats(
    my_interests: bool = Query(True),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """KPIs for the Council Watch dashboard."""
    _require_yellow(user)
    configs, _kws = _pi(user)
    meetings = _meeting_query(db, user, my_interests, None)
    today = date.today()
    register, register_upcoming = _register_figures(db, user, my_interests, today.isoformat())
    council_votes = db.query(func.count(EpVote.id)).filter(EpVote.level == "council").scalar() or 0
    present_configs = meetings.with_entities(EUCalendarEvent.council_configuration).distinct().all()
    return {
        "pi_active": my_interests and bool(configs),
        "upcoming_meetings": meetings.filter(EUCalendarEvent.start_date >= today).count(),
        "total_meetings": meetings.count(),
        "recent_outcomes": _outcome_query(db, user, my_interests, None)
        .filter(EuNewsItem.news_date >= today - timedelta(days=90)).count(),
        "your_configurations": sorted(c for (c,) in present_configs if c),
        "council_votes": int(council_votes),
        "council_documents": count_council_watch_documents(db, *_document_lens(user, my_interests)),
        "register_documents": register,
        "register_upcoming": register_upcoming,
    }
