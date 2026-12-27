"""
/api/v1/meps — Members of the European Parliament (live from EP Open Data REST API v2).

Proxies https://data.europarl.europa.eu/api/v2/meps with 6h in-memory cache.
"""

import logging
import re
import time
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import asyncio
import unicodedata

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from core.database import get_db
from models.user import User
from services import api_snapshots
from ._change_window import (
    SYNC_FIELDS_DOC, SYNC_ORDERS, SYNC_PARAMS_DOC, UpperBoundDatetime, any_window, validate_window,
)
from ._deps import api_user_with_rate_limit
from ._envelope import PaginatedResponse, build_envelope

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/meps", tags=["v1-meps"])

EP_API_BASE = "https://data.europarl.europa.eu/api/v2"
EP_PROFILE_URL = "https://www.europarl.europa.eu/meps/en/{id}"
_CACHE: Dict[str, tuple] = {}  # key -> (timestamp, data)
_TTL = 6 * 60 * 60  # 6h


class MEPItem(BaseModel):
    id: Optional[str] = None
    full_name: Optional[str] = None
    country: Optional[str] = None
    group: Optional[str] = Field(None, description="The MEP's political group: EPP, S&D, PfE, ECR, Renew, Greens/EFA, The Left, ESN or NI.")
    group_id: Optional[str] = Field(None, description="The group's EP Open Data id (org/7150).")
    role: Optional[str] = None
    profile_url: Optional[str] = None
    # The 5 mandatory Brubru v1 datapoints. MEPs are person records — public_url
    # is the EP profile page; body fields are composed from the EP Open Data
    # profile (name + citizenship + honorific + active political-group + role
    # + first-elected date + membership history). document_date is the start
    # of the MEP's most recent / active MEMBER_PARLIAMENT membership.
    public_url: Optional[str] = Field(None, description="Canonical citizen URL — the EP MEP profile page.")
    body_txt: Optional[str] = Field(None, description="Plain-text composition: full name, citizenship, active political group + role, mandate start, membership history.")
    body_html: Optional[str] = Field(None, description="HTML composition of the same fields. Includes the MEP portrait when available.")
    document_date: Optional[date] = Field(None, description="Start date of the MEP's current/most-recent MEMBER_PARLIAMENT membership.")
    creation_date: Optional[datetime] = Field(None, description="When Brubru first recorded this MEP (daily snapshot of the current term; null for older terms).")
    updated_date: Optional[datetime] = Field(None, description="When this MEP's record last changed: group, role, country, membership history, leaving Parliament. A day with no change does not move it.")
    in_office: Optional[bool] = Field(None, description="True while the MEP sits in Parliament; false for a member of the current term who has left. Null for older terms.")

    @model_validator(mode="after")
    def _group_by_name(self):
        # The live profile and the daily snapshot both hold the EP's id ("org/7150").
        if self.group and (str(self.group).startswith(("org/", "http")) or str(self.group).isdigit()):
            self.group_id = self.group_id or _org_id(self.group)
            self.group = group_acronym(self.group)
        return self


SNAPSHOT_DATASET = "meps_term_10"

# EP Open Data names every body an MEP belongs to by id ("org/7150"). The labels come from
# its corporate-bodies list (knowledge_base/ep_corporate_bodies.json, refreshed by
# scripts/refresh_ep_corporate_bodies.py). Until 16 Oct 2026 `group` and the membership
# history served the ids themselves.
_BODIES: Optional[Dict[str, list]] = None
# The EP labels two groups by their French acronym; Brubru names them as the amendments
# endpoint does. Full names from each group's EP Open Data record (read 16 Oct 2026).
_GROUP_EN = {"PPE": "EPP", "Verts/ALE": "Greens/EFA"}
_GROUP_NAMES = {
    "EPP": "Group of the European People's Party (Christian Democrats)",
    "S&D": "Group of the Progressive Alliance of Socialists and Democrats in the European Parliament",
    "PfE": "Patriots", "ECR": "European Conservatives and Reformists",
    "Renew": "Renew Europe", "Greens/EFA": "The Greens/European Free Alliance",
    "The Left": "The Left - GUE/NGL", "NI": "Non-attached Members", "ESN": "Sovereignists",
}
_KIND = {
    "EU_POLITICAL_GROUP": "political group", "NATIONAL_POLITICAL_GROUP": "national party",
    "COMMITTEE_PARLIAMENTARY_STANDING": "committee", "COMMITTEE_PARLIAMENTARY_SUB": "subcommittee",
    "COMMITTEE_PARLIAMENTARY_SPECIAL": "special committee", "COMMITTEE_PARLIAMENTARY_TEMPORARY": "temporary committee",
    "COMMITTEE_PARLIAMENTARY_JOINT": "joint committee", "DELEGATION_PARLIAMENTARY": "delegation",
    "DELEGATION_PARLIAMENTARY_ASSEMBLY": "delegation to a parliamentary assembly",
    "DELEGATION_JOINT_COMMITTEE": "delegation to a joint committee", "WORKING_GROUP": "working group",
    "GOVERNING_BODY": "governing body", "EU_INSTITUTION": "European Parliament", "NATIONAL_CHAMBER": "national chamber",
}


def _org_id(org: Optional[str]) -> Optional[str]:
    """'http://data.europarl.europa.eu/org/7150' or '7150' -> 'org/7150'."""
    if not org:
        return None
    tail = str(org).rstrip("/").rsplit("/", 1)[-1]
    return f"org/{tail}" if tail else None


