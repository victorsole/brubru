"""
EIB — European Investment Bank, with EIF embedded (api_econ.md L567-650).
/api/v2/eu-financial-institutions/eib.

The EIB site (eib.org) renders its press, publications and events listings from
a single JSON search backend that ALSO covers the European Investment Fund
(eif.org) — so EIF content is folded in here per the agreed scope (no separate
EIF folder). Source map (verified):

  POST https://www.eib.org/provider-search/search/v2
    body: websites=["EIF","EIB"], searchRequestParam.websiteFullTypes=[...],
          languageRequestParam.language="EN",
          pageableRequestParam.{pageNumber, itemPerPage}
    -> items[] with url (relative) + websiteUrl (eib.org or eif.org), title,
       description, type/subType, startDate (epoch ms).

  news         : websiteFullTypes = eib-press-new, eib-press-release, eif-press-release
  publications : websiteFullTypes = eib-publication, eif-publication
  events       : websiteFullTypes = eib-event

Each item's detail page (websiteUrl + url) is fetched for the body. No LLM.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import requests

from services.scrapers.economy_common import (
    Item, SourceBlocked, clean, norm_url, _BODY_CAP, fetch_detail_dated, note_partial_read,
    raise_if_blocked,
)

_API = "https://www.eib.org/provider-search/search/v2"
_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 BrubruBot/1.0"
_TIMEOUT = 45

NEWS_TYPES = ["eib-press-new", "eib-press-release", "eif-press-release"]
PUB_TYPES = ["eib-publication", "eif-publication"]
EVENT_TYPES = ["eib-event"]


def _epoch_dt(ms) -> datetime | None:
    if not ms:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None


def _search(types, page: int, *, item_per_page: int = 20, tries: int = 3) -> list[dict]:
    payload = {
        "websites": ["EIF", "EIB"],
        "searchRequestParam": {
            "search": "", "websiteFullTypes": types,
            "orTags": True, "orCountries": True, "orRegions": True, "orSubjects": True,
        },
        "languageRequestParam": {"language": "EN"},
        "pageableRequestParam": {"pageable": True, "pageNumber": page, "itemPerPage": item_per_page},
    }
    return _ask(lambda: requests.post(_API, headers={"User-Agent": _UA, "Content-Type": "application/json"},
                                      data=json.dumps(payload), timeout=_TIMEOUT),
                "items", f"eib/{types[0]}", tries)


def _ask(send, key: str, scope: str, tries: int = 3) -> list[dict]:
    """The rows of one listing page. A refusal is a wall and is asked once; a page that cannot be
    read raises. Until 28 Dec 2026 both came back as an empty page, and a run that read nothing
    was recorded as a success (the search answered 403 to this address that day)."""
    last = None
    for attempt in range(tries):
        try:
            r = send()
            raise_if_blocked(scope, r.status_code, "" if r.status_code == 200 else r.text)
            r.raise_for_status()
            return r.json().get(key, []) or []
        except (requests.RequestException, ValueError) as exc:
            last = exc
        if attempt + 1 < tries:
            time.sleep(3.0 * (attempt + 1))
    raise RuntimeError(f"{scope}: listing page unreadable after {tries} tries ({type(last).__name__})")


def _page_or_stop(read, have: list, scope: str):
    """read(), or None when a later page fails: what was read is kept and the run says so."""
    try:
        return read()
    except (SourceBlocked, RuntimeError) as exc:
        if not have:
            raise
        note_partial_read(f"{scope} stopped part-way: {exc}"[:200])
        return None


def _collect(item_type: str, types, *, fetch_bodies: bool, max_pages: int) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for page in range(max_pages):
        rows = _page_or_stop(lambda: _search(types, page), items, f"eib/{item_type}")
        if rows is None:
            fetch_bodies = False        # refused or failing: ask nothing more of the site
            break
        if not rows:
            break
        new = 0
        for it in rows:
            rel = it.get("url") or ""
            base = it.get("websiteUrl") or "https://www.eib.org"
            url = norm_url(base + rel) if rel.startswith("/") else norm_url(rel or base)
            if not url or url in seen:
                continue
            seen.add(url)
            new += 1
            items.append(Item(
                body_code="eib", item_type=item_type,
                title=clean(it.get("title")) or url,
                public_url=url, summary=clean(it.get("description")),
                document_date=_epoch_dt(it.get("startDate")),
                creation_date=now, source_kind="html", guid=url,
            ))
        if new == 0:
            break
        time.sleep(1.5)
    if not items:
        raise RuntimeError(f"eib/{item_type}: the search listed nothing")
    if fetch_bodies:
        for it in items:
            # fetch_detail_dated, not fetch_detail: the SAME fetch also yields the
            # publication date. The search API's `startDate` (above) is only
            # populated for EVENTS, so every news and publication row came back
            # undated -- 247 EIB news rows with document_date NULL, measured
            # 8 Sep 2026, while the item pages carry a JSON-LD "datePublished"
            # all along. Only filled when the API gave us nothing, so an existing
            # startDate always wins.
            body_txt, body_html, kind, doc_dt, _carrier = fetch_detail_dated(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind == "pdf":
                it.source_kind = "pdf"
            if it.document_date is None and doc_dt is not None:
                it.document_date = doc_dt
    return items


def ingest_eib_news(*, fetch_bodies: bool = True, max_pages: int = 10) -> list[Item]:
    return _collect("news", NEWS_TYPES, fetch_bodies=fetch_bodies, max_pages=max_pages)


def ingest_eib_publications(*, fetch_bodies: bool = True, max_pages: int = 10) -> list[Item]:
    return _collect("publication", PUB_TYPES, fetch_bodies=fetch_bodies, max_pages=max_pages)


def ingest_eib_events(*, fetch_bodies: bool = True, max_pages: int = 8) -> list[Item]:
    return _collect("event", EVENT_TYPES, fetch_bodies=fetch_bodies, max_pages=max_pages)


# --- EIB financed-project pipeline (open project data) -----------------------
# Reverse-engineering note: the EIB projects pages load from a GET JSON API,
#   https://www.eib.org/provider-eib-plr/app/pipelines/list?search=&sortColumn=releaseDate
#   &sortDir=desc&pageNumber=N&itemPerPage=100&pageable=true&la=EN
# returning {data:[{id,title,description,country,city,startDate,...}], totalItems}.
# ~4,600 projects — small enough to ingest fully.
_EIB_PIPELINE = "https://www.eib.org/provider-eib-plr/app/pipelines/list"


def ingest_eib_projects(*, fetch_bodies: bool = True, max_pages: int = 60,
                        page_size: int = 100) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for page in range(max_pages):
        url = (f"{_EIB_PIPELINE}?search=&sortColumn=releaseDate&sortDir=desc"
               f"&pageNumber={page}&itemPerPage={page_size}&pageable=true&la=EN&deLa=EN")
        rows = _page_or_stop(
            lambda: _ask(lambda: requests.get(url, headers={"User-Agent": _UA}, timeout=_TIMEOUT),
                         "data", "eib/project"), items, "eib/project")
        if not rows:
            break
        new = 0
        for p in rows:
            pid = p.get("id") or p.get("url")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            new += 1
            link = norm_url(f"https://www.eib.org/en/projects/pipelines/all/{pid}")
            title = clean(p.get("title")) or str(pid)
            country = p.get("country")
            if isinstance(country, list):
                country = ", ".join(str(x) for x in country)
            doc_dt = _epoch_dt(p.get("startDate")) if isinstance(p.get("startDate"), (int, float)) else None
            if doc_dt is None and p.get("startDate"):
                from services.scrapers.economy_common import _iso_dt as _idt
                doc_dt = _idt(str(p.get("startDate")))
            desc = clean((p.get("description") or "")[:_BODY_CAP]) or None
            lines = [
                f"Project: {title}",
                f"Country: {country}" if country else "",
                f"City: {p.get('city')}" if p.get("city") else "",
                f"EIB project id: {pid}",
                f"Description: {desc}" if desc else "",
            ]
            lines = [l for l in lines if l]
            items.append(Item(
                body_code="eib", item_type="project", title=title, public_url=link,
                summary=clean(f"{title}" + (f" — {country}" if country else "")),
                body_txt=clean("\n".join(lines)),
                body_html=clean("<ul>" + "".join(f"<li>{l}</li>" for l in lines) + "</ul>"),
                document_date=doc_dt, creation_date=now, source_kind="eib-plr", guid=str(pid)))
        if new == 0:
            break
    if not items:
        raise RuntimeError("eib/project: the pipeline listed nothing")
    return items