def org_label(org: Optional[str]) -> Optional[str]:
    """The body's EP label ('LIBE', 'PfE', 'Fidesz-KDNP'), None when unknown."""
    global _BODIES
    if _BODIES is None:
        try:
            import json as _json
            from pathlib import Path as _Path
            _BODIES = _json.loads((_Path(__file__).resolve().parents[2] / "knowledge_base"
                                   / "ep_corporate_bodies.json").read_text())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[meps] corporate-body labels unavailable: %s", exc)
            _BODIES = {}
    row = _BODIES.get(_org_id(org) or "")
    label = (row or [None])[0]
    return None if label in (None, "", "-") else label


def group_acronym(org: Optional[str]) -> Optional[str]:
    """'org/7150' -> 'PfE'; an acronym is returned as it is; None when the id is unknown."""
    if not org:
        return None
    if not str(org).startswith(("org/", "http")) and not str(org).isdigit():
        return str(org)
    label = org_label(org)
    return _GROUP_EN.get(label, label) if label else None
CURRENT_TERM = 10
GROUP_HELP = "The political group: EPP, S&D, PfE, ECR, Renew, Greens/EFA, The Left, ESN or NI."
# The EP's filter takes its own codes for these (read at the source 4 Nov 2026: PPE and S-D answer rows; EPP and S&D an empty 204).
_EP_GROUP_CODE = {"epp": "PPE", "sd": "S-D"}
_GROUP_SPELLINGS = {"ppe": "epp", "vertsale": "greensefa", "guengl": "theleft", "theleftguengl": "theleft"}


def group_key(group: Optional[str]) -> str:
    """One spelling for a group, whichever was typed: S&D and S-D, Greens/EFA and VERTS-ALE, EPP and PPE."""
    letters = "".join(ch for ch in (group or "").casefold() if ch.isalnum())
    return _GROUP_SPELLINGS.get(letters, letters)


async def _ep_get(hc: httpx.AsyncClient, path: str, params: Dict[str, Any], patient: bool = False) -> httpx.Response:
    """GET on the EP Open Data API. The API allows a short burst, then answers 429 with
    `Retry-After: 60`. A request serving a caller never waits; a background job
    (`patient=True`) waits as told and retries, up to three times."""
    headers = {"User-Agent": "Brubru/1.0", "Accept": "application/ld+json"}
    for attempt in range(4):
        r = await hc.get(f"{EP_API_BASE}{path}", params=params, headers=headers)
        if r.status_code != 429 or not patient or attempt == 3:
            return r
        try:
            wait = min(int(r.headers.get("retry-after") or 60), 120)
        except ValueError:
            wait = 60
        logger.info("[meps] EP API rate limit, waiting %ss", wait)
        await asyncio.sleep(wait)
    return r


class EPUnavailable(RuntimeError):
    """The EP API did not answer with data. It says so with HTTP 200 (23 Sep 2026)."""


def _rows(payload: Any) -> List[Dict[str, Any]]:
    """The `data` array of an EP response, or EPUnavailable.

    When the EP API is overloaded it answers **HTTP 200** with an error body and no
    `data` key:
        {"error": "Pending acquire queue has reached its maximum size of 100 ..."}
    Read as "no MEPs", that emptied /meps for six hours on 23 Sep 2026 (the empty
    answer was cached). An answer without a `data` list is a FAILURE, never a result.
    """
    if not isinstance(payload, dict) or "data" not in payload or not isinstance(payload["data"], list):
        detail = (payload or {}).get("error") if isinstance(payload, dict) else None
        raise EPUnavailable(str(detail or "no data array in the EP response")[:200])
    return payload["data"]


def _cached(key: str):
    v = _CACHE.get(key)
    if v and time.time() - v[0] < _TTL:
        return v[1]
    return None


def _put(key: str, value):
    _CACHE[key] = (time.time(), value)


async def _fetch_list(country=None, group=None, name=None, term=10, limit=100, offset=0) -> Optional[List[Dict[str, Any]]]:
    key = f"list:{country}:{group}:{name}:{term}:{limit}:{offset}"
    cached = _cached(key)
    if cached is not None:
        return cached

    params: Dict[str, Any] = {
        "limit": min(limit, 500),
        "offset": offset,
        "format": "application/ld+json",
        # Default to the current parliamentary term. Without this filter the EP
        # Open Data API returns ALL historical MEPs ordered by ID ascending,
        # which means /meps?limit=10 starts with people elected in 1979.
        "parliamentary-term": term,
    }
    if country:
        params["country-of-representation"] = country.upper()
    if group:
        params["political-group"] = group

    headers = {"User-Agent": "Brubru/1.0", "Accept": "application/ld+json"}
    try:
        async with httpx.AsyncClient(timeout=15.0) as hc:
            r = await hc.get(f"{EP_API_BASE}/meps", params=params, headers=headers)
            r.raise_for_status()
            rows = _rows(r.json())
    except Exception as exc:  # noqa: BLE001
        logger.warning("[meps] list fetch failed: %s", exc)
        return None

    _put(key, rows)
    return rows


async def _fetch_total_count(country=None, group=None, name=None, term=10) -> int:
    """Count the MEPs matching the filters (-1 on upstream failure)."""
    rows = await _fetch_all(country=country, group=group, term=term)
    return -1 if rows is None else len(rows)


async def _fetch_all(country=None, group=None, term=10, patient: bool = False) -> Optional[List[Dict[str, Any]]]:
    """Every MEP matching the filters, cached 6h. None on upstream failure, never a
    partial list. A background job retries a bad spell; a request path does not wait."""
    key = f"all:{country}:{group}:{term}"
    cached = _cached(key)
    if cached is not None:
        return cached
    # A background job (patient) rides out a bad spell: the EP API returns error
    # bodies in bursts when its connection pool is saturated. A request path never waits.
    attempts = 4 if patient else 1
    for attempt in range(attempts):
        rows = await _fetch_all_once(country=country, group=group, term=term, patient=patient)
        if rows is not None:
            if not rows and not (country or group):
                logger.warning("[meps] the EP API returned no MEPs for term %s; not caching", term)
                return None
            _put(key, rows)
            return rows
        if attempt + 1 < attempts:
            logger.info("[meps] EP API unavailable, retrying in 60s (%d/%d)", attempt + 1, attempts - 1)
            await asyncio.sleep(60)
    return None


# 200 per page, not 500: the EP API answers a 500-row request with an error body
# (HTTP 200) whenever its connection pool is saturated. Below MIN_PAGE, give up.
PAGE = 200
MIN_PAGE = 25


async def _fetch_window(hc, base: Dict[str, Any], offset: int, size: int, patient: bool,
                        path: str = "/meps") -> List[Dict[str, Any]]:
    """One window of the MEP list, halved on failure.

    The EP API can have ONE (limit, offset) combination stuck while its neighbours
    answer: on 23 Sep 2026 `limit=200&offset=200` failed four times in a row from two
    different networks, while `limit=100` at offsets 200 and 300 returned the same
    people immediately. Retrying the same window is useless; asking for it in smaller
    pieces works, so that is what this does.

    `/meps/show-current` has the same defect (25 Sep 2026: `limit=200&offset=600`
    failed on every call from Railway and from a laptop, naming one MEP record,
    while `limit=50` at 600, 650 and 700 answered at once), so it uses this too.
    """
    try:
        r = await _ep_get(hc, path, {**base, "limit": size, "offset": offset}, patient=patient)
        r.raise_for_status()
        return _rows(r.json())
    except Exception as exc:  # noqa: BLE001
        if size <= MIN_PAGE:
            raise
        logger.info("[meps] window offset=%s size=%s failed (%s); splitting", offset, size, str(exc)[:80])
        half = size // 2
        first = await _fetch_window(hc, base, offset, half, patient, path)
        if len(first) < half:
            return first  # the list ended inside the first half
        return first + await _fetch_window(hc, base, offset + half, half, patient, path)


async def _fetch_all_once(country=None, group=None, term=10, patient: bool = False) -> Optional[List[Dict[str, Any]]]:
    """One pass over the EP /meps pages. None the moment anything fails: a partial
    list read as complete would look like MEPs leaving Parliament."""
    base: Dict[str, Any] = {"format": "application/ld+json", "parliamentary-term": term}
    if country:
        base["country-of-representation"] = country.upper()
    if group:
        base["political-group"] = group
    collected: List[Dict[str, Any]] = []
    offset = 0
    try:
        async with httpx.AsyncClient(timeout=20.0) as hc:
            for _ in range(20):  # safety cap (10,000 MEPs is more than enough)
                rows = await _fetch_window(hc, base, offset, PAGE, patient)
                collected.extend(rows)
                if len(rows) < PAGE:
                    break  # last page
                offset += PAGE
    except Exception as exc:  # noqa: BLE001
        logger.warning("[meps] full-list fetch failed: %s", exc)
        return None

    return collected


async def _fetch_current_ids(patient: bool = False) -> Optional[set]:
    """Ids of the MEPs sitting today (EP `/meps/show-current`), cached 6h. The term
    list also holds every member who has left since the election.

    A background job retries a bad spell exactly as `_fetch_all` does (25 Sep 2026).
    Without it the daily snapshot failed on Railway three days running: it calls this
    straight after the four term-list pages, EP's connection pool answers the burst
    with its HTTP 200 "Pending acquire queue" body, and one attempt gave up in 0s.
    From a laptop the same call succeeded 5 of 5 times."""
    cached = _cached("current_ids")
    if cached is not None:
        return cached
    attempts = 4 if patient else 1
    for attempt in range(attempts):
        ids = await _fetch_current_ids_once(patient=patient)
        if ids:
            _put("current_ids", ids)
            return ids
        if attempt + 1 < attempts:
            logger.info("[meps] current-MEP list unavailable, retrying in 60s (%d/%d)", attempt + 1, attempts - 1)
            await asyncio.sleep(60)
    return None


async def _fetch_current_ids_once(patient: bool = False) -> Optional[set]:
    """One pass over `/meps/show-current`. None on any failure, never a partial set."""
    ids: set = set()
    offset = 0
    try:
        async with httpx.AsyncClient(timeout=20.0) as hc:
            for _ in range(10):
                rows = await _fetch_window(hc, {"format": "application/ld+json"}, offset, PAGE,
                                           patient, path="/meps/show-current")
                ids.update(_identifier(x) for x in rows)
                if len(rows) < PAGE:
                    break
                offset += PAGE
    except Exception as exc:  # noqa: BLE001
        logger.warning("[meps] current-MEP list unavailable: %s", exc)
        return None
    return ids or None


def _upstream_down(message: Optional[str] = None) -> HTTPException:
    return HTTPException(status_code=502, detail={
        "error": message or "Upstream EP Open Data temporarily unavailable",
        "reason_code": "upstream_error", "source": "europarl.europa.eu"})


# The EP gives citizenship as ISO-3; the `country` filter takes ISO-2, which only the
# EP API can translate. Needed when we answer from the snapshot instead.
_ISO2_TO_ISO3 = {
    "AT": "AUT", "BE": "BEL", "BG": "BGR", "HR": "HRV", "CY": "CYP", "CZ": "CZE", "DK": "DNK",
    "EE": "EST", "FI": "FIN", "FR": "FRA", "DE": "DEU", "GR": "GRC", "EL": "GRC", "HU": "HUN",
    "IE": "IRL", "IT": "ITA", "LV": "LVA", "LT": "LTU", "LU": "LUX", "MT": "MLT", "NL": "NLD",
    "PL": "POL", "PT": "PRT", "RO": "ROU", "SK": "SVK", "SI": "SVN", "ES": "ESP", "SE": "SWE",
    "GB": "GBR", "UK": "GBR",
}


def _iso3(country: str) -> str:
    return _ISO2_TO_ISO3.get((country or "").upper(), (country or "").upper())


def _fold(value: Optional[str]) -> str:
    """Accent- and case-insensitive form, so `name=sole` finds `Solé`."""
    return "".join(c for c in unicodedata.normalize("NFKD", value or "") if not unicodedata.combining(c)).casefold()


def _attach_dates(db: Session, items: List["MEPItem"], term: int, with_office: bool = False) -> None:
    """creation_date / updated_date from the daily snapshot (current term only), and
    on the detail route `in_office` too, which only the snapshot knows."""
    if term != CURRENT_TERM or not items:
        return
    keys = [i.id for i in items if i.id]
    try:
        dates = api_snapshots.dates_for(db, SNAPSHOT_DATASET, keys)
        stored = api_snapshots.payloads_for(db, SNAPSHOT_DATASET) if with_office else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[meps] snapshot dates unavailable: %s", exc)
        return
    for item in items:
        d = dates.get(item.id or "")
        if d:
            item.creation_date, item.updated_date = d[0], d[1]
        if with_office and item.in_office is None:
            snap = stored.get(item.id or "")
            if snap is not None:
                item.in_office = snap.get("in_office")


async def _read_profile(mep_id: str, patient: bool = False) -> Optional[Dict[str, Any]]:
    """One MEP's profile. None means the EP says there is no such person; EPUnavailable means the EP did not say.
    Read as "not found", its rate limit told a person that an MEP the list had just shown does not exist (4 Nov 2026)."""
    key = f"profile:{mep_id}"
    cached = _cached(key)
    if cached is not None:
        return cached
    try:
        async with httpx.AsyncClient(timeout=15.0) as hc:
            r = await _ep_get(hc, f"/meps/{mep_id}", {"format": "application/ld+json"}, patient=patient)
            if r.status_code in (204, 404):
                return None
            r.raise_for_status()
            data = r.json()
    except Exception as exc:  # noqa: BLE001
        raise EPUnavailable(f"{type(exc).__name__}: {exc}"[:200]) from exc
    rows = _rows(data)
    if not rows:
        return None
    _put(key, rows[0])
    return rows[0]


async def _fetch_profile(mep_id: str, patient: bool = False) -> Optional[Dict[str, Any]]:
    """The same for filling in a list: a profile the EP did not give leaves the row as it is."""
    try:
        return await _read_profile(mep_id, patient=patient)
    except EPUnavailable as exc:
        logger.warning("[meps] profile %s unavailable: %s", mep_id, exc)
        return None


def _extract_country(profile: Dict[str, Any]) -> Optional[str]:
    """Pull ISO-3 country code from the citizenship URI on an EP profile."""
    val = profile.get("citizenship") or profile.get("country_of_representation")
    if not val:
        return None
    s = str(val)
    # citizenship is "http://publications.europa.eu/resource/authority/country/POL"
    if "/country/" in s:
        return s.rsplit("/country/", 1)[-1].strip("/").upper()
    return s.upper() if len(s) <= 3 else s


def _extract_active_political_group(profile: Dict[str, Any]) -> Optional[str]:
    """Find the active EU_POLITICAL_GROUP membership and return its org URI."""
    import datetime as _dt
    today = _dt.date.today().isoformat()
    best = None
    best_end = ""
    for m in profile.get("hasMembership") or []:
        cls = m.get("membershipClassification") or ""
        if "EU_POLITICAL_GROUP" not in cls:
            continue
        end = (m.get("memberDuring") or {}).get("endDate") or "9999-12-31"
        if end < today:
            continue
        org = m.get("organization")
        if not org:
            continue
        if end > best_end:
            best_end = end
            best = str(org)
    return best


def _extract_role(profile: Dict[str, Any]) -> Optional[str]:
    """The MEP's role in the CURRENT parliamentary term.

    GovClipping asked on 1 October 2026 why some MEPs come back as MEMBER and others
    as MEMBER_PARLIAMENT. There is no difference between those people: the EP publishes
    BOTH roles for the same MEP in the same term, as two membership records --

      mandate  : identifier 38542-m-..., role MEMBER_PARLIAMENT, no classification
      function : identifier 38542-f-..., role MEMBER, classification EU_INSTITUTION

    -- and this returned whichever the API happened to list first. Kristian VIGENIN
    came back MEMBER and Johan DANIELSSON MEMBER_PARLIAMENT purely because of array
    order. Both hold both.

    Worse, it ignored WHEN. Vigenin's first match was org/ep-6, the 2007 Parliament,
    so the role served was read from a mandate that ended seventeen years ago.

    So: only memberships that have not ended, only the latest term, and the
    EU_INSTITUTION-classified function preferred over the mandate so that every MEP
    reports the same value for the same situation. A former MEP, whose memberships have
    all ended, returns None rather than a role they no longer hold.
    """
    # An office outranks the generic membership. Without this, an MEP holding two
    # EU_INSTITUTION roles at once (a Vice-President is also a Member) would be decided
    # by array order again -- the very bug being fixed, one level down.
    def rank(role: str, classified: bool) -> int:
        if role not in ("MEMBER", "MEMBER_PARLIAMENT"):
            return 3            # PRESIDENT_VICE, QUAESTOR, OBSERVER, ...
        return 2 if classified else 1

    best_term = -1
    best_role = None
    best_rank = -1

    for m in profile.get("hasMembership") or []:
        org = str(m.get("organization") or "")
        if not org.startswith("org/ep-") or not m.get("role"):
            continue
        during = m.get("memberDuring") or {}
        if during.get("endDate"):
            continue                      # an ended mandate is not the current role
        try:
            term = int(org.rsplit("-", 1)[-1])
        except ValueError:
            continue
        role = str(m["role"]).rsplit("/", 1)[-1]
        classified = "EU_INSTITUTION" in str(m.get("membershipClassification") or "")
        r = rank(role, classified)
        # Later term wins; within a term, the higher-ranked role wins. The choice never
        # depends on the order the API happened to return.
        if term > best_term or (term == best_term and r > best_rank):
            best_term, best_role, best_rank = term, role, r

    return best_role


async def _enrich_country_group(items: List["MEPItem"], patient: bool = False, concurrency: int = 8) -> List["MEPItem"]:
    """Hydrate `country`, `group`, `role` on a LIST of MEPItems.

    The EP Open Data /meps LIST endpoint returns identifier + name only. To
    populate the affiliation fields Jordi flagged as empty, we resolve each
    item's full profile in parallel (bounded concurrency) and parse:
      - country: ISO-3 code from the `citizenship` URI
      - group: org URI of the active EU_POLITICAL_GROUP membership
      - role: trailing component of the MEMBER_PARLIAMENT role URI

    6h cache means most calls become free after the first warmup.
    """
    if not items:
        return items

    sem = asyncio.Semaphore(concurrency)

    async def _hydrate(item: "MEPItem") -> "MEPItem":
        if not item.id:
            return item
        async with sem:
            profile = await _fetch_profile(item.id, patient=patient)
        if not profile:
            return item
        if not item.country:
            country = _extract_country(profile)
            if country:
                item.country = country
        if not item.group:
            group = _extract_active_political_group(profile)
            if group:
                item.group, item.group_id = group_acronym(group), _org_id(group)
        if not item.role:
            role = _extract_role(profile)
            if role:
                item.role = role
        # Re-compose body + document_date from the FULL profile (the list
        # endpoint only carried label + id, so the initial composition was
        # one-line). Hydration is cached 6h so this stays free after warmup.
        body_txt, body_html, doc_date = _compose_mep_body(
            profile, item.full_name, item.country, item.group, item.role,
        )
        if body_txt:
            item.body_txt = body_txt
        if body_html:
            item.body_html = body_html
        if doc_date and not item.document_date:
            item.document_date = doc_date
        return item

    return await asyncio.gather(*[_hydrate(it) for it in items])


def _identifier(raw: Dict[str, Any]) -> str:
    return str(raw.get("identifier") or raw.get("id", "").split("/")[-1] or "")


def _compose_mep_body(raw: Dict[str, Any], full_name: Optional[str],
                      country: Optional[str], group: Optional[str],
                      role: Optional[str]) -> tuple:
    """Compose body_txt + body_html + document_date from an EP profile blob.

    Reads hasMembership (list of role/org/date entries) so the body carries
    the MEP's affiliation history, not just the active group. document_date
    is the start of the most recent MEMBER_PARLIAMENT membership.
    """
    import html as _html
    parts_txt: list = []
    parts_html: list = []
    parts_html.append(f"<h2>{_html.escape(full_name or '?')}</h2>")
    if full_name:
        parts_txt.append(full_name)
    kv = []
    if raw.get("hasHonorificPrefix"):
        prefix = str(raw["hasHonorificPrefix"]).rsplit("/", 1)[-1].replace("_", " ").title()
        kv.append(("Title", prefix))
    if country:
        kv.append(("Country", country))
    if role:
        kv.append(("Role", role))
    if group:
        acr = group_acronym(group)
        name = _GROUP_NAMES.get(acr or "")
        kv.append(("Active political group", f"{acr} ({name})" if acr and name else (acr or str(group))))
    if raw.get("placeOfBirth"):
        kv.append(("Place of birth", str(raw["placeOfBirth"])))
    if raw.get("hasEmail"):
        emails = raw["hasEmail"] if isinstance(raw["hasEmail"], list) else [raw["hasEmail"]]
        kv.append(("Email", ", ".join(str(e).replace("mailto:", "") for e in emails)))
    for k, v in kv:
        parts_txt.append(f"{k}: {v}")
        parts_html.append(f"<p><strong>{_html.escape(k)}:</strong> {_html.escape(str(v))}</p>")

    img = raw.get("img")
    if img:
        parts_html.insert(1, f'<img src="{_html.escape(str(img))}" alt="MEP portrait" />')

    # Membership history → list
    memberships = raw.get("hasMembership") or []
    if isinstance(memberships, list) and memberships:
        parts_txt.append("Membership history:")
        parts_html.append("<h3>Membership history</h3><ul>")
        # Sort by end date descending so most recent is first
        def _key(m):
            return ((m.get("memberDuring") or {}).get("endDate") or "9999-12-31")
        for m in sorted(memberships, key=_key, reverse=True):
            during = m.get("memberDuring") or {}
            start = during.get("startDate") or ""
            end = during.get("endDate") or "current"
            raw_org = m.get("organization")
            cls_code = str(m.get("membershipClassification") or "").rsplit("/", 1)[-1] or ""
            label = org_label(raw_org)
            if cls_code == "EU_POLITICAL_GROUP" and label:
                label = _GROUP_EN.get(label, label)
            tail = str(raw_org or "").rsplit("/", 1)[-1]
            if tail.startswith("ep-"):
                label = f"European Parliament, term {tail[3:]}"
            org = label or tail or "?"
            # A group membership carries no role: the member belongs to it.
            role_uri = str(m.get("role") or "").rsplit("/", 1)[-1] or ("MEMBER" if cls_code else "?")
            cls = _KIND.get(cls_code, cls_code.replace("_", " ").lower())
            line = f"- {start} → {end} | {role_uri} @ {org}"
            if cls:
                line += f" ({cls})"
            parts_txt.append(line)
            parts_html.append(
                f"<li><strong>{_html.escape(start)} → {_html.escape(end)}</strong> "
                f"| {_html.escape(role_uri)} @ {_html.escape(org)}"
                + (f" <em>({_html.escape(cls)})</em>" if cls else "")
                + "</li>"
            )
        parts_html.append("</ul>")

    # document_date = start of the most recent MEMBER_PARLIAMENT membership.
    # MEMBER_PARLIAMENT is the role-URI tail (e.g. .../role/MEMBER_PARLIAMENT),
    # NOT the membershipClassification (which is "EU_INSTITUTION" for the
    # parliament-level entry). Filter on the role URI.
    doc_date: Optional[date] = None
    if isinstance(memberships, list):
        latest_start = ""
        for m in memberships:
            role_uri = str(m.get("role") or "")
            if "MEMBER_PARLIAMENT" not in role_uri:
                continue
            during = m.get("memberDuring") or {}
            start = during.get("startDate") or ""
            if start and start > latest_start:
                latest_start = start
        if latest_start:
            try:
                doc_date = date.fromisoformat(latest_start[:10])
            except ValueError:
                pass

    body_txt = "\n".join(parts_txt) if parts_txt else None
    body_html = "<article>" + "".join(parts_html) + "</article>" if parts_html else None
    return body_txt, body_html, doc_date


def _normalise(raw: Dict[str, Any]) -> MEPItem:
    ident = _identifier(raw)
    profile_url = EP_PROFILE_URL.format(id=ident) if ident else None
    # The /meps list endpoint returns identifier + label + givenName + familyName (no country/group).
    # /meps/{id} returns the full profile including hasMembership array — we surface membership count but not resolve orgs here (too slow for list view).
    full_name = raw.get("label") or f"{raw.get('givenName', '')} {raw.get('familyName', '')}".strip() or raw.get("fullName")
    country = raw.get("country_of_representation") or raw.get("countryOfRepresentation") or None
    group = raw.get("political_group") or raw.get("politicalGroup") or None
    role = raw.get("role") or None
    body_txt, body_html, doc_date = _compose_mep_body(raw, full_name, country, group, role)
    return MEPItem(
        id=ident or None,
        full_name=full_name or None,
        country=country,
        group=group,
        role=role,
        profile_url=profile_url,
        public_url=profile_url,
        body_txt=body_txt,
        body_html=body_html,
        document_date=doc_date,
    )


@router.get(
    "",
    response_model=PaginatedResponse[MEPItem],
    summary="Members of the European Parliament — list / search by country, group, name, term",
    description="""**What it does**
Live list of MEPs from the European Parliament's Open Data REST API v2. Each MEP carries the EP-internal id, full name, party of origin + EU political group, country, parliamentary term, photo, bio URL, committee assignments, and (when hydrated) email + social media handles. Both current and historical MEPs are searchable via `term`.

**When to use it**
Drive an MEP picker UI, find all MEPs from a country (`country=ES`), filter to one political group (`group=EPP`), or look up an MEP by name (`name=Sarri`). For historical research, set `term=9` for the 2019-2024 parliament. Per-MEP profile hydration (country / group / role) runs concurrently when the cache is warm — first cold call may take ~3-5s.

**Input**
- `country` — ISO-3166-1 alpha-2 (exact 2 chars).
- `group` — political group code (`EPP`, `S-D`, `RENEW`, `VERTS-ALE`, `ECR`, `PFE`, `ESN`, `GUE-NGL`, `NI`). Note: the EP API uses hyphens (S-D) but our `/political-groups` returns slugs (sd) — both are accepted.
- `name` (or `q`, its alias) — part of the full name, accent- and case-insensitive (`sole` finds `Solé`).
- `term` — parliamentary term (default 10 = current, valid range 1-10).
- `include_former` — current term only. By default the list holds the MEPs sitting today; `true` adds the members elected or seated this term who have since left (`in_office: false`). Any `updated_` window includes them too, so a sync sees a departure as a change.
""" + SYNC_PARAMS_DOC + """ Change dates are kept for the current term (10) only; a date window on an older term is a 422.
- `limit` (default 100, max 500), `page` (1-indexed).

**Try it**
```
GET /api/v1/meps?country=ES&group=RENEW
GET /api/v1/meps?name=Sarri
GET /api/v1/meps?updated_from=2026-09-21&order=updated_asc&limit=500
```

**You get back**
A `PaginatedResponse[MEPItem]` envelope. Each item carries `id` (the EP's MEP id), `full_name`, `country` (ISO-3 code of citizenship, e.g. `ESP`), `group` (the EP's URI for the political group, e.g. `org/7018`), `role`, `profile_url`, `in_office`, plus the 5 datapoints (`public_url` = the EP profile page; `body_txt`/`body_html` = the MEP's card with membership history; `document_date` = start of the current mandate). """ + SYNC_FIELDS_DOC + """ `in_office` says whether the MEP sits today.

**Data freshness**
Read from data.europarl.europa.eu (the EP's Open Data REST API v2). For the current term the list, the sitting-MEP set and each MEP's record come from Brubru's daily snapshot plus a 6-hour cache, because the EP API rate-limits per-MEP profile calls. The change dates come from that daily snapshot of every current-term MEP (group, role, country, membership history), so `updated_date` moves the day after a change reaches the EP's data.""",
)
async def list_meps(
    request: Request,
    country: Optional[str] = Query(None, min_length=2, max_length=2),
    group: Optional[str] = Query(None, description=GROUP_HELP),
    name: Optional[str] = Query(None, description="Part of the member's name, accent- and case-insensitive. `q` is an accepted alias."),
    q: Optional[str] = Query(None, description="Alias for `name`, the free-text parameter every other v2 list endpoint uses. An undeclared parameter is silently ignored, so a caller following that convention got the unfiltered first page and no error."),
    term: int = Query(10, ge=1, le=10, description="Parliamentary term (default 10 — current). Pass term=9 for previous, etc."),
    created_from: Optional[datetime] = Query(None, description="First recorded by Brubru on or after (current term only)."),
    created_to: Optional[UpperBoundDatetime] = Query(None, description="First recorded on or before; a bare date covers the whole day."),
    updated_from: Optional[datetime] = Query(None, description="Record last changed on or after. The incremental-sync filter (current term only)."),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Record last changed on or before; a bare date covers the whole day."),
    include_former: bool = Query(False, description="Current term only: also list members who have left Parliament since the election (in_office=false). Always on with an updated_ window, so a sync learns about departures."),
    order: str = Query("ep", pattern="^(ep|updated_asc|updated_desc|created_asc|created_desc)$",
                       description="ep (default, the EP's own order) | updated_asc (use for incremental sync) | updated_desc | created_asc | created_desc."),
    limit: int = Query(100, ge=1, le=500, description="Items per page (default 100, max 500)"),
    page: int = Query(1, ge=1),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> PaginatedResponse[MEPItem]:
    # 54 of the 55 v2 list endpoints call their free-text parameter `q`; this one called it
    # `name`. FastAPI ignores a parameter it does not declare, so `?q=weber` was answered
    # with the unfiltered first page -- every name searched returned the same members, with
    # a 200 and no hint that the filter had not been applied (24 September 2026).
    name = name or q
    window = validate_window(created_from, created_to, updated_from, updated_to)
    if term == CURRENT_TERM or name or any_window(window) or order in SYNC_ORDERS:
        return await _list_from_full(db, country=country, group=group, name=name, term=term, window=window,
                                     order=order, include_former=include_former, limit=limit, page=page)
    # EP API uses offset-based pagination
    offset = (page - 1) * limit
    raw = await _fetch_list(country=country, group=group, name=name, term=term, limit=limit, offset=offset)
    if raw is None:
        raise _upstream_down()

    data = [_normalise(r) for r in raw]
    # Per-MEP profile hydration so country/group/role surface on LIST too.
    # Bounded concurrency (8) + 6h cache means a warmed cache makes this free.
    try:
        data = await _enrich_country_group(data)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[meps] hydration skipped: %s", exc)

    # Real total count from upstream — paginate exhaustively (cached 6h).
    # Falls back to the offset+len heuristic if upstream is unavailable, so
    # the endpoint never blocks on the count call.
    total = await _fetch_total_count(country=country, group=group, name=name, term=term)
    coverage_complete = True
    if total < 0:
        total = offset + len(data)
        if len(data) == limit:
            total += 1  # hint there might be more
        coverage_complete = False
    _attach_dates(db, data, term)
    return build_envelope(data, total=total, page=page, limit=limit, coverage_complete=coverage_complete)


async def _list_from_full(db: Session, *, country, group, name, term, window, order, include_former, limit, page):
    """The list path that needs every matching MEP before it can page.

    The current term always takes it: sitting MEPs are the default (the term list also
    holds everyone who has left since the election), and each MEP's hydrated record
    comes from the daily snapshot rather than one profile call per MEP per request,
    which the EP API rate-limits (429, Retry-After 60) well before a partner has paged
    through 719 MEPs. Older terms take it for a name search (the EP API has no name
    filter). Country and group still filter upstream, as on the plain path."""
    dated = any_window(window) or order in SYNC_ORDERS
    if dated and term != CURRENT_TERM:
        raise HTTPException(status_code=422, detail={
            "reason_code": "dates_current_term_only",
            "message": f"Change dates are kept for the current term ({CURRENT_TERM}) only; drop the date window or the sync order for term={term}.",
        })
    stored: Dict[str, Dict[str, Any]] = {}
    if term == CURRENT_TERM:
        try:
            stored = api_snapshots.payloads_for(db, SNAPSHOT_DATASET)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[meps] snapshot unavailable: %s", exc)
    # The current term's group is read from the snapshot, by name. Sent upstream, most names came back as an empty 204,
    # which read as "the EP API is not answering" (EPP, S&D, Renew, PfE, 4 Nov 2026).
    group_here = bool(group and term == CURRENT_TERM and stored)
    upstream_group = None if group_here else _EP_GROUP_CODE.get(group_key(group), group)
    raw = await _fetch_all(country=country, group=upstream_group, term=term)
    if raw is None:
        # The EP API is down or throttled. We hold every current-term MEP from the
        # daily snapshot, so serve that rather than an empty Parliament (23 Sep 2026:
        # an overloaded EP API answered HTTP 200 with an error body and /meps served 0).
        if term != CURRENT_TERM or not stored:
            raise _upstream_down()
        items = [MEPItem(**p) for p in stored.values()]
        if country:
            want = _iso3(country)
            items = [i for i in items if (i.country or "").upper() == want]
        source_is_snapshot = True
    else:
        items = [_normalise(r) for r in raw]
        source_is_snapshot = False
    if group_here:
        wanted = group_key(group)
        items = [i for i in items if group_key(group_acronym((stored.get(i.id or "") or {}).get("group"))) == wanted]
    if term == CURRENT_TERM:
        current = await _fetch_current_ids()
        for i in items:
            snap = stored.get(i.id or "")
            if current is not None:
                i.in_office = i.id in current
            elif snap is not None:
                i.in_office = snap.get("in_office")
        if not (include_former or window["updated_from"] or window["updated_to"]):
            items = [i for i in items if i.in_office is not False]
    if name:
        needle = _fold(name)
        items = [i for i in items if needle in _fold(i.full_name)]
    if dated:
        dates = api_snapshots.dates_for(db, SNAPSHOT_DATASET)
        items = [i for i in items if api_snapshots.in_window(dates.get(i.id or ""), window)]
        if order in SYNC_ORDERS:
            known = [i for i in items if (i.id or "") in dates]
            unknown = [i for i in items if (i.id or "") not in dates]
            known.sort(key=lambda i: api_snapshots.sort_key(order, dates[i.id], i.id), reverse=order.endswith("_desc"))
            items = known + unknown
    total = len(items)
    page_items = items[(page - 1) * limit: page * limit]
    # The snapshot's hydrated record where there is one; a live profile call only for the rest.
    out, missing = [], []
    for i in page_items:
        snap = stored.get(i.id or "")
        if snap:
            out.append(MEPItem(**{**snap, "in_office": i.in_office}))
        else:
            out.append(i)
            missing.append(i)
    if missing:
        try:
            await _enrich_country_group(missing)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[meps] hydration skipped: %s", exc)
    _attach_dates(db, out, term)
    # coverage_complete=False says the answer came from Brubru's snapshot of the EP
    # register, not from the EP API itself, so a caller can tell a stale answer from a live one.
    return build_envelope(out, total=total, page=page, limit=limit,
                          coverage_complete=not source_is_snapshot)

@router.get(
    "/{mep_id}",
    response_model=MEPItem,
    summary="Look up one MEP by their EP-internal id — full profile + body composition",
    description="""**What it does**
Fetches a single MEP by their EP-internal id (a 5-7 digit numeric identifier visible on europarl.europa.eu URLs like `/meps/en/197488/...`). Returns the full profile including biographical info, committee assignments, declared meetings (when available), and the composed body (name + group + country + roles + contact details as a readable contact card).

**When to use it**
After locating an MEP via the list endpoint, use this for the full record — particularly when embedding an MEP card in a chat answer or building an MEP profile page. The body composition gives you a ready-to-render HTML/text card.

**Input**
- `mep_id` (path) — EP-internal MEP id (e.g. `197488`).

**Try it**
```
GET /api/v1/meps/197488
```

**You get back**
A single `MEPItem` (same shape as the list endpoint's `data[i]`), or HTTP 404 with `reason_code: not_found`.

**Data freshness**
Live pass-through to data.europarl.europa.eu with a 6-hour in-process cache.""",
)
async def get_mep(
    mep_id: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> MEPItem:
    if not re.fullmatch(r"[0-9]{1,9}", mep_id):  # MEP ids are numbers: ask the EP nothing else
        raise HTTPException(
            status_code=404,
            detail={"error": f"MEP {mep_id[:80]} not found", "reason_code": "not_found",
                    "resource": "mep", "id": mep_id[:80]},
        )
    try:
        profile = await _read_profile(mep_id)
    except EPUnavailable as exc:
        # The list answers from the daily snapshot when the EP is busy, and offered this row: the same copy answers here.
        logger.warning("[meps] profile %s unavailable, trying the snapshot: %s", mep_id, exc)
        try:
            payload = api_snapshots.payloads_for(db, SNAPSHOT_DATASET).get(mep_id)
        except Exception as snapshot_exc:  # noqa: BLE001
            logger.warning("[meps] snapshot unavailable: %s", snapshot_exc)
            payload = None
        if not payload:
            raise _upstream_down() from exc
        item = MEPItem(**payload)
        _attach_dates(db, [item], CURRENT_TERM, with_office=True)
        return item
    if not profile:
        raise HTTPException(
            status_code=404,
            detail={"error": f"MEP {mep_id} not found on EP Open Data", "reason_code": "not_found", "resource": "mep", "id": mep_id},
        )
    item = _normalise(profile)
    # The list hydrates country / group / role from the profile; the detail used to
    # return them null although it HAD the profile in hand. The call is cached.
    try:
        await _enrich_country_group([item])
    except Exception as exc:  # noqa: BLE001
        logger.warning("[meps] detail hydration skipped: %s", exc)
    _attach_dates(db, [item], CURRENT_TERM, with_office=True)
    return item
