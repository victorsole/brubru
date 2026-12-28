"""Decentralised EU agency procurement / grants / calls.

Each EU body publishes its own tenders, grants and calls for expression of
interest on its own site, in its own markup, so this module collects per-agency
parsers feeding a shared schema (economy_items, item_type tender|grant|eoi_call).
Common helpers live here; agency-specific extraction lives in small functions.

Schema packed into the 5 datapoints:
  title           = tender/call title
  summary         = "reference · status · deadline"
  body_txt        = title + reference + status + deadline (+ procedure type)
  document_date   = deadline (closing date) where present, else publication
  public_url      = the tender/call page;  guid = reference (fallback URL)
  body_code       = the agency;  item_type = tender | grant | eoi_call

Cedefop (30 Sep 2026) is the first body on the corrected shape: document_date =
publication date, and tender_reference / status / deadline as their own columns
(migration 256), carried in Item.extras. Since 26 Oct 2026 `_build` fills the three
columns too (status by services/funding/agency_status.py), so the packed agencies
no longer hold them only in the text.
"""
from __future__ import annotations

import html as _html
import json
import re
from datetime import date, datetime, timezone
from urllib.parse import quote, unquote

import requests

from services.funding.agency_status import from_source
from services.scrapers.user_agent import BOT_UA
from services.scrapers.economy_common import Item, SourceBlocked, clean, note_partial_read, raise_if_blocked

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")
_HEADERS = {"User-Agent": _UA}
_DATE = re.compile(r'(\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2}\s+[A-Z][a-z]{2,8}\s+\d{4})')


def _txt(x: str) -> str:
    return _html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", x or ""))).strip()


def _row_url(base: str, href: str, reference: str, title: str) -> str:
    """A per-row URL. Use the row's own link if present; otherwise make the listing
    URL unique with a #fragment so rows don't collide on the UNIQUE(public_url)."""
    if href:
        return href if href.startswith("http") else base + href
    frag = reference or title[:60]
    return f"{base}#{quote(frag, safe='')}"


def _parse_date(s: str) -> datetime | None:
    s = (s or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y", "%d %B %Y", "%d %b %Y",
                "%d/%m/%y"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _build(*, body_code: str, item_type: str, title: str, url: str, reference: str = "",
           status: str = "", deadline: datetime | None, now: datetime,
           source_kind: str, published: datetime | None = None,
           published_reference: bool = True) -> Item:
    # The listing's word (often a label we gave the whole listing, "Open") is read against the
    # deadline; until 26 Oct 2026 it reached only the text, and an "Open" past its deadline
    # stayed open there.
    derived = from_source(status, deadline, now.date())
    shown = status if derived is None or derived == (status or "").strip().lower() else derived
    bits = [b for b in [reference, shown, deadline.date().isoformat() if deadline else ""] if b]
    lines = [title,
             f"Reference: {reference}" if reference else "",
             f"Status: {shown}" if shown else "",
             f"Published: {published.date()}" if published else "",
             f"Deadline: {deadline.date()}" if deadline else ""]
    lines = [l for l in lines if l]
    return Item(
        body_code=body_code, item_type=item_type, title=clean(title)[:120], public_url=url,
        summary=clean(" · ".join(bits)) or clean(title)[:120],
        body_txt=clean("\n".join(lines)),
        body_html=clean("<ul>" + "".join(f"<li>{l}</li>" for l in lines) + "</ul>"),
        # The publication date, or nothing. Until 20 Oct 2026 a listing without one gave the
        # DEADLINE here, so expert lists open until 2029 sorted to the top of /funding/all as
        # if published in 2029 (EUAA, Eurojust, EUDA, ETF, ERA). Victor's rule for ECDC on
        # 30 Sep: the item's published date, else NULL, never the deadline.
        document_date=published, creation_date=now, source_kind=source_kind,
        guid=reference or url,
        # published_reference=False: `reference` is our stand-in (ERA's URL slug), not the body's.
        extras={"tender_reference": (reference or None) if published_reference else None,
                "status": derived, "deadline": deadline})


def _from_item_pages(items: list[Item], *, fetch_bodies: bool = True) -> list[Item]:
    """Read each listed item's own page: its publication date and its text.

    For listings that print only a title, a reference and a deadline (Eurojust, ETF, EUAA,
    EUDA, ERA): the card alone gave a body of 32-160 characters and no publication date.
    Inside a sync an item already stored complete is not fetched again ("known"), and the
    upsert keeps what is stored. A page that cannot be read leaves the card as it was."""
    if not fetch_bodies:
        return items
    from services.scrapers.economy_common import fetch_detail_dated
    for it in items:
        if not it.public_url or "#" in it.public_url:
            continue          # a row without its own page (listing URL + fragment)
        try:
            txt, html, kind, dt, _carrier = fetch_detail_dated(it.public_url)
        except Exception:  # noqa: BLE001 -- one page never stops the listing
            continue
        if kind in ("known", "unreachable", "moved", "gated"):
            continue
        if txt and len(txt) > len(it.body_txt or ""):
            it.body_txt, it.body_html = txt, html
            if kind != "html":
                it.source_kind = kind
        if dt is not None:
            it.document_date = dt
    return items


# --------------------------------------------------------------------------- #
# Drupal "Views table" agencies (one <tr> per item, cells tagged
# views-field-<field>). Confirmed for EFCA; reusable for any EU-theme Views
# table by passing the field-class names.
# --------------------------------------------------------------------------- #
def parse_views_table(html: str, base: str, *, body_code: str, item_type: str,
                      source_kind: str, ref_field: str, title_field: str = "title",
                      deadline_field: str | None = None, status: str = "") -> list[Item]:
    now = datetime.now(timezone.utc)
    out: list[Item] = []
    body = re.search(r"<tbody>(.*?)</tbody>", html, re.S)
    if not body:
        return out
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1), re.S):
        def cell(field: str) -> str:
            m = re.search(rf'views-field-{re.escape(field)}[^>]*>(.*?)</td>', row, re.S)
            return m.group(1) if m else ""
        title_cell = cell(title_field)
        am = re.search(r'href="([^"]+)"', title_cell)
        title = _txt(title_cell)
        if not title:
            continue
        href = am.group(1) if am else ""
        reference = _txt(cell(ref_field))
        url = _row_url(base, href, reference, title)
        dl = _parse_date(_DATE.search(_txt(cell(deadline_field))).group(1)) if (
            deadline_field and _DATE.search(_txt(cell(deadline_field)))) else None
        st = status or _txt(cell("field-opencall-status"))
        out.append(_build(body_code=body_code, item_type=item_type, title=title, url=url,
                          reference=reference, status=st, deadline=dl, now=now,
                          source_kind=source_kind))
    return out


def parse_positional_table(html: str, base: str, *, body_code: str, item_type: str,
                           source_kind: str, title_col: int, deadline_col: int,
                           ref_col: int | None = None, status: str = "") -> list[Item]:
    """For Views tables with un-named columns (e.g. EMA value-1..value-4):
    parse <td> cells by position (0-indexed)."""
    now = datetime.now(timezone.utc)
    out: list[Item] = []
    body = re.search(r"<tbody>(.*?)</tbody>", html, re.S)
    if not body:
        return out
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1), re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) <= max(title_col, ref_col or 0, deadline_col):
            continue
        title = _txt(cells[title_col])
        if not title:
            continue
        am = re.search(r'href="([^"]+)"', cells[title_col])
        href = am.group(1) if am else ""
        reference = _txt(cells[ref_col]) if ref_col is not None else ""
        url = _row_url(base, href, reference, title)
        dm = _DATE.search(_txt(cells[deadline_col]))
        dl = _parse_date(dm.group(1)) if dm else None
        out.append(_build(body_code=body_code, item_type=item_type, title=title, url=url,
                          reference=reference, status=status, deadline=dl, now=now,
                          source_kind=source_kind))
    return out


def _fetch(url: str) -> str:
    return requests.get(url, headers=_HEADERS, timeout=40).text


def _fetch_or_wall(url: str) -> str:
    """A page's text; a refusal or a challenge page raises SourceBlocked, never parses to nothing."""
    r = requests.get(url, headers=_HEADERS, timeout=40)
    raise_if_blocked("procurement page", r.status_code, r.text)
    return r.text


def _split_calls(items: list[Item]) -> tuple[list[Item], list[Item]]:
    """Split a procurement listing into (tenders, eoi_calls) by reference / title."""
    tenders, calls = [], []
    for it in items:
        ref = (it.guid or "").upper()
        is_eoi = "/CEI" in ref or "EOI" in ref or "expression of interest" in it.title.lower()
        (calls if is_eoi else tenders).append(it)
    return tenders, calls


# --------------------------------------------------------------------------- #
# Cedefop — the WHOLE archive (every listing page) plus each procedure's own page.
#
# Audit 30 Sep 2026 (API Audit doc, "Walk · cedefop"): the old reader took page 0
# only (27 of 464 procedures), dropped the listing's status column, stored the
# closing date as document_date and never saw an EXTENDED closing date, so an open
# tender (CEDEFOP/2026/OP/0012) read as closed. The detail page states everything:
#   Procurement type | Status | Official Publication Date | Closing date |
#   Extended closing date (when extended) | Reference | Downloads
# Field names reuse the funding folder's (Victor, 30 Sep): tender_reference,
# status (open | forthcoming | closed) and deadline travel in Item.extras; the
# Official Publication Date is document_date.
# --------------------------------------------------------------------------- #
_CEDEFOP = "https://www.cedefop.europa.eu"
_CEDEFOP_LISTING = _CEDEFOP + "/en/about-cedefop/public-procurement"
_CEDEFOP_MAX_PAGES = 60      # 20 pages on 30 Sep 2026; a stop, not an expectation
# Rows on the first listing pages, and every open or in-progress procedure, get a
# fresh detail read on every run (that is where deadlines move). Older, finished
# procedures are read once, by a run with CEDEFOP_FULL_DETAILS=1; later runs send
# no date and no body for them, and the upsert keeps what is stored.
_CEDEFOP_FRESH_PAGES = 2
_CEDEFOP_LIVE = {"open", "in progress"}
_CEDEFOP_CACHE: dict = {}    # one crawl serves both ingest functions in a run
_CEDEFOP_CACHE_TTL = 1800


def _get_ok(url: str) -> str:
    """GET that fails loudly: an error page must not parse to zero rows."""
    r = requests.get(url, headers=_HEADERS, timeout=40)
    r.raise_for_status()
    return r.text


def _cedefop_listing_rows(html: str) -> list[dict]:
    body = re.search(r"<tbody>(.*?)</tbody>", html, re.S)
    if not body:
        return []
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1), re.S):
        def cell(field: str) -> str:
            m = re.search(rf'views-field-{field}[^>]*>(.*?)</td>', tr, re.S)
            return m.group(1) if m else ""
        title_cell = cell("title")
        title = _txt(title_cell)
        if not title:
            continue
        am = re.search(r'href="([^"]+)"', title_cell)
        href = _html.unescape(am.group(1)) if am else ""
        reference = _txt(cell("field-ced-procurement-reference"))
        dm = _DATE.search(_txt(cell("field-ced-closing-date-time")))
        rows.append({
            "title": title,
            "url": _row_url(_CEDEFOP, href, reference, title),
            "reference": reference,
            "closing": _parse_date(dm.group(1)) if dm else None,
            "status_raw": _txt(cell("field-ced-procurement-status")),
        })
    return rows


_CEDEFOP_LABELS = ("Procurement type", "Status", "Official Publication Date", "Closing date",
                   "Extended closing date", "Reference", "Related Country", "Downloads")


def _cedefop_detail(url: str) -> dict:
    """Read one procedure page: description, the Call details block, downloads."""
    page = _get_ok(url.split("#")[0])
    main = re.search(r"<h1.*?</h1>(.*?)(?:<footer|region-footer)", page, re.S)
    main = main.group(1) if main else page
    parts = re.split(r"Call details", main, maxsplit=1)
    desc_html = parts[0]
    details = _txt(parts[1]) if len(parts) > 1 else ""
    out: dict = {}
    # "Label value Label value ..." -> dict, by the known labels in page order.
    pat = "|".join(re.escape(l) for l in sorted(_CEDEFOP_LABELS, key=len, reverse=True))
    marks = [(m.start(), m.end(), m.group(0)) for m in re.finditer(pat, details)]
    for i, (_s, e, label) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(details)
        out.setdefault(label, details[e:end].strip())
    paras = [p for p in (_txt(x) for x in re.findall(r"<p[^>]*>(.*?)</p>", desc_html, re.S)) if p]
    # The first paragraph repeats the reference; keep the rest.
    ref = out.get("Reference", "")
    out["description"] = [p for p in paras if p != ref]
    out["links"] = sorted(set(re.findall(
        r'href="(https?://(?:ted\.europa\.eu|ec\.europa\.eu/info/funding-tenders)[^"]+)"', desc_html)))
    out["documents"] = _cedefop_documents(page)
    return out


def _documents_txt(docs: list[dict]) -> list[str]:
    """The procedure body's list of its files (procurement_documents holds their text)."""
    return [f"Document: {d['title']} ("
            + ", ".join(x for x in [(d.get("file_format") or "").upper(),
                                    d["document_date"].isoformat() if d.get("document_date") else ""] if x)
            + f") {d['file_url']}" for d in docs]


def _documents_html(docs: list[dict]) -> str:
    if not docs:
        return ""
    return "<h2>Documents</h2><ul>" + "".join(
        f'<li><a href="{_html.escape(d["file_url"])}">{_html.escape(d["title"])}</a>'
        + "".join(f" · {_html.escape(x)}" for x in [(d.get("file_format") or "").upper(),
                  d["document_date"].isoformat() if d.get("document_date") else ""] if x)
        + "</li>" for d in docs) + "</ul>"


# 27 Nov 2009 is Cedefop's site-migration stamp, not a file's date: measured 30 Sep 2026
# over all 464 procedure pages it sits on 720 of 1,500 dated files, across 110 procedures
# published 2004-2009, and no other date appears on more than 5 procedures (the ECDC
# 27 Jul 2017 pattern). Those files get no date rather than a wrong one.
_CEDEFOP_MIGRATION_STAMP = datetime(2009, 11, 27, tzinfo=timezone.utc)


def _cedefop_documents(page: str) -> list[dict]:
    """The Downloads block: one entry per file (a document in two languages is two files).
      <div class="dfu-file file-pdf"> <p class="dfu-file-title">Title</p>
        <div class="dfu-metadata"><span>27/11/2009</span></div>
        <span class="file-lang"><a href=".." type="application/pdf; length=65714" lang="en">
    The date is the one Cedefop shows next to the file; absent, or the site-migration
    stamp, it stays None."""
    group = re.search(r'id="group-downloads"(.*?)(?:id="group-(?!downloads)|<footer|$)', page, re.S)
    if not group:
        return []
    docs = []
    for block in re.split(r'<div\s+class="dfu-file[\s"]', group.group(1))[1:]:
        tm = re.search(r'class="dfu-file-title"[^>]*>(.*?)</p>', block, re.S)
        dm = re.search(r'class="dfu-metadata"[^>]*>\s*<span[^>]*>([^<]+)</span>', block, re.S)
        title = _txt(tm.group(1)) if tm else ""
        date = _parse_date(dm.group(1).strip()) if dm else None
        if date == _CEDEFOP_MIGRATION_STAMP:
            date = None
        for a in re.findall(r'<span class="file-lang">\s*(<a\b[^>]*>)', block, re.S):
            hm = re.search(r'href="([^"]+)"', a)
            if not hm:
                continue
            url = _html.unescape(hm.group(1))
            if url.startswith("/"):
                url = _CEDEFOP + url
            lm = re.search(r'\blang="([^"]+)"', a)
            sm = re.search(r'length=(\d+)', a)
            name = unquote(url.rsplit("/", 1)[-1])
            fm = re.search(r"\.([A-Za-z0-9]{2,5})$", name)
            docs.append({"title": title or name, "file_url": url, "file_name": name,
                         "file_format": fm.group(1).lower() if fm else None,
                         "file_size": int(sm.group(1)) if sm else None,
                         "language": lm.group(1).lower() if lm else None,
                         "document_date": date.date() if date else None})
    return docs


def _cedefop_status(raw: str, deadline: datetime | None, now: datetime) -> str:
    """Normalise to the Funding & Tenders vocabulary. "Open" is a claim that needs a
    deadline still ahead (the consultations `_status` rule); "In progress" means
    evaluation, closed to bidders."""
    if raw.strip().lower() == "open" and deadline is not None and deadline >= now:
        return "open"
    return "closed"


# "This call has been published in the Supplement to the Official Journal of the European
# Union 2014/S 156-279480 of 16/08/2014." Also seen on Cedefop's pages: "Communities",
# "ref. 2013/S 132-227576 of 10/07/2013", "ref.: Contract notice– 2010/S 167-255566 of
# 28.08.2010" and "2011/S 89-144121of 07/05/2011" (no space), so the gaps admit any
# character but a line break and the day may follow "of" directly.
_CEDEFOP_OJ_DATE = re.compile(
    r"Official Journal[^\n]{0,120}?\d{4}/S\s?\d+-\d+[^\n]{0,40}?(?:of|dated|on)\s*"
    r"(\d{1,2}[/.]\d{1,2}[/.]\d{4})")


def _cedefop_published(detail: dict, deadline: datetime | None) -> datetime | None:
    """The procedure's publication date, or None when the page's date cannot be one.

    API audit, 16 Oct 2026: 88 of 451 tenders carried an "Official Publication Date"
    AFTER their own closing date (92 with the calls). 77 were the site-migration stamp
    (27/11/2009, rejected for file dates since 30 Sep but not for the procedure); the
    other 15 had day and month swapped (page 08/12/2008 where the page's own Official
    Journal sentence says 12/08/2008; proven on 5, the rest have no such sentence). A
    date later than the deadline is not when bidders could read the call. The OJ
    sentence's day is used when the page has one (9 of 92); otherwise the date is left
    empty rather than inferred (Victor, 16 Oct: the 6 unproven swaps stay empty)."""
    page_date = _parse_date(detail.get("Official Publication Date", ""))
    if page_date == _CEDEFOP_MIGRATION_STAMP:
        page_date = None
    if page_date is not None and (deadline is None or page_date <= deadline):
        return page_date
    for para in detail.get("description") or []:
        m = _CEDEFOP_OJ_DATE.search(para)
        if m:
            oj = _parse_date(m.group(1).replace(".", "/"))
            if oj is not None and (deadline is None or oj <= deadline):
                return oj
    return None


def _cedefop_type(ptype: str, reference: str, title: str) -> str:
    """tender | grant | eoi_call from the page's "Procurement type"; a listing-only row
    (no page read) is guessed from the reference and the writer keeps the stored type.

    API audit, 16 Oct 2026: Cedefop's listing mixes three kinds and 89 "Call for
    proposals" (grants: ReferNet, DG EAC calls) were served under /cedefop-tenders."""
    p = ptype.lower()
    if p:
        if "expression of interest" in p:
            return "eoi_call"
        return "grant" if "proposal" in p else "tender"
    ref, t = reference.upper(), title.lower()
    if "/CEI" in ref or "EOI" in ref or "expression of interest" in t:
        return "eoi_call"
    if ref.startswith(("GP/", "CEDEFOP NO GP/")) or "call for proposals" in t:
        return "grant"
    return "tender"


def _cedefop_item(row: dict, detail: dict | None, now: datetime) -> Item:
    ptype = (detail or {}).get("Procurement type", "")
    item_type = _cedefop_type(ptype, row["reference"], row["title"])
    extended = _parse_date((detail or {}).get("Extended closing date", ""))
    closing = _parse_date((detail or {}).get("Closing date", "")) or row["closing"]
    deadline = extended or closing
    published = _cedefop_published(detail, deadline) if detail is not None else None
    status = _cedefop_status(row["status_raw"], deadline, now)
    item = Item(
        body_code="cedefop", item_type=item_type,
        title=clean(row["title"])[:120], public_url=row["url"],
        summary=clean(" · ".join(b for b in [row["reference"], row["status_raw"],
                                               deadline.date().isoformat() if deadline else ""] if b)),
        creation_date=now, source_kind="cedefop_procurement", guid=row["reference"] or row["url"],
        extras={"tender_reference": row["reference"] or None, "status": status,
                # item_type came from the page's Procurement type only when the page
                # was read; otherwise it is a guess from the reference, and the writer
                # keeps the stored type (sync_economy._keep_stored_type).
                "type_from_page": detail is not None},
    )
    if detail is None:
        # Not re-read this run: send no date, deadline or body, so the stored values stand.
        return item
    facts = [("Reference", row["reference"]), ("Procurement type", ptype),
             ("Status", row["status_raw"] or detail.get("Status", "")),
             ("Official publication date", published.date().isoformat() if published else ""),
             ("Closing date", closing.date().isoformat() if closing else ""),
             ("Extended closing date", extended.date().isoformat() if extended else "")]
    facts = [(k, v) for k, v in facts if v]
    desc = detail.get("description") or []
    links = detail.get("links") or []
    docs = detail.get("documents") or []
    item.body_txt = clean("\n".join([row["title"], *desc, *(f"{k}: {v}" for k, v in facts), *links,
                                     *_documents_txt(docs)]))
    item.body_html = clean(
        f"<h1>{_html.escape(row['title'])}</h1>"
        + "".join(f"<p>{_html.escape(p)}</p>" for p in desc)
        + "<dl>" + "".join(f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>" for k, v in facts)
        + "</dl>"
        + ("<ul>" + "".join(f'<li><a href="{_html.escape(u)}">{_html.escape(u)}</a></li>' for u in links)
           + "</ul>" if links else "")
        + _documents_html(docs))
    item.document_date = published
    item.extras["deadline"] = deadline
    return item


def _cedefop_all(*, fetch_bodies: bool = True) -> list[Item]:
    import os
    import time
    full = os.environ.get("CEDEFOP_FULL_DETAILS") == "1"
    key = (fetch_bodies, full)
    hit = _CEDEFOP_CACHE.get(key)
    if hit and time.time() - hit[0] < _CEDEFOP_CACHE_TTL:
        return hit[1]
    now = datetime.now(timezone.utc)
    items: list[Item] = []
    seen: set = set()
    for page in range(_CEDEFOP_MAX_PAGES):
        rows = _cedefop_listing_rows(_get_ok(f"{_CEDEFOP_LISTING}?page={page}"))
        if not rows:
            break
        for row in rows:
            ident = row["reference"] or row["url"]
            if ident in seen:
                continue
            seen.add(ident)
            want = fetch_bodies and (full or page < _CEDEFOP_FRESH_PAGES
                                     or row["status_raw"].lower() in _CEDEFOP_LIVE)
            detail = None
            if want:
                try:
                    detail = _cedefop_detail(row["url"])
                except requests.RequestException as exc:
                    print(f"    [WARN] cedefop detail {row['reference']}: {exc}", flush=True)
            items.append(_cedefop_item(row, detail, now))
    if not items:
        raise RuntimeError("Cedefop procurement listing parsed to zero rows")
    _CEDEFOP_CACHE[key] = (time.time(), items)
    return items


def ingest_cedefop_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return [it for it in _cedefop_all(fetch_bodies=fetch_bodies) if it.item_type == "tender"]


def ingest_cedefop_calls(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return [it for it in _cedefop_all(fetch_bodies=fetch_bodies) if it.item_type == "eoi_call"]


def ingest_cedefop_grants(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return [it for it in _cedefop_all(fetch_bodies=fetch_bodies) if it.item_type == "grant"]


# --------------------------------------------------------------------------- #
# EMA — its notices on the Funding & Tenders portal (buyer 47352428).
# --------------------------------------------------------------------------- #
_EMA = "https://www.ema.europa.eu"
_EMA_FT_BUYER_ID = "47352428"
_EMA_CACHE: dict = {}


def _ema_all() -> list[Item]:
    """EMA's procurement page shows only what is current and links to the Funding &
    Tenders portal for everything else (API audit, 1 Oct 2026, "Walk · EMA"): the
    whole archive is read from the portal by EMA's buyer id, as for EEA and EFSA."""
    import time
    hit = _EMA_CACHE.get("all")
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    items = _ft_buyer_notices(body_code="ema", buyer_id=_EMA_FT_BUYER_ID, source_kind="ema_ft_notice",
                              now=datetime.now(timezone.utc), split_eoi=True)
    _EMA_CACHE["all"] = (time.time(), items)
    return items


def ingest_ema_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return [it for it in _ema_all() if it.item_type == "tender"]


# Agencies whose own procurement page gave nothing (20 Oct 2026, /api/v2/funding read: the
# Eurofound, FRA and EU-OSHA-calls endpoints had answered total 0 since they were published)
# while the Funding & Tenders portal holds their notices: Eurofound 10 (3 open), FRA 2 (both
# open, though FRA's own page said "no open procedures"), EU-OSHA's calls for expression of
# interest. Buyer ids read from SEDIA's cftPartyLegalEntityId on one notice of each.
_FT_AGENCY_BUYER_IDS = {"eurofound": "47352392", "fra": "47352374", "eu_osha": "47352424", "euaa": "47352474"}
_FT_AGENCY_CACHE: dict = {}


def _ft_agency(body_code: str) -> list[Item]:
    """Every portal notice of one agency, tenders and calls for expression of interest split,
    read once per half hour (its tender and call ingestors run back to back)."""
    import time
    hit = _FT_AGENCY_CACHE.get(body_code)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    items = _ft_buyer_notices(body_code=body_code, buyer_id=_FT_AGENCY_BUYER_IDS[body_code],
                              source_kind=f"{body_code}_ft_notice", now=datetime.now(timezone.utc),
                              split_eoi=True)
    _FT_AGENCY_CACHE[body_code] = (time.time(), items)
    return items


def ingest_euaa_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    """EUAA's tenders, from its notices on the Funding & Tenders portal (buyer 47352474). Its own
    page, read for /funding/euaa-calls, was never read for tenders (owner decision, 28 Dec 2026)."""
    return [it for it in _ft_agency("euaa") if it.item_type == "tender"]


def ingest_ema_calls(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return [it for it in _ema_all() if it.item_type == "eoi_call"]


# --------------------------------------------------------------------------- #
# EFCA — European Fisheries Control Agency (Drupal Views tables).
#
# API audit, 30 Sep 2026 ("Walk · EFCA"): /en/content/open-calls-tender now lists JOB
# VACANCIES (2 were served as tenders); 26 procedures were stored twice (EFCA moved
# from /en/node/NNN to slug addresses and identity was the address); EFCA's own
# Open/Closed column was overwritten by fixed labels; the deadline was document_date.
# Victor's decisions, 30 Sep: stop reading the vacancies page; identity by EFCA
# reference; status from EFCA's column (open only while Open and the deadline is
# ahead); document_date = the linked Funding & Tenders notice's publication date.
# About 40 pages in all, so every procedure page is read each run.
# --------------------------------------------------------------------------- #
_EFCA = "https://www.efca.europa.eu"
_EFCA_PROCEDURES = _EFCA + "/en/content/negotiated-procedures"   # same table as the procurement plan
_EFCA_CALLS = _EFCA + "/en/content/calls-expression-interest"


def _efca_rows(html: str, *, ref_field: str, deadline_field: str, status_field: str | None) -> list[dict]:
    body = re.search(r"<tbody>(.*?)</tbody>", html, re.S)
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1) if body else "", re.S):
        def cell(field: str) -> str:
            m = re.search(rf'views-field-{field}[^>]*>(.*?)</td>', tr, re.S)
            return m.group(1) if m else ""
        am = re.search(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', cell("title"), re.S)
        if not am or not _txt(am.group(2)):
            continue
        dm = re.search(r'datetime="([^"]+)"', cell(deadline_field))
        href = _html.unescape(am.group(1))
        rows.append({
            "title": _txt(am.group(2)),
            "url": href if href.startswith("http") else _EFCA + href,
            "reference": _txt(cell(ref_field)),
            "deadline": _iso(dm.group(1)) if dm else None,
            "status_raw": _txt(cell(status_field)) if status_field else "",
        })
    return rows


def _efca_detail(url: str) -> dict:
    page = _get_ok(url)
    m = re.search(r"<h1.*?</h1>(.*?)(?:<footer|ecl-site-footer)", page, re.S)
    block = m.group(1) if m else ""
    text = _txt(block)
    # The procedure's content starts at its "Type" label; before it sit the breadcrumb
    # trail and the title repeated (on calls-for-interest pages).
    start = re.search(r"\bType\s", text)
    text = text[start.start():] if start else text
    notices = list(dict.fromkeys(_FT_NOTICE.findall(page)))
    kind = re.search(r"\bType\s+(.+?)\s+(?:Number|Deadline)\b", text)
    oj = re.search(r"published in the Official Journal[^.]*?on (\d{1,2}/\d{1,2}/\d{4})", text)
    return {"text": text[:4000], "notices": notices,
            "kind": kind.group(1).strip() if kind else "",
            "oj_note": oj.group(0) if oj else ""}


def _efca_item(row: dict, detail: dict | None, *, item_type: str, now: datetime) -> Item:
    deadline = row["deadline"]
    said_open = row["status_raw"].lower() == "open" if row["status_raw"] else True
    status = "open" if said_open and deadline is not None and deadline >= now else "closed"
    ref = row["reference"]
    item = Item(
        body_code="efca", item_type=item_type, title=clean(row["title"])[:120], public_url=row["url"],
        summary=clean(" · ".join(b for b in [ref, row["status_raw"],
                                               deadline.date().isoformat() if deadline else ""] if b)),
        creation_date=now, source_kind="efca_procurement", guid=ref or row["url"],
        extras={"tender_reference": ref or None, "status": status, "deadline": deadline},
    )
    if detail is None:
        return item
    notice = next((n for n in detail["notices"] if n.endswith("-CN")), None) or next(iter(detail["notices"]), None)
    published = _ft_notice_date(notice) if notice else None
    facts = [("Reference", ref), ("Procedure type", detail["kind"]),
             ("Status on EFCA's site", row["status_raw"]),
             ("Funding & Tenders notice", notice or ""),
             ("Notice published", published.date().isoformat() if published else ""),
             ("Deadline", deadline.strftime("%Y-%m-%d %H:%M UTC") if deadline else "")]
    facts = [(k, v) for k, v in facts if v]
    lines = [row["title"], detail["text"], *(f"{k}: {v}" for k, v in facts)]
    item.body_txt = clean("\n".join(l for l in lines if l))
    item.body_html = clean(
        f"<h1>{_html.escape(row['title'])}</h1><p>{_html.escape(detail['text'])}</p>"
        + "<dl>" + "".join(f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>" for k, v in facts)
        + "</dl>")
    item.document_date = published if published and (deadline is None or published <= deadline) else None
    return item


def _efca_read(listing: str, *, item_type: str, ref_field: str, deadline_field: str,
               status_field: str | None, fetch_bodies: bool) -> list[Item]:
    now = datetime.now(timezone.utc)
    rows = _efca_rows(_get_ok(listing), ref_field=ref_field, deadline_field=deadline_field,
                      status_field=status_field)
    if not rows:
        raise RuntimeError(f"EFCA listing parsed to zero rows: {listing}")
    items, seen = [], set()
    for row in rows:
        ident = row["reference"] or row["url"]
        if ident in seen:
            continue
        seen.add(ident)
        detail = None
        if fetch_bodies:
            try:
                detail = _efca_detail(row["url"])
            except requests.RequestException as exc:
                print(f"    [WARN] efca detail {row['url'][-60:]}: {exc}", flush=True)
        items.append(_efca_item(row, detail, item_type=item_type, now=now))
    return items


def ingest_efca_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _efca_read(_EFCA_PROCEDURES, item_type="tender", ref_field="field-number",
                      deadline_field="field-deadline", status_field="field-opencall-status",
                      fetch_bodies=fetch_bodies)


def ingest_efca_calls(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _efca_read(_EFCA_CALLS, item_type="eoi_call", ref_field="field-expression-interest-number",
                      deadline_field="field-deadline-for-applications", status_field=None,
                      fetch_bodies=fetch_bodies)


# --- EFSA ----------------------------------------------------------------- #
# API audit, 30 Sep 2026 ("Walk · EFSA"): the reader took the FIRST table of
# /en/calls/procurement only (live calls; closed calls drop off the page), stored the
# deadline as document_date, hard-coded "Open" and kept no reference: 10 rows.
# Victor's decisions, 30 Sep: EFSA's notices from SEDIA by its buyer id (314 notices,
# planned calls included, the page's items among them), through the shared reader;
# plus the closed procedures below EUR 140k that only EFSA's own site keeps.
_EFSA = "https://www.efsa.europa.eu"
_EFSA_FT_BUYER_ID = "47352394"
_EFSA_NEGOTIATED = _EFSA + "/en/procurement/closed-negotiated-procedures"
_EFSA_NP_REF = re.compile(r"(NP[/-]EFSA[/-][A-Z]+[/-]\d{4}[/-]\d{2})")


def _efsa_negotiated_cards(html: str) -> list[dict]:
    rows = []
    for art in re.findall(r'<article class="node call[^"]*negotiated-procedures[^"]*">(.*?)</article>', html, re.S):
        am = re.search(r'<a href="([^"]+)"[^>]*>(.*?)</a>', art, re.S)
        if not am:
            continue
        title = _txt(am.group(2))
        rm = _EFSA_NP_REF.search(title)
        bm = re.search(r'field-budget.*?content="([^"]+)"', art, re.S)
        lm = re.search(r'field-start-date.*?field__item">([^<]+)<', art, re.S)
        dm = re.search(r'field-end-date.*?datetime="([^"]+)"', art, re.S)
        href = _html.unescape(am.group(1))
        rows.append({"title": title, "url": href if href.startswith("http") else _EFSA + href,
                     "reference": rm.group(1) if rm else "",
                     "budget": bm.group(1) if bm else "", "launch": _txt(lm.group(1)) if lm else "",
                     "deadline": _efsa_wall_time(dm.group(1)) if dm else None})
    return rows


def _efsa_wall_time(value: str) -> datetime | None:
    """EFSA's <time datetime="2024-06-14T23:59:59Z"> is Parma wall time labelled UTC: the
    same page shows "14 June 2024 - 23:59 (CEST)" (checked on 4 pages, 30 Sep 2026). Read
    it as Europe/Rome and convert, or every deadline is one or two hours late."""
    from zoneinfo import ZoneInfo
    try:
        wall = datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")
    except (TypeError, ValueError):
        return None
    return wall.replace(tzinfo=ZoneInfo("Europe/Rome")).astimezone(timezone.utc)


_EFSA_REF_LABEL = re.compile(
    r"(?:Ref|Reference|Call reference)\s*(?:<[^>]+>\s*)*:?\s*(?:<[^>]+>\s*)*"
    r"(NP[/-]EFSA[/-][A-Z]+[/-]\d{4}[/-]\d{2})")


def _efsa_call_detail(page: str) -> dict:
    """One archive procedure's own page (efsa.europa.eu/en/call/{slug}): the publication
    date, the deadline, the reference and the description. The reference comes from a
    labelled line only: the text can cite earlier procedures (the IUCLID call names its
    2019 predecessor)."""
    out: dict = {}
    pm = re.search(r'Published<span[^>]*>:</span></div>\s*<div[^>]*>\s*<time datetime="(\d{4}-\d{2}-\d{2})', page)
    out["published"] = (datetime.strptime(pm.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
                        if pm else None)
    dm = re.search(r'field-end-date.*?<time datetime="([^"]+)"', page, re.S)
    out["deadline"] = _efsa_wall_time(dm.group(1)) if dm else None
    refs = {r.replace("-", "/") for r in _EFSA_REF_LABEL.findall(page)}
    out["reference"] = refs.pop() if len(refs) == 1 else ""
    region = re.search(r'class="field-paragraphs(.*?)(?:class="inpage-nav|</main>)', page, re.S)
    blocks = []
    for tag, inner in re.findall(r"<(h[2-4]|p|li)\b[^>]*>(.*?)</\1>", region.group(1) if region else "", re.S):
        text = _txt(inner)
        if text:
            blocks.append(("h" if tag.startswith("h") else tag, text))
    out["blocks"] = blocks
    return out


def _efsa_blocks_html(blocks: list[tuple[str, str]]) -> str:
    out, in_list = [], False
    for kind, text in blocks:
        if kind == "li" and not in_list:
            out.append("<ul>"); in_list = True
        if kind != "li" and in_list:
            out.append("</ul>"); in_list = False
        tag = {"h": "h2", "p": "p", "li": "li"}[kind]
        out.append(f"<{tag}>{_html.escape(text)}</{tag}>")
    if in_list:
        out.append("</ul>")
    return "".join(out)


def _efsa_negotiated(now: datetime) -> list[Item]:
    """EFSA's procedures below EUR 140k: the cards of its archive page (no publication
    date there), then each procedure's own page for the publication date, the reference
    where the title lacks it, the description and the deadline (Part B, 30 Sep 2026)."""
    rows, page = [], 0
    while page < 20:
        batch = _efsa_negotiated_cards(_get_ok(f"{_EFSA_NEGOTIATED}?page={page}"))
        if not batch:
            break
        rows += batch
        page += 1
    items = []
    for r in rows:
        try:
            detail = _efsa_call_detail(_get_ok(r["url"]))
        except Exception as exc:  # noqa: BLE001 - one page must not stop the run
            print(f"    [WARN] efsa call page {r['url'][-60:]}: {type(exc).__name__}", flush=True)
            detail = {"published": None, "deadline": None, "reference": "", "blocks": []}
        deadline = detail["deadline"] or r["deadline"]
        r["reference"] = r["reference"] or detail["reference"]
        published = detail["published"]
        blocks = detail["blocks"]
        facts = [("Reference", r["reference"]), ("Procedure type", "negotiated procedure below EUR 140,000"),
                 ("Estimated budget", f"EUR {r['budget']}" if r["budget"] else ""),
                 ("Published", published.date().isoformat() if published else ""),
                 ("Approximate launch", r["launch"]),
                 ("Deadline", deadline.strftime("%Y-%m-%d %H:%M UTC") if deadline else ""),
                 ("Status on EFSA's site", "deadline closed")]
        facts = [(k, v) for k, v in facts if v]
        items.append(Item(
            body_code="efsa", item_type="tender", title=clean(r["title"])[:120], public_url=r["url"],
            summary=clean(" · ".join(b for b in [r["reference"], "negotiated procedure",
                                                   deadline.date().isoformat() if deadline else ""] if b)),
            body_txt=clean("\n".join([r["title"], *(t for _k, t in blocks),
                                      *(f"{k}: {v}" for k, v in facts), r["url"]])),
            body_html=clean(f"<h1>{_html.escape(r['title'])}</h1>" + _efsa_blocks_html(blocks)
                            + "<dl>" + "".join(f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>"
                                               for k, v in facts) + "</dl>"),
            # A procedure cannot be published after its own deadline (the ECDC rule).
            document_date=published if published and (deadline is None or published <= deadline) else None,
            creation_date=now, source_kind="efsa_negotiated",
            guid=r["reference"] or r["url"],
            extras={"tender_reference": r["reference"] or None,
                    "status": "open" if deadline is not None and deadline >= now else "closed",
                    "deadline": deadline},
        ))
    return items


def _title_key(title: str) -> str:
    """A title without its procedure reference, lower-case, words only."""
    return re.sub(r"\W+", " ", _EFSA_NP_REF.sub("", title).lower()).strip()


def _efsa_drop_portal_duplicates(portal: list[Item], archive: list[Item]) -> list[Item]:
    """An archive procedure that is also on the portal (as an ex-ante notice) is ONE
    procedure: keep the portal notice, which has a publication date (Victor, 30 Sep
    2026; 4 of 27)."""
    portal_text = [f"{it.title} {it.body_txt or ''}" for it in portal]
    portal_keys = [_title_key(it.title) for it in portal]
    kept = []
    for it in archive:
        ref = it.extras.get("tender_reference")
        key = _title_key(it.title)
        on_portal = (ref and any(ref in t for t in portal_text)) or \
            (len(key) >= 20 and any(key in k or (len(k) >= 20 and k in key) for k in portal_keys))
        if not on_portal:
            kept.append(it)
    return kept


def ingest_efsa_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    now = datetime.now(timezone.utc)
    portal = _ft_buyer_notices(body_code="efsa", buyer_id=_EFSA_FT_BUYER_ID,
                               source_kind="efsa_ft_notice", now=now)
    return portal + _efsa_drop_portal_duplicates(portal, _efsa_negotiated(now))


# --------------------------------------------------------------------------- #
# The body's own page and its Funding & Tenders notices (27 Dec 2026). Census of the portal's open
# notices against the rows we hold: ETF, ECDC, EUDA and EEAS had open ones their own page did not
# give us, and EUDA's page is refused. So each of these routes reads both.
# --------------------------------------------------------------------------- #
_UNION_BUYER_IDS = {"etf": "47352386", "ecdc": "47352438", "echa": "47352412", "eige": "47352446",
                    "eurojust": "47352432", "euda": "47352422", "eeas": "47352512"}
# A reference of the buyer's own, as its page writes it: one procedure then stays one row.
_UNION_REFERENCES = {"euda": ("EUDA/", "EMCDDA/"), "etf": ("ETF/",), "ecdc": ("ECDC/",), "echa": ("ECHA/",),
                     "eige": ("EIGE/",), "eurojust": ("EUROJUST/",), "eeas": ("EEAS",)}
_WALL_STATUSES = (401, 403)


def _norm_ref(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def _same_by_id(row: Item, notice_id: str, call_ref: str) -> bool:
    """The row carries the notice's id or the buyer's reference."""
    text = _norm_ref(" ".join(str(x or "") for x in (
        (row.extras or {}).get("tender_reference"), row.public_url, row.title, row.body_txt)))
    root, call = _norm_ref(notice_id.rsplit("-", 1)[0]), _norm_ref(call_ref)
    return (len(root) >= 8 and root in text) or (len(call) >= 8 and call in text)


def _same_by_title(row: Item, call_ref: str, title: str, published: date) -> bool:
    """One title, and the row was still running when the notice was published. The same title comes
    back every few years, so a row that had closed by then is another procedure."""
    own_ref = _norm_ref((row.extras or {}).get("tender_reference"))
    if own_ref and call_ref and own_ref != _norm_ref(call_ref):
        return False
    a, b = _title_key(row.title or ""), _title_key(title or "")
    if min(len(a), len(b)) < 25 or not (a in b or b in a):
        return False
    deadline = (row.extras or {}).get("deadline")
    if deadline is None:
        return (row.extras or {}).get("status") != "closed"
    return (deadline.date() if isinstance(deadline, datetime) else deadline) >= published


def _listed_row(own: list[Item], notice_id: str, call_ref: str, title: str, published: date) -> Item | None:
    """The page's row of this notice: by id or reference first, else the latest still-running title."""
    for row in own:
        if _same_by_id(row, notice_id, call_ref):
            return row
    titled = [r for r in own if _same_by_title(r, call_ref, title, published)]
    far = datetime.min.replace(tzinfo=timezone.utc)
    return max(titled, key=lambda r: (r.extras or {}).get("deadline") or far, default=None)


def _take_portal_state(row: Item, notice: Item) -> None:
    """The portal says open: a page row that reads otherwise, or with an older deadline (an
    extension), takes the portal's status and deadline."""
    mine, theirs = (row.extras or {}).get("deadline"), notice.extras.get("deadline")
    later = theirs is not None and (mine is None or theirs.date() > mine.date())     # the page gives no hour
    if (row.extras or {}).get("status") == "open" and not later:
        return
    row.extras = {**(row.extras or {}), "status": "open", "deadline": theirs if later else mine}
    said = "Open on the Funding & Tenders portal" + (
        f", deadline {theirs.date().isoformat()}" if theirs else "") + "."
    kept = re.sub(r"(?m)^(Status|Deadline): .*$[\n]?", "", row.body_txt or "")
    row.body_txt = clean(f"{kept}\n{said}")
    row.body_html = clean(re.sub(r"<li>(Status|Deadline): [^<]*</li>", "", row.body_html or "")
                          + f"<p>{_html.escape(said)}</p>")


def _held_rows(body_code: str) -> list:
    """The body's procurement rows that came from its own page (a portal row must not suppress its
    own update). A page lists what is current; an older row it dropped is still the same procedure."""
    from sqlalchemy import text
    from core.database import SessionLocal
    session = SessionLocal()
    try:
        return session.execute(text(
            "SELECT tender_reference, public_url, title, body_txt, status, deadline FROM economy_items "
            "WHERE body_code = :b AND item_type IN ('tender', 'eoi_call') AND removed_at IS NULL "
            "AND coalesce(source_kind, '') NOT LIKE '%\\_ft\\_notice'"), {"b": body_code}).all()
    finally:
        session.close()


def _held_elsewhere(held: list, notice_id: str, call_ref: str, title: str, reference: str,
                    published: date) -> bool:
    """A stored page row of this procedure that the upsert could not merge with the notice (it has
    no reference, or another): adding the notice would make a second row. A closed row is matched on
    the id or reference only."""
    for ref, url, held_title, body, status, deadline in held:
        if ref == reference:
            continue          # same reference: the upsert moves that row, one procedure stays one row
        row = Item(body_code="", item_type="tender", title=held_title or "", public_url=url or "",
                   body_txt=body or "", extras={"tender_reference": ref, "status": status, "deadline": deadline})
        if _same_by_id(row, notice_id, call_ref) or (
                status != "closed" and _same_by_title(row, call_ref, title, published)):
            return True
    return False


def _open_portal_notices(body_code: str, own: list[Item], *, item_type: str, split_eoi: bool) -> list[Item]:
    """The buyer's notices still open on the portal that the own page did not list. Open ones only:
    old procedures are referenced differently on a page and on the portal."""
    from services.retention import expired_item
    results = _ft_buyer_results(body_code, _UNION_BUYER_IDS[body_code])
    calls = {((r.get("metadata") or {}).get("identifier") or [None])[0]:
             clean(((r.get("metadata") or {}).get("callIdentifier") or [""])[0] or "") for r in results}
    held = _held_rows(body_code)
    out = []
    for it in _ft_notice_items(results, body_code=body_code, source_kind=f"{body_code}_ft_notice",
                               now=datetime.now(timezone.utc), split_eoi=split_eoi):
        notice = it.extras["tender_reference"]
        call = calls.get(notice) or ""
        day = it.document_date.date() if it.document_date else None
        if (it.extras["status"] != "open" or (split_eoi and it.item_type != item_type)
                or expired_item(it.item_type, day, it.extras.get("deadline"))):
            continue
        published = day or datetime.now(timezone.utc).date()
        row = _listed_row(own, notice, call, it.title, published)
        if row is not None:
            _take_portal_state(row, it)
            continue
        it.item_type = item_type
        if call.upper().startswith(_UNION_REFERENCES[body_code]):
            it.extras["tender_reference"] = call
        if _held_elsewhere(held, notice, call, it.title, it.extras["tender_reference"], published):
            continue
        out.append(it)
    return out


def with_portal_notices(body_code: str, read_own, *, item_type: str = "tender",
                        split_eoi: bool = False) -> list[Item]:
    """The body's own page, plus its open portal notices the page lacks. A page that refuses us is
    named and the run is degraded, as is a page that lists nothing, or a portal that cannot be read."""
    try:
        own = read_own()
    except (SourceBlocked, requests.HTTPError) as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if isinstance(exc, requests.HTTPError) and status not in _WALL_STATUSES:
            raise
        note_partial_read(f"{body_code.upper()}'s own procurement page is refused ({exc}); "
                          "open notices read from the F&T portal")
        return _open_portal_notices(body_code, [], item_type=item_type, split_eoi=split_eoi)
    if not own:
        note_partial_read(f"{body_code.upper()}'s own procurement page listed no {item_type}")
    try:
        return own + _open_portal_notices(body_code, own, item_type=item_type, split_eoi=split_eoi)
    except Exception as exc:  # noqa: BLE001 -- the own page's rows are still written
        note_partial_read(f"{body_code.upper()}: the F&T portal could not be read ({type(exc).__name__}: {exc})"[:300])
        return own


def parse_field_cards(html: str, base: str, *, body_code: str, item_type: str, source_kind: str,
                      title_substr: str, ref_field: str, deadline_field: str,
                      status: str = "") -> list[Item]:
    """Drupal field-card listings (e.g. Eurojust): one card per item, each with a
    title link plus field--name-field-<X> divs for reference and closing date."""
    now = datetime.now(timezone.utc)
    out: list[Item] = []
    title_re = re.compile(r'<a href="([^"]*' + re.escape(title_substr) + r'[^"#?]*)"[^>]*>(.*?)</a>', re.S)
    matches = list(title_re.finditer(html))
    seen = set()
    for i, m in enumerate(matches):
        href, raw = m.group(1), m.group(2)
        title = _txt(raw)
        if not title or len(title) < 8:
            continue
        url = href if href.startswith("http") else base + href
        if url in seen:
            continue
        seen.add(url)
        win = html[m.end(): matches[i + 1].start() if i + 1 < len(matches) else m.end() + 1800]
        rm = re.search(rf'field--name-field-{re.escape(ref_field)}.*?field__item"[^>]*>([^<]+)', win, re.S)
        reference = _txt(rm.group(1)) if rm else ""
        dm = re.search(
            rf'field--name-field-{re.escape(deadline_field)}.*?(\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}[/.]\d{{1,2}}[/.]\d{{4}}|\d{{1,2}}\s+[A-Z][a-z]+\s+\d{{4}})',
            win, re.S)
        dl = _parse_date(dm.group(1)) if dm else None
        out.append(_build(body_code=body_code, item_type=item_type, title=title, url=url,
                          reference=reference, status=status, deadline=dl, now=now,
                          source_kind=source_kind))
    return out


# --- Eurojust — Drupal field-cards --------------------------------------- #
_EUROJUST = "https://www.eurojust.europa.eu"


def ingest_eurojust_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return with_portal_notices("eurojust", lambda: _eurojust_own(fetch_bodies))


def _eurojust_own(fetch_bodies: bool) -> list[Item]:
    items = parse_field_cards(_fetch_or_wall(_EUROJUST + "/about-us/procurement/ongoing-calls-for-tender"),
                              _EUROJUST, body_code="eurojust", item_type="tender",
                              source_kind="eurojust_procurement", title_substr="/procurement/",
                              ref_field="tender-reference", deadline_field="end-date", status="Open")
    low = parse_field_cards(_fetch_or_wall(_EUROJUST + "/about-us/procurement/low-value-contracts"),
                            _EUROJUST, body_code="eurojust", item_type="tender",
                            source_kind="eurojust_procurement", title_substr="/procurement/",
                            ref_field="tender-reference", deadline_field="end-date",
                            status="Low-value contract")
    seen = {i.public_url for i in items}
    merged = items + [i for i in low if i.public_url not in seen]
    # keep only real tenders (those carrying a tender reference, not nav links)
    real = [i for i in merged if i.guid and not i.guid.startswith("http")]
    return _from_item_pages(real, fetch_bodies=fetch_bodies)

# --- ETF — field-cards with linked short-title + deadline in body --------- #
_ETF = "https://www.etf.europa.eu"


def ingest_etf_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return with_portal_notices("etf", lambda: _etf_own(fetch_bodies))


def _etf_own(fetch_bodies: bool) -> list[Item]:
    # deadline_field="deadline" finds the field; the closing date also appears in
    # the card body ("Deadline ... DD/MM/YYYY"), which the window date-search picks up.
    return _from_item_pages(parse_field_cards(
        _fetch_or_wall(_ETF + "/en/about/procurement"), _ETF, body_code="etf", item_type="tender",
        source_kind="etf_procurement", title_substr="/en/about/procurement/",
        # No status word: the listing also shows closed tenders ("Tender status Closed" on their
        # pages), so "Open" for all of them was ours; the deadline decides (26 Oct 2026).
        ref_field="deadline", deadline_field="deadline", status=""), fetch_bodies=fetch_bodies)


# --- EUAA — Drupal Views positional table -------------------------------- #
_EUAA = "https://euaa.europa.eu"


def ingest_euaa_calls(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _from_item_pages(parse_positional_table(
        _fetch(_EUAA + "/about-us/procurement"), _EUAA,
        body_code="euaa", item_type="eoi_call",
        source_kind="euaa_procurement",
        title_col=1, ref_col=0, deadline_col=2, status="",   # the deadline decides, as for ETF
    ), fetch_bodies=fetch_bodies)


# --- EUDA — plain HTML table (no Drupal markers) -------------------------- #
_EUDA = "https://www.euda.europa.eu"


def ingest_euda_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return with_portal_notices("euda", lambda: _euda_own(fetch_bodies))


def _euda_own(fetch_bodies: bool) -> list[Item]:
    return _from_item_pages(parse_positional_table(
        _fetch_or_wall(_EUDA + "/about/procurement_en"), _EUDA,       # a 403 until 2 Nov parsed to nothing
        body_code="euda", item_type="tender", source_kind="euda_procurement",
        title_col=1, ref_col=0, deadline_col=3, status="",   # the deadline decides, as for ETF
    ), fetch_bodies=fetch_bodies)


# --- ENISA — Drupal Views with positional headers + <time datetime> ------- #
_ENISA = "https://www.enisa.europa.eu"


def _parse_enisa_table(html: str, base: str) -> list[Item]:
    """ENISA tbody rows: 5 cells per row. Title cell 0 (with anchor),
    reference cell 1, call-type cell 2, deadline cell 3 (<time datetime>),
    status cell 4."""
    now = datetime.now(timezone.utc)
    out: list[Item] = []
    body = re.search(r"<tbody.*?</tbody>", html, re.S)
    if not body:
        return out
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(0), re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) < 5:
            continue
        title_html, ref_html, type_html, deadline_html, status_html = cells[:5]
        am = re.search(r'href="([^"]+)"', title_html)
        if not am:
            continue
        title = _txt(title_html)
        if not title:
            continue
        url = am.group(1) if am.group(1).startswith("http") else base + am.group(1)
        reference = _txt(ref_html)
        call_type = _txt(type_html)
        dl = None
        dt_m = re.search(r'datetime="([^"]+)"', deadline_html)
        if dt_m:
            try:
                dl = datetime.fromisoformat(dt_m.group(1).replace("Z", "+00:00"))
            except ValueError:
                dl = None
        if dl is None:
            dm = _DATE.search(_txt(deadline_html))
            dl = _parse_date(dm.group(1)) if dm else None
        status_text = _txt(status_html).upper() or "OPEN"
        is_eoi = ("EXPRESSIONS OF INTEREST" in call_type.upper()
                  or "CEI" in (reference or "").upper())
        out.append(_build(
            body_code="enisa", item_type=("eoi_call" if is_eoi else "tender"),
            title=title, url=url, reference=reference, status=status_text,
            deadline=dl, now=now, source_kind="enisa_procurement",
        ))
    return out


# --------------------------------------------------------------------------- #
# ENISA — its procurement list and each procedure's page (API audit, 1 Oct 2026,
# "Walk · ENISA"). The old reader took page 0 of 26 (15 of 254 procedures), stored the
# deadline as document_date and filled no field. The list carries reference, call
# type, deadline (a true UTC instant) and ENISA's status; the page adds the
# description, budget, procedure type, downloads and the Funding & Tenders link. The
# page has no publication date: it is the linked notice's (ECHA's rule), read from
# the portal by ENISA's buyer id; procedures with no notice stay undated.
# --------------------------------------------------------------------------- #
_ENISA_LIST = _ENISA + "/working-with-us/procurement"
_ENISA_FT_BUYER_ID = "47352382"
_ENISA_FRESH_PAGES = 1
_ENISA_LIVE = {"open", "in progress"}
_ENISA_PAUSE = 0.5
_ENISA_CACHE: dict = {}


def _enisa_get(url: str) -> str:
    return _paced_get(url, site="enisa", pause=_ENISA_PAUSE, backoff=_ECDC_BACKOFF)


def _enisa_rows(page: str) -> list[dict]:
    rows = []
    body = re.search(r"<tbody.*?</tbody>", page, re.S)
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(0) if body else "", re.S):
        def cell(label: str) -> str:
            m = re.search(rf'data-label={re.escape(label)}>(.*?)</td>', tr, re.S)
            return m.group(1) if m else ""
        tm = re.search(r'href="([^"]+)"[^>]*>(.*?)</a>', cell("TITLE"), re.S)
        if not tm:
            continue
        href = _html.unescape(tm.group(1))
        dm = re.search(r'datetime="([^"]+)"', cell("DEADLINE"))
        deadline = None
        if dm:
            try:
                deadline = datetime.fromisoformat(dm.group(1).replace("Z", "+00:00"))
            except ValueError:
                deadline = None
        rows.append({"url": href if href.startswith("http") else _ENISA + href, "title": _txt(tm.group(2)),
                     "reference": _txt(cell("REF. CODE")), "call_type": _txt(cell("CALL TYPE")),
                     "deadline": deadline, "status_raw": _txt(cell("STATUS"))})
    return rows


def _enisa_detail(page: str) -> dict:
    out: dict = {"blocks": [], "facts": {}, "files": [], "portal": []}
    # the procedure's own text sits in "publication-content"; other body fields are menus
    body = re.search(r'publication-content[^"]*">\s*<div[^>]*field--name-body[^>]*>(.*?)</div>', page, re.S)
    for tag, inner in re.findall(r"<(h[2-4]|p|li)\b[^>]*>(.*?)</\1>", body.group(1) if body else "", re.S):
        text = _txt(inner)
        if text:
            out["blocks"].append(("h" if tag.startswith("h") else tag, text))
    for label, value in re.findall(r'<span class="label-detail">(.*?)</span>\s*(.*?)</li>', page, re.S):
        out["facts"][_txt(label).rstrip(":")] = _txt(value)
    dl = re.search(r'publication-detail download">.*?</h2>(.*?)(?:</ul>|<h2)', page, re.S)
    for href, inner in re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', dl.group(1) if dl else "", re.S):
        href = _html.unescape(href)
        if "privacy" in href.lower() and "statement" in href.lower():
            continue                      # the generic procurement privacy statement
        if re.search(r"\.(pdf|docx?|xlsx?|zip|odt)$", href, re.I):
            out["files"].append({"url": href if href.startswith("http") else _ENISA + href,
                                 "title": _txt(inner)})
    for notice in re.findall(r"tender-details/([0-9a-f-]{36}(?:-[A-Z]+)?)", page):
        if notice not in out["portal"]:
            out["portal"].append(notice)
    return out


def _enisa_status(raw: str, call_type: str, deadline: datetime | None, now: datetime) -> str:
    if raw.strip().lower() == "open":
        if "pre information" in call_type.lower():
            return "forthcoming"
        return "open" if deadline is None or deadline >= now else "closed"
    return "closed"           # in progress, completed, cancelled, unfruitful


def _enisa_item(row: dict, detail: dict | None, published: datetime | None, now: datetime) -> Item:
    is_call = "expression" in row["call_type"].lower()
    deadline = row["deadline"]
    status = _enisa_status(row["status_raw"], row["call_type"], deadline, now)
    ref = row["reference"] or None
    item = Item(
        body_code="enisa", item_type="eoi_call" if is_call else "tender", title=clean(row["title"])[:120],
        public_url=row["url"], creation_date=now, source_kind="enisa_procurement", guid=ref or row["url"],
        summary=clean(" · ".join(b for b in [ref or "", row["call_type"], row["status_raw"],
                                               deadline.date().isoformat() if deadline else ""] if b)),
        extras={"tender_reference": ref, "status": status, "deadline": deadline})
    if detail is None:
        return item
    facts = [("Reference", ref or ""), ("Procedure type", detail["facts"].get("Procedure type") or row["call_type"]),
             ("Status on ENISA's site", row["status_raw"]),
             ("Published", published.date().isoformat() if published else ""),
             ("Deadline", detail["facts"].get("Deadline") or (deadline.date().isoformat() if deadline else ""))]
    facts = [(k, v) for k, v in facts if v]
    links = [f"https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/opportunities/tender-details/{p}"
             for p in detail["portal"]]
    related = row.get("related") or []
    item.body_txt = clean("\n".join([row["title"], *(t for _k, t in detail["blocks"]),
                                     *(f"{k}: {v}" for k, v in facts), *links,
                                     *(f"Related page: {r['title']} {r['url']}" for r in related)]))
    item.body_html = clean(
        f"<h1>{_html.escape(row['title'])}</h1>" + _efsa_blocks_html(detail["blocks"])
        + "<dl>" + "".join(f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>" for k, v in facts) + "</dl>"
        + ("<ul>" + "".join(f'<li><a href="{_html.escape(u)}">{_html.escape(u)}</a></li>' for u in links)
           + "</ul>" if links else "")
        + ("<h2>Related pages</h2><ul>" + "".join(
            f'<li><a href="{_html.escape(r["url"])}">{_html.escape(r["title"])}</a></li>' for r in related)
           + "</ul>" if related else ""))
    item.document_date = published if published and (deadline is None or published <= deadline) else None
    return item


def _enisa_one_row_per_reference(rows: list[dict]) -> list[dict]:
    """P.16.11.TCD sits on its page and on a leftover "_old" copy: one row, the live page."""
    by_ref: dict = {}
    for r in rows:
        by_ref.setdefault(r["reference"] or r["url"], []).append(r)
    far = datetime.min.replace(tzinfo=timezone.utc)
    out = []
    for group in by_ref.values():
        group.sort(key=lambda r: (not r["url"].lower().endswith("_old"), r["deadline"] or far))
        main = group[-1]
        main["related"] = [{"title": r["title"], "url": r["url"]} for r in group[:-1]]
        out.append(main)
    return out


def _enisa_ref_keys(ref: str) -> set:
    """ENISA writes two codes in one reference, "ENISA F-EDO-23-T18 (ENISA/2023/OP/0010)",
    and the portal's callIdentifier holds either one, sometimes with a trailing full stop
    ("ENISA D-COD-16-T05."). Each code, normalised, is a key."""
    ref = ref or ""
    parts = [ref, re.sub(r"\([^)]*\)", "", ref), *re.findall(r"\(([^)]+)\)", ref)]
    return {re.sub(r"[^A-Z0-9]", "", re.sub(r"^ENISA", "", p.strip().upper())) for p in parts if p.strip()} - {""}


def _enisa_notices() -> tuple[dict, dict]:
    """The portal's notices of ENISA: publication date by notice id, and notice ids by
    every key of their ENISA reference (the contract notice first)."""
    by_id, by_key = {}, {}
    for res in _ft_buyer_results("enisa", _ENISA_FT_BUYER_ID):
        md = res.get("metadata") or {}
        ident = (md.get("identifier") or [None])[0]
        start = _parse_iso_sedia((md.get("startDate") or [None])[0])
        if not ident or ident in by_id:
            continue
        by_id[ident] = start
        for k in _enisa_ref_keys((md.get("callIdentifier") or [""])[0]):
            ids = by_key.setdefault(k, [])
            ids.insert(0, ident) if ident.endswith("-CN") else ids.append(ident)
    return by_id, by_key


def _enisa_linked_notices(reference: str, portal_links: list, by_key: dict) -> list:
    """The notices of one procedure: those its page links, else those its reference names."""
    if portal_links:
        return list(portal_links)
    out = []
    for k in _enisa_ref_keys(reference):
        for ident in by_key.get(k, []):
            if ident not in out:
                out.append(ident)
    return out


def _enisa_all(*, fetch_bodies: bool = True) -> list[Item]:
    import os
    import time
    full = os.environ.get("ENISA_FULL_DETAILS") == "1"
    key = (fetch_bodies, full)
    hit = _ENISA_CACHE.get(key)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    now = datetime.now(timezone.utc)
    rows, page = [], 0
    while page < 80:
        got = _enisa_rows(_enisa_get(f"{_ENISA_LIST}?page={page}"))
        if not got:
            break
        rows += [dict(r, page=page) for r in got]
        page += 1
    if not rows:
        raise RuntimeError("ENISA procurement list parsed to zero rows")
    seen, unique = set(), []
    for r in rows:
        if r["url"] not in seen:
            seen.add(r["url"])
            unique.append(r)
    rows = _enisa_one_row_per_reference(unique)
    by_id, by_key = _enisa_notices() if fetch_bodies else ({}, {})
    items = []
    for r in rows:
        detail = None
        if fetch_bodies and (full or r["page"] < _ENISA_FRESH_PAGES or r["status_raw"].lower() in _ENISA_LIVE):
            try:
                detail = _enisa_detail(_enisa_get(r["url"]))
            except requests.RequestException as exc:
                print(f"    [WARN] enisa detail {r['reference'] or r['url'][-50:]}: {type(exc).__name__}", flush=True)
        published = None
        if detail is not None:
            notices = _enisa_linked_notices(r["reference"], detail["portal"], by_key)
            dates = [by_id[n] for n in notices if by_id.get(n)]
            published = min(dates) if dates else None
        items.append(_enisa_item(r, detail, published, now))
    _ENISA_CACHE[key] = (time.time(), items)
    return items


def ingest_enisa_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return [i for i in _enisa_all(fetch_bodies=fetch_bodies) if i.item_type == "tender"]


def ingest_enisa_calls(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return [i for i in _enisa_all(fetch_bodies=fetch_bodies) if i.item_type == "eoi_call"]


# --- ERA — bespoke listing-item cards ------------------------------------- #
_ERA = "https://www.era.europa.eu"


def _parse_era_articles(html: str, base: str) -> list[Item]:
    """ERA <article class="listing-item ..."> cards. Title in a
    <span class="title"> inside <a class="standalone">. Opening/closing date
    is the first <time datetime>. Status badge text-bg-success ("Open").
    The card does not expose a procurement reference, so the URL slug becomes
    the guid (same pattern as the existing ETF parser for low-value cards)."""
    now = datetime.now(timezone.utc)
    out: list[Item] = []
    article_re = re.compile(
        r'<article[^>]*class="[^"]*listing-item[^"]*"[^>]*>(.*?)</article>', re.S)
    for body in article_re.findall(html):
        am = re.search(
            r'<a[^>]+href="(/procurement/[^"]+)"[^>]*>\s*<span class="title">(.*?)</span>',
            body, re.S)
        if not am:
            am = re.search(r'<a[^>]+href="(/procurement/[^"]+)"[^>]*>(.*?)</a>',
                           body, re.S)
        if not am:
            continue
        title = _txt(am.group(2))
        if not title:
            continue
        url = base + am.group(1)
        st_m = re.search(r'badge[^"]*text-bg-success[^"]*"[^>]*>\s*(\w[\w\s-]+?)\s*<',
                         body)
        status = _txt(st_m.group(1)) if st_m else "Open"
        dt_m = re.search(r'<time[^>]+datetime="([^"]+)"', body)
        dl = None
        if dt_m:
            try:
                dl = datetime.fromisoformat(dt_m.group(1).replace("Z", "+00:00"))
            except ValueError:
                dl = None
        reference = am.group(1).rsplit("/", 1)[-1]
        out.append(_build(
            body_code="era", item_type="tender", title=title, url=url,
            reference=reference, status=status, deadline=dl, now=now,
            source_kind="era_procurement", published_reference=False,
        ))
    return out


def ingest_era_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _from_item_pages(_parse_era_articles(
        _fetch(_ERA + "/agency/procurement_en?f%5B0%5D=era_procurement_status%3Aopen"),
        _ERA,
    ), fetch_bodies=fetch_bodies)


# --- ECDC — ct-procurement article cards, paginated ?page=N --------------- #
# API audit, 30 Sep 2026 ("Walk · ECDC"): the reader took pages 0-3 only (29 of 174
# procedures), looked for a status ECDC never prints (0 rows had one), stored the
# deadline as document_date and composed a 3-line body. ECDC prints no status and no
# visible publication date, but every page carries <meta property="article:published_time">.
# Victor's decisions, 30 Sep: read every page; status derived from the deadline (open
# while ahead); document_date = article:published_time, fallback "Page last updated",
# else NULL; all three kinds (ex-ante publicity, call for tender, call for proposal)
# stay under tender, with the kind in the body. Same fields as Cedefop (Item.extras).
#
# ECDC sits behind CloudFront, which answers 429 after about 60 quick requests with
# Retry-After: 0 (30 Sep 2026). Every ECDC request goes through _ecdc_get: a pause
# between requests and a growing back-off on 429.
_ECDC = "https://www.ecdc.europa.eu"
_ECDC_LISTING = _ECDC + "/en/about-ecdc/procurement-and-grants"
_ECDC_MAX_PAGES = 80         # 35 pages on 30 Sep 2026; a stop, not an expectation
_ECDC_FRESH_PAGES = 2        # re-read these pages' detail pages every run
_ECDC_CACHE: dict = {}
_ECDC_CACHE_TTL = 1800
_ECDC_PAUSE = 2.0                        # seconds between ECDC requests
_ECDC_BACKOFF = (15, 45, 90, 180, 300)   # seconds to wait after each successive 429
# 27 Jul 2017 is the day ECDC migrated its site: article:published_time on 27 procedures
# that closed in 2016-2017 (30 Sep 2026). Never a publication date (API audit, 16 Oct).
_ECDC_MIGRATION_STAMP = date(2017, 7, 27)
_ECDC_FT_BUYER_ID = "47352438"   # ECDC on the Funding & Tenders portal (read 16 Oct 2026)
_paced_last: dict = {}


def _paced_get(url: str, *, site: str, pause: float, backoff: tuple) -> str:
    """GET for a site that answers 429 to a burst (ECDC behind CloudFront, EIGE's nginx):
    paced per site, retrying 429 with a growing back-off, failing loudly otherwise."""
    import time
    for wait in (*backoff, None):
        gap = pause - (time.monotonic() - _paced_last.get(site, 0.0))
        if gap > 0:
            time.sleep(gap)
        r = requests.get(url, headers=_HEADERS, timeout=40)
        _paced_last[site] = time.monotonic()
        if r.status_code != 429:
            r.raise_for_status()
            return r.text
        if wait is None:
            r.raise_for_status()
        print(f"    [INFO] {site} 429, waiting {wait}s: {url[-60:]}", flush=True)
        time.sleep(wait)
    raise RuntimeError("unreachable")


def _ecdc_get(url: str) -> str:
    return _paced_get(url, site="ecdc", pause=_ECDC_PAUSE, backoff=_ECDC_BACKOFF)


def _ecdc_meta(block: str, label: str) -> str:
    m = re.search(rf'>{label}\s*:?\s*</span>(.*?)</div>', block, re.S)
    return _txt(m.group(1)) if m else ""


def _ecdc_deadline(block: str) -> datetime | None:
    m = re.search(r'>Deadline[^<]*</span>.*?datetime="([^"]+)"', block, re.S)
    if not m:
        return None
    try:
        return datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
    except ValueError:
        return None


def _ecdc_cards(html: str) -> list[dict]:
    """One dict per <article class="ct-procurement"> card on a listing page."""
    rows = []
    for body in re.findall(
            r'<article[^>]*class="[^"]*ct-procurement[^"]*"[^>]*>(.*?)</article>', html, re.S):
        am = re.search(r'<a[^>]+href="([^"]+)"[^>]*hreflang="en"[^>]*>(.*?)</a>', body, re.S)
        if not am or not _txt(am.group(2)):
            continue
        href = _html.unescape(am.group(1))
        rows.append({
            "title": _txt(am.group(2)),
            "url": href if href.startswith("http") else _ECDC + href,
            "reference": _ecdc_meta(body, r"Ref\."),
            "kind": _ecdc_meta(body, "Media type"),
            "deadline": _ecdc_deadline(body),
        })
    return rows


def _iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _ecdc_detail(url: str) -> dict:
    """Read one procedure page: publication date (metadata), description, links.

    The procedure's own content runs from its <h1> to the end of its <article>;
    "Page last updated" appears on some older pages only, so it cannot bound it."""
    page = _ecdc_get(url.split("#")[0])
    pub = re.search(r'property="article:published_time"\s+content="([^"]+)"', page)
    upd = re.search(r'Page last updated.*?datetime="([^"]+)"', page, re.S)
    m = re.search(r"<h1.*?</h1>(.*?)(?:Page last updated|</article>)", page, re.S)
    region = m.group(1) if m else ""
    # Description: the paragraphs after the meta list (the meta items are <div>s).
    after_meta = region.split("</ul>", 1)[-1]
    paras = [p for p in (_txt(x) for x in re.findall(r"<p[^>]*>(.*?)</p>", after_meta, re.S)) if p]
    # Unescaped: an href holds "&amp;" where the address has "&", and 3 bodies carried
    # Funding & Tenders links with "&amp;" in them (API audit, 16 Oct 2026).
    links = sorted(set(u for u in (_html.unescape(h) for h in re.findall(r'href="(https?://[^"]+)"', after_meta))
                       if "ecdc.europa.eu" not in u))
    return {"description": paras, "links": links,
            "published": _iso(pub.group(1) if pub else None),
            "updated": _iso(upd.group(1) if upd else None)}


def _ecdc_documents(page: str) -> list[dict]:
    """The files an ECDC procedure page offers for download (API audit, 16 Oct 2026:
    141 of 174 procedures are ex-ante publicity notices whose text is a PDF). Markup:
        <p class="fw-medium mb-0">Ex_ante_Publicity_NP_7913_final.pdf</p>
        <small class="text-muted">English (253.54 KB - PDF)</small> ...
        <a ... href="/sites/default/files/...pdf">Download</a>
    One entry per Download link; the size and language come from the <small> line."""
    m = re.search(r"<h1.*?</h1>(.*?)</article>", page, re.S)
    region = m.group(1) if m else page
    docs, seen = [], set()
    for am in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>(?:(?!</a>).)*?Download\s*</a>', region, re.S):
        url = _html.unescape(am.group(1))
        if url.startswith("/"):
            url = _ECDC + url
        if url in seen:
            continue
        seen.add(url)
        before = region[max(0, am.start() - 1500):am.start()]
        tm = re.findall(r'<p class="fw-medium[^"]*">(.*?)</p>', before, re.S)
        sm = re.findall(r'<small[^>]*>\s*([^<]+?)\s*</small>', before, re.S)
        name = unquote(url.rsplit("/", 1)[-1])
        title = _txt(tm[-1]) if tm else name
        meta = sm[-1] if sm else ""
        size = None
        km = re.search(r"([\d.]+)\s*(KB|MB|B)\b", meta)
        if km:
            size = int(float(km.group(1)) * {"B": 1, "KB": 1024, "MB": 1024 * 1024}[km.group(2)])
        lm = re.match(r"\s*([A-Za-z]+)\s*\(", meta)
        lang = {"english": "en", "french": "fr", "german": "de", "spanish": "es", "italian": "it",
                "swedish": "sv"}.get(lm.group(1).lower()) if lm else None
        fm = re.search(r"\.([A-Za-z0-9]{2,5})$", name)
        docs.append({"title": title or name, "file_url": url, "file_name": name,
                     "file_format": fm.group(1).lower() if fm else None, "file_size": size,
                     "language": lang, "document_date": None})
    return docs


def _ecdc_item(row: dict, detail: dict | None, now: datetime) -> Item:
    deadline = row["deadline"]
    status = "open" if deadline is not None and deadline >= now else "closed"
    item = Item(
        body_code="ecdc", item_type="tender", title=clean(row["title"])[:120],
        public_url=row["url"],
        summary=clean(" · ".join(b for b in [row["reference"], row["kind"],
                                               deadline.date().isoformat() if deadline else ""] if b)),
        creation_date=now, source_kind="ecdc_procurement",
        guid=row["reference"] or row["url"],
        extras={"tender_reference": row["reference"] or None, "status": status,
                "deadline": deadline},
    )
    if detail is None:
        # Not re-read this run: no date and no body, so the stored values stand.
        return item
    # A notice cannot be published after its own deadline. 27 ECDC pages carry
    # article:published_time 2017-07-27, the day ECDC's site was migrated, on
    # procedures that closed in 2016-2017 (dry run 30 Sep 2026). Such a date is the
    # page's re-creation, not the notice's publication: try the fallback, else NULL.
    # The body's "Published" line states the same vetted date, never the rejected one
    # (API audit, 16 Oct 2026: 28 bodies said "Published: 2017-07-27" under a null date).
    # The migration day itself is never a publication date, even where a deadline
    # happens to fall after it (1 of the 28 on 16 Oct): the Cedefop rule, 27/11/2009.
    def _plausible(d: datetime | None) -> datetime | None:
        if d is None or d.date() == _ECDC_MIGRATION_STAMP:
            return None
        return d if deadline is None or d <= deadline else None
    published = _plausible(detail["published"]) or _plausible(detail["updated"])
    facts = [("Reference", row["reference"]), ("Procurement type", row["kind"]),
             ("Published", published.date().isoformat() if published else ""),
             ("Deadline", deadline.strftime("%Y-%m-%d %H:%M UTC") if deadline else ""),
             ("Page last updated", detail["updated"].date().isoformat() if detail["updated"] else "")]
    facts = [(k, v) for k, v in facts if v]
    desc, links = detail["description"], detail["links"]
    item.body_txt = clean("\n".join([row["title"], *desc, *(f"{k}: {v}" for k, v in facts), *links]))
    item.body_html = clean(
        f"<h1>{_html.escape(row['title'])}</h1>"
        + "".join(f"<p>{_html.escape(p)}</p>" for p in desc)
        + "<dl>" + "".join(f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>" for k, v in facts)
        + "</dl>"
        + ("<ul>" + "".join(f'<li><a href="{_html.escape(u)}">{_html.escape(u)}</a></li>' for u in links)
           + "</ul>" if links else ""))
    item.document_date = published
    return item


def ingest_ecdc_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return with_portal_notices("ecdc", lambda: _ecdc_own(fetch_bodies))


def _ecdc_own(fetch_bodies: bool) -> list[Item]:
    """Every listing page (stop at the first empty one), plus detail pages for the
    first pages and every procedure whose deadline is still ahead. The whole archive
    is read once with ECDC_FULL_DETAILS=1."""
    import os
    import time
    full = os.environ.get("ECDC_FULL_DETAILS") == "1"
    key = (fetch_bodies, full)
    hit = _ECDC_CACHE.get(key)
    if hit and time.time() - hit[0] < _ECDC_CACHE_TTL:
        return hit[1]
    now = datetime.now(timezone.utc)
    items: list[Item] = []
    seen: set = set()
    for page in range(_ECDC_MAX_PAGES):
        url = _ECDC_LISTING + (f"?page={page}" if page else "")
        rows = _ecdc_cards(_ecdc_get(url))
        if not rows:
            break
        for row in rows:
            ident = row["reference"] or row["url"]
            if ident in seen:
                continue
            seen.add(ident)
            want = fetch_bodies and (full or page < _ECDC_FRESH_PAGES
                                     or (row["deadline"] is not None and row["deadline"] >= now))
            detail = None
            if want:
                try:
                    detail = _ecdc_detail(row["url"])
                except requests.RequestException as exc:
                    print(f"    [WARN] ecdc detail {row['reference']}: {exc}", flush=True)
            items.append(_ecdc_item(row, detail, now))
    if not items:
        raise RuntimeError("ECDC procurement listing parsed to zero rows")
    _ECDC_CACHE[key] = (time.time(), items)
    return items


# --- ECHA — current and closed calls, each procedure's own page ------------ #
# API audit, 30 Sep 2026 ("Walk · ECHA"): the reader took the current page only (4 of
# 113 procedures), pointed every row at the listing page (#reference), wrote "Open" on
# every body, stored the deadline as document_date, dropped rows without a reference
# and launched the browser twice. ECHA publishes no publication date. Victor's
# decisions, 30 Sep: read the closed-calls page too; status open only for the current
# page with the deadline ahead, closed otherwise; document_date = the publication date
# of the linked Funding & Tenders notice (SEDIA startDate), else NULL; calls for
# interest are eoi_call, everything else tender, with the procedure type in the body.
# ECHA answers plain HTTP with 403 everywhere; one browser session serves the run.
_ECHA = "https://echa.europa.eu"
_ECHA_PROCUREMENT_URL = _ECHA + "/about-us/business-opportunities"
_ECHA_CLOSED_URL = _ECHA_PROCUREMENT_URL + "/closed-calls"
_ECHA_CACHE: dict = {}
_ECHA_CACHE_TTL = 1800
_FT_NOTICE = re.compile(
    r"funding-tenders/opportunities/portal/screen/opportunities/tender-details/"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-(?:CN|PIN|CAN))")


def _echa_rows(html: str, *, current: bool) -> list[dict]:
    """Rows of the business-opportunities table: title+link, (reference), Type, Deadline."""
    m = re.search(r"<table.*?</table>", html, re.S)
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(0) if m else "", re.S):
        am = re.search(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', tr, re.S)
        if not am:
            continue
        cells = [_txt(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        first = cells[0] if cells else ""
        rm = re.search(r"\(([^()]+)\)\s*$", first)
        dm = _DATE.search(cells[2]) if len(cells) > 2 else None
        href = _html.unescape(am.group(1))
        rows.append({
            "title": _txt(am.group(2)),
            "url": href if href.startswith("http") else _ECHA + href,
            "reference": rm.group(1).strip() if rm else "",
            "kind": cells[1] if len(cells) > 1 else "",
            "deadline": _parse_date(dm.group(1)) if dm else None,
            "current": current,
        })
    return rows


def _echa_detail(html: str) -> dict:
    m = re.search(r'<div class="single-procurement">(.*?)(?:<form |<footer)', html, re.S)
    block = m.group(1) if m else ""
    paras = [p for p in (_txt(x) for x in re.findall(r"<p[^>]*>(.*?)</p>", block, re.S)) if p]
    links = sorted(set(u for u in (_html.unescape(x) for x in re.findall(r'href="(https?://[^"]+)"', block))
                       if "echa.europa.eu" not in u))
    notices = list(dict.fromkeys(_FT_NOTICE.findall(block)))
    return {"description": paras, "links": links, "notices": notices,
            "documents": _echa_documents(block)}


_GENERIC_LINK_TEXT = {"here", "click here", "link", "this link", "download", "pdf", "[pdf]"}


def _echa_documents(block: str) -> list[dict]:
    """Files linked from a procedure's text (Liferay document library):
      /documents/10162/<folder>/<file name>/<uuid>?t=<cache-buster>
      /documents/d/guest/<name>                       (no extension: the bytes decide)
    The link text is the title. ECHA shows no date next to a file, so none is stored.
    The ?t= cache-buster is dropped: the same file must keep one address."""
    docs, seen = [], set()
    for href, inner in re.findall(r'<a\b[^>]*href="([^"]*?/documents/[^"]+)"[^>]*>(.*?)</a>', block, re.S):
        url = _html.unescape(href).split("?", 1)[0].split("#", 1)[0]
        if url.startswith("/"):
            url = _ECHA + url
        if not url.startswith(_ECHA + "/documents/") or url in seen:
            continue
        seen.add(url)
        parts = [p for p in url.split("/") if p]
        # /documents/10162/<folder>/<name>/<uuid>: the name is the segment before the uuid
        name = unquote(parts[-2] if re.fullmatch(r"[0-9a-f-]{36}", parts[-1]) else parts[-1])
        fm = re.search(r"\.([A-Za-z0-9]{2,5})$", name)
        title = _txt(inner)
        if title.lower().strip(" .:") in _GENERIC_LINK_TEXT:
            title = name                      # "click here" says nothing about the file
        # ECHA names its files "<name>_en.pdf": 589 of 625 carried the suffix and none a
        # language (API audit, 16 Oct 2026). Only an EU language code counts.
        lm = re.search(r"_([a-z]{2})\.[A-Za-z0-9]{2,5}$", name.lower())
        lang = lm.group(1) if lm and lm.group(1) in _EU_LANGS else None
        docs.append({"title": title or name, "file_url": url, "file_name": name,
                     "file_format": fm.group(1).lower() if fm else None,
                     "file_size": None, "language": lang, "document_date": None})
    return docs


_EU_LANGS = {"bg", "cs", "da", "de", "el", "en", "es", "et", "fi", "fr", "ga", "hr", "hu", "it",
             "lt", "lv", "mt", "nl", "pl", "pt", "ro", "sk", "sl", "sv"}


_SEDIA_SEARCH = "https://api.tech.ec.europa.eu/search-api/prod/rest/search?apiKey=SEDIA&text={text}&pageNumber=1&pageSize=5"


def _ft_notice_date(identifier: str) -> datetime | None:
    """Publication date (SEDIA startDate) of one Funding & Tenders notice, by its exact id."""
    from urllib.parse import quote as _q
    try:
        r = requests.post(_SEDIA_SEARCH.format(text=_q(f'"{identifier}"')),
                          files={"languages": (None, '["en"]', "application/json")},
                          headers=_HEADERS, timeout=40)
        r.raise_for_status()
        results = r.json().get("results") or []
    except (requests.RequestException, ValueError) as exc:
        print(f"    [WARN] F&T notice {identifier}: {exc}", flush=True)
        return None
    for res in results:
        md = res.get("metadata") or {}
        if (md.get("identifier") or [None])[0] == identifier:
            start = (md.get("startDate") or [None])[0]
            return _parse_iso_sedia(start)
    return None


def _parse_iso_sedia(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


_TED_NOTICE_NUMBER = re.compile(r"TED:NOTICE:(\d+-\d{4})|ted\.europa\.eu/[^\s\"']*?/(\d+-\d{4})\b")
_TED_DATE_CACHE: dict[str, datetime | None] = {}


def _ted_notice_numbers(links: list[str]) -> list[str]:
    """The TED publication numbers (NNNNNN-YYYY) the links name, in order, once each."""
    out: list[str] = []
    for u in links:
        for a, b in _TED_NOTICE_NUMBER.findall(u):
            n = a or b
            if n not in out:
                out.append(n)
    return out


def _ted_publication_dates(numbers: list[str]) -> dict[str, datetime]:
    """Publication date of each TED notice, from TED's search API, 50 numbers a call.
    TED's index starts in 2017 (no 2016 number answered, 16 Oct 2026); an older number
    simply gets no date. Cached per run.
    API audit, 16 Oct 2026 (ECHA): 79 of 97 undated procedures cite a TED notice."""
    todo = [n for n in dict.fromkeys(numbers) if n not in _TED_DATE_CACHE]
    for i in range(0, len(todo), 50):
        batch = todo[i:i + 50]
        r = requests.post(_TED_API, json={
            "query": "publication-number IN (" + " ".join(batch) + ")",
            "fields": ["publication-number", "publication-date"], "limit": len(batch)},
            headers=_HEADERS, timeout=60)
        r.raise_for_status()
        found = {}
        for n in r.json().get("notices") or []:
            num, raw = n.get("publication-number"), str(n.get("publication-date") or "")[:10]
            d = _parse_date(raw)
            if num and d:
                found[num] = d
        for n in batch:
            _TED_DATE_CACHE[n] = found.get(n)
    return {n: _TED_DATE_CACHE[n] for n in numbers if _TED_DATE_CACHE.get(n)}


def _ted_published(links: list[str], deadline: datetime | None) -> tuple[str | None, datetime | None]:
    """The earliest TED notice the links cite that was published on or before the
    deadline (the contract notice; corrigenda and awards come later), with its date."""
    dates = _ted_publication_dates(_ted_notice_numbers(links))
    ok = [(d, n) for n, d in dates.items() if deadline is None or d <= deadline]
    if not ok:
        return None, None
    d, n = min(ok)
    return n, d


def _echa_item(row: dict, detail: dict | None, now: datetime) -> Item:
    deadline = row["deadline"]
    status = "open" if row["current"] and (deadline is None or deadline >= now) else "closed"
    ref = row["reference"]
    is_call = "interest" in row["kind"].lower() or "/CEI/" in ref.upper()
    # A market consultation prepares a procedure and is published under THAT procedure's
    # reference (7 pairs in ECHA's archive, 30 Sep 2026). The reference identifies the
    # procedure, so only the procedure carries it; the consultation names it in its body.
    # Victor, 30 Sep: identity by procedure page, the unique reference rule stays.
    consultation = _echa_is_consultation(row)
    item = Item(
        body_code="echa", item_type="eoi_call" if is_call else "tender",
        title=clean(row["title"])[:120], public_url=row["url"],
        summary=clean(" · ".join(b for b in [ref, row["kind"],
                                               deadline.date().isoformat() if deadline else ""] if b)),
        creation_date=now, source_kind="echa_procurement",
        guid=row["url"] if consultation else (ref or row["url"]),
        extras={"tender_reference": None if consultation else (ref or None),
                "status": status, "deadline": deadline},
    )
    if detail is None:
        return item
    notice = next((n for n in detail["notices"] if n.endswith("-CN")), None) or \
        next(iter(detail["notices"]), None)
    published = _ft_notice_date(notice) if notice else None
    # ECHA publishes no date of its own. Without a portal notice, the TED notice the
    # page links (its OJ S publication) dates the procedure: 79 of 97 undated procedures
    # cited one, 39 of them from 2017 on, which TED still indexes (API audit, 16 Oct 2026).
    ted_notice, ted_published = (None, None)
    if published is None:
        try:
            ted_notice, ted_published = _ted_published(detail["links"], deadline)
        except requests.RequestException as exc:
            print(f"    [WARN] echa TED lookup {ref}: {exc}", flush=True)
        published = ted_published
    facts = [("Prepares procedure" if consultation else "Reference", ref),
             ("Procedure type", row["kind"]),
             ("Status on ECHA's site", "current call" if row["current"] else "closed call"),
             ("Funding & Tenders notice", notice or ""),
             ("TED notice", ted_notice or ""),
             ("Notice published", published.date().isoformat() if published else ""),
             ("Deadline", deadline.date().isoformat() if deadline else "")]
    facts = [(k, v) for k, v in facts if v]
    desc, links = detail["description"], detail["links"]
    docs = detail.get("documents") or []
    item.body_txt = clean("\n".join([row["title"], *desc, *(f"{k}: {v}" for k, v in facts), *links,
                                     *_documents_txt(docs)]))
    item.body_html = clean(
        f"<h1>{_html.escape(row['title'])}</h1>"
        + "".join(f"<p>{_html.escape(p)}</p>" for p in desc)
        + "<dl>" + "".join(f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>" for k, v in facts)
        + "</dl>"
        + ("<ul>" + "".join(f'<li><a href="{_html.escape(u)}">{_html.escape(u)}</a></li>' for u in links)
           + "</ul>" if links else "")
        + _documents_html(docs))
    # A notice cannot be published after its own deadline (see the ECDC note).
    item.document_date = published if published and (deadline is None or published <= deadline) else None
    return item


def _echa_is_consultation(row: dict) -> bool:
    return "consultation" in row["kind"].lower()


def _echa_same_procedure_key(row: dict):
    """ECHA sometimes lists ONE procedure on two pages (same reference, title and
    deadline; ECHA/2021/46 and ECHA/2018/398 on 30 Sep 2026)."""
    if not row["reference"] or _echa_is_consultation(row):
        return None
    return (row["reference"], re.sub(r"\W+", " ", row["title"].lower()).strip(), row["deadline"])


def _echa_merge_double_listings(items: list[Item], rows: list[dict]) -> list[Item]:
    """Keep one row per procedure listed twice: the page with the longer text; the
    other page's address goes in its body."""
    groups: dict = {}
    for it, row in zip(items, rows):
        k = _echa_same_procedure_key(row)
        if k:
            groups.setdefault(k, []).append(it)
    drop: set = set()
    for members in groups.values():
        if len(members) < 2:
            continue
        keep = max(members, key=lambda it: (len(it.body_txt or ""), it.public_url))
        others = [m.public_url for m in members if m is not keep]
        drop.update(others)
        if keep.body_txt:
            keep.body_txt = clean(keep.body_txt + "\n" + "\n".join(f"Also listed at: {u}" for u in others))
            keep.body_html = clean((keep.body_html or "") + "<ul>" + "".join(
                f'<li>Also listed at: <a href="{_html.escape(u)}">{_html.escape(u)}</a></li>' for u in others)
                + "</ul>")
    return [it for it in items if it.public_url not in drop]


def _echa_page(url: str) -> str:
    """One ECHA page under Brubru's own name; a refusal or a challenge page raises SourceBlocked."""
    r = requests.get(url, headers={"User-Agent": BOT_UA}, timeout=40)
    raise_if_blocked("procurement page", r.status_code, r.text)
    if "Azure WAF" in r.text[:4000]:
        raise SourceBlocked(f"procurement page: HTTP {r.status_code} with a JavaScript challenge")
    return r.text


def _echa_all(*, fetch_bodies: bool = True) -> list[Item]:
    """Current and closed calls; detail pages for every current call each run, and for the closed
    archive once, with ECHA_FULL_DETAILS=1. Read plainly under our own name: ECHA's firewall asks a
    browser to solve a JavaScript challenge, and we do not pass challenges (D12, 27 Dec 2026), so a
    refusal is a wall (SourceBlocked) and the run reads the portal's notices only, degraded."""
    import os
    import time
    full = os.environ.get("ECHA_FULL_DETAILS") == "1"
    key = (fetch_bodies, full)
    hit = _ECHA_CACHE.get(key)
    if hit and time.time() - hit[0] < _ECHA_CACHE_TTL:
        return hit[1]
    now = datetime.now(timezone.utc)
    items: list[Item] = []
    seen: set = set()
    rows = (_echa_rows(_echa_page(_ECHA_PROCUREMENT_URL), current=True)
            + _echa_rows(_echa_page(_ECHA_CLOSED_URL), current=False))
    if not rows:
        raise RuntimeError("ECHA business-opportunities pages parsed to zero rows")
    unique_rows = []
    for r in rows:                  # a call moving to the closed page mid-run
        if r["url"] not in seen:
            seen.add(r["url"])
            unique_rows.append(r)
    rows = unique_rows
    proc_keys = [_echa_same_procedure_key(r) for r in rows]
    doubled = {k for k in proc_keys if k and proc_keys.count(k) > 1}
    for row, proc_key in zip(rows, proc_keys):
        detail = None
        # Pages of a procedure listed twice are read every run, so the choice of
        # which page to keep (the longer text) is the same every day.
        if fetch_bodies and (row["current"] or full or proc_key in doubled):
            try:
                time.sleep(1)
                detail = _echa_detail(_echa_page(row["url"]))
            except Exception as exc:  # noqa: BLE001 - one page must not stop the run
                print(f"    [WARN] echa detail {row['url'][-60:]}: {type(exc).__name__}", flush=True)
        items.append(_echa_item(row, detail, now))
    items = _echa_merge_double_listings(items, rows)
    _ECHA_CACHE[key] = (time.time(), items)
    return items


def ingest_echa_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return with_portal_notices("echa", lambda: [i for i in _echa_all(fetch_bodies=fetch_bodies)
                                                  if i.item_type == "tender"], item_type="tender", split_eoi=True)


def ingest_echa_calls(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return with_portal_notices("echa", lambda: [i for i in _echa_all(fetch_bodies=fetch_bodies)
                                                  if i.item_type == "eoi_call"], item_type="eoi_call", split_eoi=True)


# --- EIGE — defensive empty-listing handler ------------------------------- #
_EIGE = "https://eige.europa.eu"


# --------------------------------------------------------------------------- #
# EIGE — its own procurement register (API audit, 1 Oct 2026, "Walk · EIGE").
#
# The old reader parsed only the open-procedures page, as a Views table EIGE does not
# use, and stored nothing, ever: /eige-tenders read an empty table while every run
# reported success. EIGE publishes a complete register: open procedures, the closed
# archive (266 procedures, 2010-2026, teaser cards with type, reference and closing
# date) and a page per procedure (published date, closing date with time, the full
# description, the Funding & Tenders link). Calls for tender and ex-ante publicity
# notices are tenders; calls for expression of interest, with the standing External
# Experts' Database call, are eoi_call. Closing dates are true UTC instants
# ("2026-09-16T20:59:59Z" = 23:59 Europe/Vilnius).
# --------------------------------------------------------------------------- #
_EIGE_OPEN = _EIGE + "/about/procurement"
_EIGE_CLOSED = _EIGE + "/about/procurement/closed-procedures"
_EIGE_EXPERTS = _EIGE + "/about/procurement/external-experts-database"
_EIGE_FRESH_PAGES = 1
_EIGE_CACHE: dict = {}
_EIGE_CACHE_TTL = 1800
_EIGE_PAUSE = 1.0     # EIGE's nginx answers 429 to an unpaced run (1 Oct 2026)


def _eige_get(url: str) -> str:
    return _paced_get(url, site="eige", pause=_EIGE_PAUSE, backoff=_ECDC_BACKOFF)


def _eige_iso(value: str) -> datetime | None:
    try:
        return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _eige_cards(page: str) -> list[dict]:
    rows = []
    for art in re.findall(r'<article class="node node--type-procurement[^"]*">(.*?)</article>', page, re.S):
        tm = re.search(r'teaser-title">\s*<a href="([^"]+)"[^>]*>(.*?)</a>', art, re.S)
        if not tm:
            continue
        typ = re.search(r'field--name-field-procurement-type.*?<dd>\s*(.*?)\s*</dd>', art, re.S)
        ref = re.search(r'field--name-field-ref-number.*?<dd>\s*(.*?)\s*</dd>', art, re.S)
        cl = re.search(r'field--name-field-closing-date.*?datetime="([^"]+)"', art, re.S)
        href = _html.unescape(tm.group(1))
        rows.append({"url": href if href.startswith("http") else _EIGE + href,
                     "title": _txt(tm.group(2)), "type": _txt(typ.group(1)) if typ else "",
                     "reference": _txt(ref.group(1)) if ref else "",
                     "closing": _eige_iso(cl.group(1)) if cl else None})
    return rows


def _eige_detail(page: str) -> dict:
    out: dict = {"published": None, "closing": None, "blocks": [], "portal": [], "files": []}
    pm = re.search(r'field--name-field-publication-date.*?datetime="([^"]+)"', page, re.S)
    cm = re.search(r'field--name-field-closing-date.*?datetime="([^"]+)"', page, re.S)
    out["published"] = _eige_iso(pm.group(1)) if pm else None
    out["closing"] = _eige_iso(cm.group(1)) if cm else None
    node = re.search(r'node--view-mode-full">(.*?)(?:</article>|<div class="region region-content-bottom|<footer)',
                     page, re.S)
    body = node.group(1) if node else ""
    for tag, inner in re.findall(r"<(h[2-4]|p|li)\b[^>]*>(.*?)</\1>", body, re.S):
        text = _txt(inner)
        if text and "receive alerts of new procurement" not in text.lower():
            out["blocks"].append(("h" if tag.startswith("h") else tag, text))
    for href, inner in re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
        href = _html.unescape(href)
        pm2 = re.search(r"tender-details/([0-9a-f-]{36}(?:-[A-Z]+)?)", href)
        if pm2 and pm2.group(1) not in out["portal"]:
            out["portal"].append(pm2.group(1))
        if re.search(r"/sites/default/files/.*\.(pdf|docx?|xlsx?|zip|odt)$", href, re.I):
            url = href if href.startswith("http") else _EIGE + href
            if url not in [f["url"] for f in out["files"]]:
                out["files"].append({"url": url, "title": _txt(inner)})
    return out


def _eige_item(row: dict, detail: dict | None, now: datetime) -> Item:
    is_call = "expression of interest" in (row["type"] or "").lower()
    deadline = (detail or {}).get("closing") or row["closing"]
    status = "open" if deadline is None or deadline >= now else "closed"
    if row.get("standing"):
        status = "open"
    ref = row["reference"] or None
    item = Item(
        body_code="eige", item_type="eoi_call" if is_call else "tender", title=clean(row["title"])[:120],
        public_url=row["url"], creation_date=now, source_kind="eige_procurement", guid=ref or row["url"],
        summary=clean(" · ".join(b for b in [ref or "", row["type"], status,
                                               deadline.date().isoformat() if deadline else ""] if b)),
        extras={"tender_reference": ref, "status": status, "deadline": deadline})
    if detail is None:
        return item
    published = detail["published"]
    facts = [("Reference", ref or ""), ("Type", row["type"]),
             ("Published", published.date().isoformat() if published else ""),
             ("Closing date", deadline.strftime("%Y-%m-%d %H:%M UTC") if deadline else "")]
    facts = [(k, v) for k, v in facts if v]
    links = [f"https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/opportunities/tender-details/{p}"
             for p in detail["portal"]]
    related = row.get("related") or []
    item.body_txt = clean("\n".join([row["title"], *(t for _k, t in detail["blocks"]),
                                     *(f"{k}: {v}" for k, v in facts), *links,
                                     *(f"Related notice: {r['title']} {r['url']}" for r in related)]))
    item.body_html = clean(
        f"<h1>{_html.escape(row['title'])}</h1>" + _efsa_blocks_html(detail["blocks"])
        + "<dl>" + "".join(f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>" for k, v in facts) + "</dl>"
        + ("<ul>" + "".join(f'<li><a href="{_html.escape(u)}">{_html.escape(u)}</a></li>' for u in links)
           + "</ul>" if links else "")
        + ("<h2>Related notices</h2><ul>" + "".join(
            f'<li><a href="{_html.escape(r["url"])}">{_html.escape(r["title"])}</a></li>' for r in related)
           + "</ul>" if related else ""))
    item.document_date = published if published and (deadline is None or published <= deadline) else None
    return item


def _eige_one_row_per_reference(rows: list[dict]) -> list[dict]:
    """A procedure can sit on two pages under one reference: a call and its site-visit
    or prior-information notice, or a re-publication (4 references, 1 Oct 2026). One
    row per reference: the page with the latest closing date, the other linked in its
    body (the ECHA rule)."""
    by_ref: dict = {}
    for r in rows:
        by_ref.setdefault(r["reference"] or r["url"], []).append(r)
    far = datetime.min.replace(tzinfo=timezone.utc)
    out = []
    for group in by_ref.values():
        group.sort(key=lambda r: (r["closing"] or far, r["url"]))
        main = group[-1]
        main["related"] = [{"title": r["title"], "url": r["url"]} for r in group[:-1]]
        out.append(main)
    return out


def _eige_all(*, fetch_bodies: bool = True) -> list[Item]:
    import os
    import time
    full = os.environ.get("EIGE_FULL_DETAILS") == "1"
    key = (fetch_bodies, full)
    hit = _EIGE_CACHE.get(key)
    if hit and time.time() - hit[0] < _EIGE_CACHE_TTL:
        return hit[1]
    now = datetime.now(timezone.utc)
    open_page = _eige_get(_EIGE_OPEN)
    rows = [dict(r, page=0, live=True) for r in _eige_cards(open_page)]
    first = _eige_get(_EIGE_CLOSED)
    tm = re.search(r"(\d+)\s*</[^>]+>\s*items\s*/", first) or re.search(r"(\d+)\s*items\s*/", first)
    advertised = int(tm.group(1)) if tm else None
    page, html_page = 0, first
    while html_page:
        cards = _eige_cards(html_page)
        if not cards:
            break
        rows += [dict(r, page=page, live=False) for r in cards]
        page += 1
        if page > 60:
            break
        html_page = _eige_get(f"{_EIGE_CLOSED}?page={page}")
    closed_read = sum(1 for r in rows if not r["live"])
    if not closed_read:
        raise RuntimeError("EIGE closed-procedures archive parsed to zero rows")
    if advertised and closed_read < advertised:
        raise RuntimeError(f"EIGE archive: read {closed_read} of {advertised} advertised procedures")
    seen, unique = set(), []
    for r in rows:
        if r["url"] not in seen:
            seen.add(r["url"])
            unique.append(r)
    rows = _eige_one_row_per_reference(unique)
    rows.append({"url": _EIGE_EXPERTS, "title": "External Experts' Database: call for expression of interest",
                 "type": "Call for expression of interest", "reference": "", "closing": None,
                 "page": 0, "live": True, "standing": True})
    items = []
    for r in rows:
        detail = None
        if fetch_bodies and (full or r["live"] or r["page"] < _EIGE_FRESH_PAGES):
            try:
                detail = _eige_experts_detail(_eige_get(r["url"])) if r.get("standing") else _eige_detail(_eige_get(r["url"]))
            except requests.RequestException as exc:
                print(f"    [WARN] eige detail {r['reference'] or r['url'][-50:]}: {type(exc).__name__}", flush=True)
        items.append(_eige_item(r, detail, now))
    _EIGE_CACHE[key] = (time.time(), items)
    return items


def _eige_experts_detail(page: str) -> dict:
    """The standing experts call is a plain page: its text and files, no dates."""
    out = {"published": None, "closing": None, "blocks": [], "portal": [], "files": []}
    node = re.search(r'node--type-page node--view-mode-full"?[^>]*>(.*?)(?:</article>|<footer)', page, re.S)
    body = node.group(1) if node else ""
    for tag, inner in re.findall(r"<(h[2-4]|p|li)\b[^>]*>(.*?)</\1>", body, re.S):
        text = _txt(inner)
        if text and "receive alerts of new procurement" not in text.lower():
            out["blocks"].append(("h" if tag.startswith("h") else tag, text))
    for href, inner in re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
        href = _html.unescape(href)
        if re.search(r"\.(pdf|docx?|xlsx?|zip|odt)$", href, re.I):
            url = href if href.startswith("http") else _EIGE + href
            if url not in [f["url"] for f in out["files"]]:
                out["files"].append({"url": url, "title": _txt(inner)})
    return out


def ingest_eige_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return with_portal_notices("eige", lambda: [i for i in _eige_all(fetch_bodies=fetch_bodies)
                                                  if i.item_type == "tender"], item_type="tender", split_eoi=True)


def ingest_eige_calls(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return with_portal_notices("eige", lambda: [i for i in _eige_all(fetch_bodies=fetch_bodies)
                                                  if i.item_type == "eoi_call"], item_type="eoi_call", split_eoi=True)


# --- FRA — Playwright (Anubis WAF) + defensive empty handling ------------- #
_FRA = "https://fra.europa.eu"


def ingest_fra_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    """FRA's notices on the Funding & Tenders portal, calls for expression of interest
    included (FRA has no calls endpoint). Its own Ongoing Procedures page sits behind a bot
    challenge and said "There are no open procedures at the present time" while the portal
    held two open FRA tenders (20 Oct 2026); /fra-tenders had never served a row."""
    items = _ft_agency("fra")
    for it in items:
        it.item_type = "tender"
    return items


# --- EEA — F&T-only for open calls; stub returning [] --------------------- #
_EEA = "https://www.eea.europa.eu"


# EEA. API audit, 30 Sep 2026 ("Walk · EEA"): this was a stub returning [], so
# /eea-tenders had never held a row, while the Funding & Tenders portal holds 212 EEA
# notices (2015-2026) under EEA's buyer id, the id EEA's own procurement page links.
# Victor's decisions, 30 Sep: read EEA's notices from SEDIA by that buyer id, in the
# shared procurement shape; add EEA's own calls for interest (published on its Plone
# site, whose pages have a JSON form at /++api++/), the kind in the body.
_EEA_FT_BUYER_ID = "47352390"
# slug -> where the page is now (the EEA moved both under /work-with-us before 27 Dec 2026, and the
# old JSON address answers with HTML). The stored public_url keeps the old address, which redirects,
# so an item keeps its id.
_EEA_CALLS = {"remunerated-scientific-experts": "work-with-us/procurement-and-grants/remunerated-scientific-experts",
              "topic-centres-call-for-interest": "work-with-us/topic-centres-call-for-interest"}
_SEDIA_STATUS = {"forthcoming": "forthcoming", "open": "open", "closed": "closed"}


def _sedia_helpers():
    """The Funding & Tenders reader lives in scripts/ingest_funding_sedia.py; reuse its
    request and normaliser rather than a second copy of either."""
    try:
        from scripts import ingest_funding_sedia as sedia
    except ImportError:  # run from backend/scripts (sync_economy's own directory)
        import ingest_funding_sedia as sedia
    return sedia


_FT_KIND_BY_SUFFIX = {"CN": "call for tender", "EXA": "ex-ante publicity",
                      "PIN": "prior information notice", "CAN": "contract award notice"}


def _ft_buyer_results(body_code: str, buyer_id: str) -> list[dict]:
    """Every raw SEDIA result of one EU buyer (cftPartyLegalEntityId), all pages."""
    sedia = _sedia_helpers()
    query = {"bool": {"must": [{"terms": {"type": ["0"]}},
                               {"terms": {"cftPartyLegalEntityId": [buyer_id]}}]}}
    results, page = [], 1
    while True:
        # A TOTAL order, or paging repeats some notices and skips others: unsorted,
        # SEDIA returned 212 results holding 210 distinct notices (30 Sep 2026).
        data = sedia.fetch_sedia_page(page, page_size=100, query=query,
                                      sort={"field": "identifier", "order": "ASC"})
        if "results" not in (data or {}):
            # A failed page is not the end of the list: until 27 Dec 2026 it read as one, so a
            # buyer's list could arrive cut short, or "no notices" for a buyer that has hundreds.
            raise RuntimeError(f"SEDIA page {page} for {body_code} (buyer {buyer_id}) could not be read")
        batch = data["results"] or []
        results += batch
        if len(batch) < 100:
            break
        page += 1
    if not results:
        raise RuntimeError(f"SEDIA returned no {body_code} notices for buyer id {buyer_id}")
    return results


# Each document has its own address on the portal (the Documents tab links it; plain
# HTTP, 30 Sep 2026). Notices migrated from the old eTendering site keep their files
# under docs/etender/{cftId}/ (file names "{cftId}_{docId}_..."); newer ones under
# docs/{notice id}/. The "download all" archive exists for new notices only (404 on
# etender ones), so files are read one by one.
_FT_DOCS = "https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/opportunities/tender-details/docs"


# New notices label a file "EN", etender ones "ENG": one language, one spelling (ISO 639-1).
_LANG3 = {"bul": "bg", "ces": "cs", "cze": "cs", "dan": "da", "deu": "de", "ger": "de", "ell": "el",
          "gre": "el", "eng": "en", "spa": "es", "est": "et", "fin": "fi", "fra": "fr", "fre": "fr",
          "gle": "ga", "hrv": "hr", "hun": "hu", "ita": "it", "lit": "lt", "lav": "lv", "mlt": "mt",
          "nld": "nl", "dut": "nl", "pol": "pl", "por": "pt", "ron": "ro", "rum": "ro", "slk": "sk",
          "slo": "sk", "slv": "sl", "swe": "sv"}


def _lang2(code: str) -> str:
    return _LANG3.get(code, code)


def _ft_notice_documents(result: dict) -> list[dict]:
    """The notice's documents from SEDIA's cftDocuments: title, type, language and
    publication date of each current, non-obsolete file (the ZIP holds the files)."""
    md = result.get("metadata") or {}
    ident = (md.get("identifier") or [None])[0]
    raw = (md.get("cftDocuments") or [None])[0]
    if not ident or not raw:
        return []
    try:
        entries = json.loads(raw).get("cftDocuments") or []
    except (ValueError, AttributeError):
        return []
    cft_id = (md.get("cftId") or [None])[0]
    docs, seen = [], set()
    for e in sorted(entries, key=lambda e: e.get("sortKey") or ""):
        if e.get("obsolete"):
            continue
        refs = e.get("hermesDocumentReferences") or []
        ref = next((r for r in refs if r.get("isCurrentVersion") == "Y"), refs[-1] if refs else None)
        name = (ref or {}).get("documentFileName")
        if not name or name in seen:
            continue
        seen.add(name)
        fm = re.search(r"\.([A-Za-z0-9]{2,5})$", name)
        pub = _parse_iso_sedia((ref or {}).get("publicationDate"))
        folder = (f"etender/{cft_id}" if cft_id and name.startswith(f"{cft_id}_")
                  else quote(ident, safe=""))
        docs.append({"title": clean(e.get("documentTitle") or e.get("documentType") or name),
                     "document_type": e.get("documentType"),
                     "file_url": f"{_FT_DOCS}/{folder}/{quote(name, safe='')}", "file_name": name,
                     "file_format": fm.group(1).lower() if fm else None, "file_size": None,
                     "language": _lang2((e.get("languageCode") or "").lower()) or None,
                     "document_date": pub.date() if pub else None})
    return docs


# The portal's procedure-type code for a call for expression of interest (EMA's expert
# calls carry it; no call for tender does).
_FT_EOI_PROCEDURE = "47396202"


def _ft_buyer_notices(*, body_code: str, buyer_id: str, source_kind: str, now: datetime,
                      split_eoi: bool = False) -> list[Item]:
    """Every Funding & Tenders notice of one EU buyer (SEDIA cftPartyLegalEntityId), in the
    shared procurement shape. One reader for every agency that publishes on the portal
    (Victor, 30 Sep 2026: EEA and EFSA first)."""
    return _ft_notice_items(_ft_buyer_results(body_code, buyer_id), body_code=body_code,
                            source_kind=source_kind, now=now, split_eoi=split_eoi)


def _ft_notice_items(results: list[dict], *, body_code: str, source_kind: str, now: datetime,
                     split_eoi: bool = False) -> list[Item]:
    sedia = _sedia_helpers()
    items, seen = [], set()
    for res in results:
        row = sedia.normalise_row(res)
        if not row or not row.get("topic_id") or row["topic_id"] in seen:
            continue
        seen.add(row["topic_id"])
        deadline = _iso(str(row["deadline"])) if row.get("deadline") else None
        published = _iso(str(row["published_at"])) if row.get("published_at") else None
        # The portal reader's `unknown` (nothing dates the notice, 29 Oct 2026) is "not stated"
        # here, as in services/funding/agency_status.py; any other word it does not know is closed.
        raw = (row.get("status") or "").lower()
        status = None if raw == "unknown" else _SEDIA_STATUS.get(raw, "closed")
        if status == "open" and deadline is not None and deadline < now:
            status = "closed"
        kind = _FT_KIND_BY_SUFFIX.get(row["topic_id"].rsplit("-", 1)[-1], "call for tender")
        md = res.get("metadata") or {}
        # The buyer's own reference (EMA/2026/OP/0015): in the body and summary so q finds it.
        call_ref = clean((md.get("callIdentifier") or [""])[0] or "")
        is_eoi = split_eoi and _FT_EOI_PROCEDURE in (md.get("procedureType") or [])
        if is_eoi:
            kind = "call for expression of interest"
        facts = [("Notice", row["topic_id"]), ("Buyer's reference", call_ref), ("Procedure type", kind),
                 ("Contract type", row.get("contract_type") or ""),
                 ("Published", published.date().isoformat() if published else ""),
                 ("Deadline", deadline.strftime("%Y-%m-%d %H:%M UTC") if deadline else ""),
                 ("Status on the portal", status)]
        facts = [(k, v) for k, v in facts if v]
        desc = [p for p in re.split(r"\n{2,}", row.get("description") or "") if p.strip()]
        url = row.get("source_url") or ""
        docs = _ft_notice_documents(res)
        items.append(Item(
            body_code=body_code, item_type="eoi_call" if is_eoi else "tender",
            title=clean(row["title"])[:120], public_url=url,
            summary=clean(" · ".join(b for b in [row["topic_id"], call_ref, kind,
                                                   deadline.date().isoformat() if deadline else ""] if b)),
            body_txt=clean("\n".join([row["title"], *desc, *(f"{k}: {v}" for k, v in facts), url,
                                      *_documents_txt(docs)])),
            body_html=clean(f"<h1>{_html.escape(row['title'])}</h1>"
                            + "".join(f"<p>{_html.escape(p)}</p>" for p in desc)
                            + "<dl>" + "".join(f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>"
                                               for k, v in facts) + "</dl>"
                            + f'<p><a href="{_html.escape(url)}">{_html.escape(url)}</a></p>'
                            + _documents_html(docs)),
            document_date=published if published and (deadline is None or published <= deadline) else None,
            creation_date=now, source_kind=source_kind, guid=row["topic_id"],
            extras={"tender_reference": row["topic_id"], "status": status, "deadline": deadline},
        ))
    # A prior information notice announces a call; once the call's contract notice (same
    # id root, -CN) exists, the PIN is superseded and reads closed, whatever SEDIA's own
    # label (Victor, 30 Sep 2026; 37 EFSA procedures have both).
    roots_with_cn = {it.extras["tender_reference"][:-3] for it in items
                     if it.extras["tender_reference"].endswith("-CN")}
    for it in items:
        ref = it.extras["tender_reference"]
        if ref.endswith("-PIN") and ref[:-4] in roots_with_cn:
            it.extras["status"] = "closed"
    return items


def _eea_own_calls(now: datetime) -> list[Item]:
    """EEA's own calls for interest, read from its Plone JSON API."""
    items = []
    for sub, path in _EEA_CALLS.items():
        page = f"{_EEA}/en/about/procurement-and-grants/{sub}"
        r = requests.get(f"{_EEA}/++api++/en/about/{path}",
                         headers={**_HEADERS, "Accept": "application/json"}, timeout=40)
        r.raise_for_status()
        d = r.json()
        import json as _json
        text = _html.unescape(re.sub(r"\s+", " ", " ".join(
            re.findall(r'"text": "([^"]{3,})"', _json.dumps(d.get("blocks", {}), ensure_ascii=False)))))
        text = text.replace("\u00a0", " ").replace("\xa0", " ")
        dm = re.search(r"Deadline for [^:]{0,80}?:?\s*(\d{1,2}\s+[A-Z][a-z]+\s+\d{4})", text)
        deadline = _parse_date(dm.group(1)) if dm else None
        published = _iso(d.get("effective"))
        status = "open" if deadline is not None and deadline >= now else "closed"
        title = clean(d.get("title") or sub)
        desc = [x for x in [d.get("description") or "", text[:4000]] if x]
        facts = [("Procedure type", "call for expression of interest"),
                 ("Published", published.date().isoformat() if published else ""),
                 ("Deadline", deadline.date().isoformat() if deadline else "")]
        facts = [(k, v) for k, v in facts if v]
        items.append(Item(
            body_code="eea", item_type="tender", title=title[:120], public_url=page,
            summary=clean(" · ".join(b for b in ["call for expression of interest",
                                                   deadline.date().isoformat() if deadline else ""] if b)),
            body_txt=clean("\n".join([title, *desc, *(f"{k}: {v}" for k, v in facts)])),
            body_html=clean(f"<h1>{_html.escape(title)}</h1>"
                            + "".join(f"<p>{_html.escape(p)}</p>" for p in desc)
                            + "<dl>" + "".join(f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>"
                                               for k, v in facts) + "</dl>"),
            document_date=published, creation_date=now, source_kind="eea_interest_call",
            guid=page, extras={"tender_reference": None, "status": status, "deadline": deadline},
        ))
    return items


def ingest_eea_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    now = datetime.now(timezone.utc)
    portal = _ft_buyer_notices(body_code="eea", buyer_id=_EEA_FT_BUYER_ID,
                               source_kind="eea_ft_notice", now=now)
    try:
        own = _eea_own_calls(now)
    except (requests.RequestException, ValueError) as exc:
        # The EEA's two calls for interest are a few rows; a moved page must not take the
        # portal's hundreds of notices with it, as it did from 5 December 2026.
        note_partial_read(f"EEA's own calls for interest not read ({type(exc).__name__})")
        own = []
    return portal + own


# --- EU-OSHA — Drupal Views views-row + per-year archive ------------------ #
_EU_OSHA = "https://osha.europa.eu"
_EU_OSHA_TAB_STATUS = {
    "block_open_calls": "Open",
    "block_ongoing_calls": "Closed for submissions (ongoing)",
    "block_archived_calls": "Archived",
}


def _parse_eu_osha_views(html: str, base: str, body_code: str, item_type: str,
                        source_kind: str) -> list[Item]:
    """EU-OSHA procurement listing (revamp-row grid, JS-rendered). Each entry has
    an optional publication-date <time datetime> then views-field-title > h2 > a
    linking to a /procurement/call-tender/<slug> (or /call-expression-.../) detail
    page. Match the detail links directly (robust to the grid wrapper) and pair
    each with the nearest preceding <time> as its document date."""
    now = datetime.now(timezone.utc)
    out: list[Item] = []
    seen: set[str] = set()
    # The title sat in an <h2> until October 2026 and now sits in an <h4>: eleven runs parsed
    # nothing while six calls were held (scraper-health check, 15 Oct 2026).
    pat = re.compile(
        r'views-field-title[^>]*>\s*<h\d[^>]*>\s*<a[^>]+href="'
        r'(/en/about-eu-osha/procurement/call[^"]+)"[^>]*>(.*?)</a>', re.S)
    # The page lists calls in tabs, each its own view block: open, ongoing (submission
    # closed, under evaluation) and archived. Every call used to be stored "Open".
    blocks = [(b.start(), b.group(1)) for b in re.finditer(r'view-display-id-([a-z_0-9]+)', html)]
    for m in pat.finditer(html):
        href, title = m.group(1), _txt(m.group(2))
        if not title or href in seen:
            continue
        seen.add(href)
        block = next((name for start, name in reversed(blocks) if start < m.start()), "")
        status = _EU_OSHA_TAB_STATUS.get(block, "Open")
        pre = html[max(0, m.start() - 500):m.start()]
        # The <time> before each title is the call's publication date, not its deadline.
        times = re.findall(r'<time[^>]*datetime="([^"]+)"', pre)
        published = _parse_date(times[-1][:10]) if times else None
        out.append(_build(
            body_code=body_code, item_type=item_type, title=title, url=base + href,
            reference="", status=status, deadline=None, published=published, now=now,
            source_kind=source_kind,
        ))
    return out


def ingest_eu_osha_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    """EU-OSHA's tenders, from its notices on the Funding & Tenders portal (buyer 47352424).
    Its own pages, read through a browser past a WAF, listed 11 current procedures with bodies
    of 155-313 characters (20 Oct 2026); the portal holds 96, each with its description,
    facts and documents, as for EMA, EEA, EFSA and ENISA."""
    return [it for it in _ft_agency("eu_osha") if it.item_type == "tender"]


def ingest_eu_osha_calls(*, fetch_bodies: bool = True, **_) -> list[Item]:
    """EU-OSHA's calls for expression of interest, from its notices on the Funding & Tenders
    portal. Its own /calls-expression-interest page (behind a WAF, read through a browser)
    gave nothing until 20 Oct 2026 while the portal listed an open call for remunerated
    experts (procedure type 47396202)."""
    return [it for it in _ft_agency("eu_osha") if it.item_type == "eoi_call"]


# --- Eurofound — Playwright sub-page crawl -------------------------------- #
_EUROFOUND = "https://www.eurofound.europa.eu"


def ingest_eurofound_tenders(*, fetch_bodies: bool = True, **_) -> list[Item]:
    """Eurofound's notices on the Funding & Tenders portal. Its own /en/about/procurement page
    (rate-limited, read through a browser) was parsed with EU-OSHA's markup and gave nothing
    from August 2026 to 20 Oct; the portal holds every procedure the page links to."""
    return [it for it in _ft_agency("eurofound") if it.item_type == "tender"]


def ingest_eurofound_calls(*, fetch_bodies: bool = True, **_) -> list[Item]:
    """Eurofound's calls for expression of interest, from the same portal reading."""
    return [it for it in _ft_agency("eurofound") if it.item_type == "eoi_call"]


# --- EIB — procurement via TED API v3 ------------------------------------ #
# EIB does not publish its corporate procurement on its own site; everything
# goes through TED. Brubru's TED scraper currently ingests only member-state
# notices, so this scraper hits TED's public POST API directly and pulls EIB
# notices into economy_items(body_code='eib', item_type='tender').
_TED_API = "https://api.ted.europa.eu/v3/notices/search"


def _ted_text(field_value):
    """Multilingual TED field → English (or first available) string."""
    if not field_value:
        return ""
    if isinstance(field_value, str):
        return field_value
    if isinstance(field_value, dict):
        for lang in ("eng", "fre", "deu", "spa"):
            v = field_value.get(lang)
            if v:
                return v[0] if isinstance(v, list) else v
        for v in field_value.values():
            if v:
                return v[0] if isinstance(v, list) else v
    if isinstance(field_value, list) and field_value:
        return _ted_text(field_value[0])
    return ""


def _ted_search(query: str, limit: int = 200) -> list[dict]:
    """Generic TED API v3 search. Public POST endpoint, no auth."""
    import json as _json
    import urllib.request as _urllib_request
    from urllib.error import HTTPError
    payload = _json.dumps({
        "query": query,
        "fields": [
            "publication-number", "buyer-name", "notice-title",
            "publication-date", "deadline-receipt-request",
            "procedure-type", "links",
        ],
        "limit": limit,
        "page": 1,
    }).encode("utf-8")
    req = _urllib_request.Request(
        _TED_API, data=payload, method="POST",
        headers={"User-Agent": _UA, "Content-Type": "application/json",
                 "Accept": "application/json"},
    )
    try:
        body = _urllib_request.urlopen(req, timeout=30).read()
        return _json.loads(body).get("notices", [])
    except HTTPError:
        return []
    except Exception:
        return []


def _ted_to_item(n: dict, *, body_code: str, item_type: str, source_kind: str) -> Item | None:
    """Common TED notice → Item conversion. Returns None when essential
    fields are missing."""
    now = datetime.now(timezone.utc)
    pub_num = n.get("publication-number") or ""
    title = _ted_text(n.get("notice-title"))
    if not pub_num or not title:
        return None
    procedure = _ted_text(n.get("procedure-type"))
    dl_raw = n.get("deadline-receipt-request")
    dl_str = ""
    if isinstance(dl_raw, str):
        dl_str = dl_raw
    elif isinstance(dl_raw, dict):
        for v in dl_raw.values():
            if v:
                dl_str = v[0] if isinstance(v, list) else v
                break
    elif isinstance(dl_raw, list) and dl_raw:
        dl_str = dl_raw[0]
    deadline = None
    if dl_str:
        try:
            deadline = datetime.fromisoformat(dl_str.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            deadline = None
    ted_url = f"https://ted.europa.eu/en/notice/-/detail/{pub_num}"
    pub_raw = n.get("publication-date")
    pub_raw = pub_raw[0] if isinstance(pub_raw, list) and pub_raw else pub_raw
    published = _parse_date(str(pub_raw)[:10]) if isinstance(pub_raw, str) and pub_raw else None
    return _build(
        body_code=body_code, item_type=item_type, title=title, url=ted_url,
        reference=pub_num, status=procedure or "Open",
        deadline=deadline, now=now, source_kind=source_kind, published=published,
        published_reference=False,   # TED's notice number, not the body's own reference
    )


# --------------------------------------------------------------------------- #
# EIB — its own procurement register (API audit, 1 Oct 2026, "Walk · EIB").
#
# The old reader took TED notices whose deadline was still ahead (21 rows), stored
# the deadline as the publication date and filled none of the procurement fields.
# EIB publishes everything itself: a JSON list behind eib.org/en/about/procurement
# (1,170 items, 2003-2026) and a page per procedure with its whole Official Journal
# history. Served here: corporate calls (CFT-) and technical-assistance calls (AA-)
# as tenders; ESIF, RRF and other-mandate calls for expression of interest as
# eoi_call. Project procurement outside the EU is left out: EIB is not the buyer.
#
# Dates (read on 4 pages): the list's first date is the procedure's LATEST event
# (an award or modification notice), not its publication. The publication date is
# the contract notice's date in the history, or "Issue of CEOI"; the deadline is
# the history's deadline line, or the EoI submission deadline with its time.
# --------------------------------------------------------------------------- #
_EIB = "https://www.eib.org"
_EIB_LIST = _EIB + "/provider-eib/app/list/medias/procurements"
# list filter value -> (item_type, detail path)
_EIB_KINDS = {
    "call": ("tender", "/en/about/procurement/calls/all/{id}"),
    "call-technical-assistance": ("tender", "/en/about/procurement/calls-technical-assistance/all/{id}"),
    "esif": ("eoi_call", "/en/products/mandates-partnerships/shared-management-funds/eoi/all/{id}"),
    "rrf": ("eoi_call", "/en/products/mandates-partnerships/rrf/eoi/all/{id}"),
    "other-mandates": ("eoi_call", "/en/products/mandates-partnerships/other-mandates/eoi/all/{id}"),
}
_EIB_LIVE = {"on going", "en cours"}
_EIB_FRESH_DAYS = 60
_EIB_CACHE: dict = {}
_EIB_CACHE_TTL = 1800


def _eib_list(kind: str) -> list[dict]:
    """Every item of one kind. Paged by the advertised total, not by a short page: a
    page can come back one item short (30 Sep 2026, page 3 of the full list had 99)."""
    items, seen, page, total = [], set(), 0, None
    while total is None or page * 100 < total:
        r = requests.get(_EIB_LIST, params={
            "sortColumn": "configuration.contentStart", "sortDir": "asc", "pageNumber": page,
            "itemPerPage": 100, "pageable": "true", "language": "EN", "defaultLanguage": "EN",
            "orYearTo": "true", "orYearFrom": "true", "procurementStatus": "All",
            "_g_procurementInformations_type": kind, "or_g_procurementInformations_type": "true",
        }, headers=_HEADERS, timeout=60)
        r.raise_for_status()
        d = r.json()
        if not d.get("valid", True):
            raise RuntimeError(f"EIB procurement list ({kind}) answered: {d.get('message')}")
        total = int(d.get("totalItems") or 0)
        for x in d.get("data") or []:
            if x.get("id") not in seen:
                seen.add(x.get("id"))
                items.append(x)
        page += 1
        if page > 50:
            break
    if len(items) < total:
        print(f"    [WARN] eib {kind}: {len(items)} of {total} items served", flush=True)
    return items


def _eib_date(value: str) -> datetime | None:
    m = re.search(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", value or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=timezone.utc)
    except ValueError:
        return None


# extract_item_date carriers that name a PUBLICATION date in machine-readable form. Generic
# <time> elements and date-classed text are left out: on procurement pages they are often deadlines.
_PUBLICATION_CARRIERS = ("jsonld_datePublished", "og_published", "og_published_rev",
                         "published_label", "published_on_website_label")


def _eib_detail(page: str) -> dict:
    """One procedure page: description blocks, file links, the Official Journal history,
    the publication date and the deadline."""
    out: dict = {"blocks": [], "files": [], "history": [], "published": None, "deadline": None}
    head = re.search(r'id="procurement-header"(.*?)</section>', page, re.S)
    hist = re.search(r'id="procurement-history"(.*?)(?:</main>|GET OUR NEWSLETTER)', page, re.S)
    start = head.end() if head else 0
    end = hist.start() if hist else len(page)
    body = page[start:end]
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", body, re.S):
        cells = [c for c in (_txt(x) for x in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", tr, re.S)) if c]
        if cells:
            out["blocks"].append(("tr", " · ".join(cells)))
    body_no_tables = re.sub(r"<table\b.*?</table>", "", body, flags=re.S)
    for tag, inner in re.findall(r"<(h[2-4]|p|li)\b[^>]*>(.*?)</\1>", body_no_tables, re.S):
        text = _txt(inner)
        if text:
            out["blocks"].append(("h" if tag.startswith("h") else tag, text))
    for href in re.findall(r'href="\s*([^"]+?)\s*"', body):
        href = _html.unescape(href)
        if re.search(r"\.(pdf|docx?|xlsx?|zip|odt)(?:$|\?)", href, re.I) and href not in out["files"]:
            out["files"].append(href if href.startswith("http") else _EIB + href)
    # the EoI timing table: "Issue of CEOI · 10.12.2025", "Deadline for submission of EoI · 09.03.2026 · 18:00 CET"
    for kind, text in out["blocks"]:
        low = text.lower()
        if kind == "tr" and low.startswith("issue of") and out["published"] is None:
            out["published"] = _eib_date(text)
        if kind == "tr" and "deadline for submission" in low:
            out["deadline"] = _eib_wall_time(text) or _eib_date(text)
    for block in re.split(r'<div class="procurement-history-item[\s"]', hist.group(1) if hist else "")[1:]:
        km = re.search(r"<h3[^>]*>(.*?)</h3>", block, re.S)
        kind = _txt(km.group(1)) if km else ""
        for li in re.findall(r"<li\b[^>]*>(.*?)</li>", block, re.S):
            am = re.search(r'href="\s*([^"]+?)\s*"[^>]*>(.*?)</a>', li, re.S)
            if am and "NOTICE:-:" in am.group(1):
                continue          # an empty notice slot on old pages: "OJEU /S -"
            if am:
                dm = re.search(r"of\s+(\d{2}/\d{2}/\d{4})", _txt(li))
                lots = re.search(r"\(([^)]*Lot[^)]*)\)", _txt(li))
                out["history"].append({"kind": kind, "ojeu": _txt(am.group(2)).replace("OJEU ref.", "").strip(),
                                       "url": _html.unescape(am.group(1)).strip(),
                                       "date": _eib_date(dm.group(1)) if dm else None,
                                       "lots": lots.group(1) if lots else ""})
            elif "deadline" in _txt(li).lower() and out["deadline"] is None:
                out["deadline"] = _eib_date(_txt(li))
    if out["published"] is None:
        cn = [h["date"] for h in out["history"] if h["date"] and h["kind"].lower().startswith("contract notice")]
        out["published"] = min(cn) if cn else None
    if out["published"] is None:
        # Pages from 2003-2009 print the notice in their text: "Contract notice: ...
        # OJEU ref. 2005/S 111-109880 du 10.06.2005".
        after_cn = False
        for _kind, text in out["blocks"]:
            # the call's notice is labelled "Contract notice" or by its procedure type
            if re.match(r"(contract notice|open procedure|restricted procedure|negotiated procedure"
                        r"|competitive dialogue)\b", text, re.I):
                after_cn = True
            if after_cn:
                m = re.search(r"OJEU ref\.?\s*\d{4}\s*/\s*S\s*[\d-]+\s+(?:of|du)\s+(\d{1,2}[./]\d{1,2}[./]\d{4})", text)
                if m:
                    out["published"] = _eib_date(m.group(1))
                    break
    if out["published"] is None:
        # Calls for expression of interest print no "Issue of" row; their page carries
        # schema.org datePublished (eu4b-0001: 12 Dec 2023). 38 EIB calls had no date (20 Oct
        # 2026). Machine-readable publication tags only: a <time> on these pages may be a deadline.
        from services.scrapers.economy_common import extract_item_date
        dt, carrier = extract_item_date(page)
        if carrier in _PUBLICATION_CARRIERS:
            out["published"] = dt
    return out


def _eib_wall_time(text: str) -> datetime | None:
    """"09.03.2026 18:00 CET": Luxembourg wall time, converted to UTC."""
    from zoneinfo import ZoneInfo
    m = re.search(r"(\d{1,2})[./](\d{1,2})[./](\d{4})\D+(\d{1,2})[:.](\d{2})", text or "")
    if not m:
        return None
    try:
        wall = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), int(m.group(4)), int(m.group(5)))
    except ValueError:
        return None
    return wall.replace(tzinfo=ZoneInfo("Europe/Luxembourg")).astimezone(timezone.utc)


def _eib_status(raw: str, deadline: datetime | None, history: list[dict] | None, now: datetime) -> str:
    """The F&T vocabulary. "Open" only while the deadline is ahead; a live procedure
    with nothing but a forecast notice is forthcoming."""
    if raw.strip().lower() not in _EIB_LIVE:
        return "closed"
    if history and all("forecast" in h["kind"].lower() or "prior information" in h["kind"].lower()
                       for h in history):
        return "forthcoming"
    if deadline is not None and deadline < now:
        return "closed"
    return "open"


def _eib_item(kind: str, x: dict, detail: dict | None, now: datetime) -> Item:
    item_type, path = _EIB_KINDS[kind]
    info = (x.get("additionalInformation") or []) + [""] * 5
    raw_status, label, ref = info[0], info[1], info[2].strip()
    if not re.search(r"\d", ref) or len(ref) > 40:
        ref = ""          # ".", "HL-" or a title in the reference field: not a reference
    url = _EIB + path.format(id=x.get("url") or "")
    listed_deadline = _eib_date(info[4])
    deadline = (detail or {}).get("deadline") or listed_deadline
    status = _eib_status(raw_status, deadline, (detail or {}).get("history"), now)
    title = clean(x.get("title") or ref)
    item = Item(
        body_code="eib", item_type=item_type, title=title[:120], public_url=url,
        summary=clean(" · ".join(b for b in [ref, label, status,
                                               deadline.date().isoformat() if deadline else ""] if b)),
        creation_date=now, source_kind="eib_procurement", guid=ref or url,
        extras={"tender_reference": ref or None, "status": status, "deadline": deadline},
    )
    if detail is None:
        return item      # not re-read this run: the stored date and body stand
    published = detail["published"]
    facts = [("Reference", ref), ("Kind", label),
             ("Status on EIB's site", raw_status),
             ("Published", published.date().isoformat() if published else ""),
             ("Deadline", deadline.strftime("%Y-%m-%d %H:%M UTC") if deadline and (deadline.hour or deadline.minute)
              else (deadline.date().isoformat() if deadline else ""))]
    facts = [(k, v) for k, v in facts if v]
    hist = [f"{h['kind']}: OJEU {h['ojeu']}" + (f" of {h['date'].date().isoformat()}" if h['date'] else "")
            + (f" ({h['lots']})" if h['lots'] else "") + f" {h['url']}" for h in detail["history"]]
    item.body_txt = clean("\n".join([title, *(t for _k, t in detail["blocks"]),
                                     *(f"{k}: {v}" for k, v in facts), *hist, url]))
    item.body_html = clean(
        f"<h1>{_html.escape(title)}</h1>" + _efsa_blocks_html(
            [("p" if k == "tr" else k, t) for k, t in detail["blocks"]])
        + "<dl>" + "".join(f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>" for k, v in facts) + "</dl>"
        + ("<h2>Official Journal notices</h2><ul>" + "".join(
            f'<li>{_html.escape(h["kind"])}: <a href="{_html.escape(h["url"])}">OJEU {_html.escape(h["ojeu"])}</a>'
            + (f" of {h['date'].date().isoformat()}" if h["date"] else "")
            + (f" ({_html.escape(h['lots'])})" if h["lots"] else "") + "</li>" for h in detail["history"])
           + "</ul>" if detail["history"] else ""))
    # A procedure cannot be published after its own deadline (the ECDC rule).
    item.document_date = published if published and (deadline is None or published <= deadline) else None
    return item


def _eib_slug_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def _eib_one_reference_one_procedure(items: list[Item]) -> list[Item]:
    """EIB's register gives some references to two pages (read on their own pages,
    1 Oct 2026). Same title: one procedure republished ("aa-000998001-updated"), keep
    the newest page. Different titles: a data-entry slip (page hl-875 says HL-975, the
    reference of page hl-975); the reference stays only on the page whose address is
    that reference, and the other gets none rather than another procedure's."""
    groups: dict = {}
    for it in items:
        ref = it.extras.get("tender_reference")
        if ref:
            groups.setdefault((it.item_type, ref), []).append(it)
    drop = set()
    for (_t, ref), group in groups.items():
        if len(group) < 2:
            continue
        titles = {_title_key(it.title) for it in group}
        if len(titles) == 1:
            far = datetime.min.replace(tzinfo=timezone.utc)
            keep = max(group, key=lambda it: (it.document_date or far, it.extras.get("deadline") or far,
                                              len(it.public_url)))           # the newer page
            drop |= {id(it) for it in group if it is not keep}
            continue
        own = [it for it in group if _eib_slug_key(it.public_url.rsplit("/", 1)[-1]) == _eib_slug_key(ref)]
        far = datetime.min.replace(tzinfo=timezone.utc)
        holder = max(own, key=lambda it: (it.document_date or far, len(it.public_url))) if own else None
        for it in group:
            if it is not holder:      # never two rows with one reference, never a borrowed one
                it.extras["tender_reference"] = None
                it.guid = it.public_url
    return [it for it in items if id(it) not in drop]


def _eib_all(*, fetch_bodies: bool = True) -> list[Item]:
    import os
    import time
    full = os.environ.get("EIB_FULL_DETAILS") == "1"
    key = (fetch_bodies, full)
    hit = _EIB_CACHE.get(key)
    if hit and time.time() - hit[0] < _EIB_CACHE_TTL:
        return hit[1]
    now = datetime.now(timezone.utc)
    items: list[Item] = []
    for kind in _EIB_KINDS:
        for x in _eib_list(kind):
            info = (x.get("additionalInformation") or []) + [""] * 5
            latest = _eib_date(info[3])
            # Live procedures and anything with a recent event are re-read every run;
            # the archive is read once, by a run with EIB_FULL_DETAILS=1.
            want = fetch_bodies and (full or info[0].strip().lower() in _EIB_LIVE
                                     or (latest is not None and (now - latest).days <= _EIB_FRESH_DAYS))
            detail = None
            if want:
                try:
                    detail = _eib_detail(_get_ok(_EIB + _EIB_KINDS[kind][1].format(id=x.get("url") or "")))
                except requests.RequestException as exc:
                    print(f"    [WARN] eib detail {info[2]}: {type(exc).__name__}", flush=True)
            items.append(_eib_item(kind, x, detail, now))
    if not items:
        raise RuntimeError("EIB procurement list returned zero items")
    items = _eib_one_reference_one_procedure(items)
    items += _eib_ted_supplement(items, now)
    _EIB_CACHE[key] = (time.time(), items)
    return items


# TED supplement (Victor, 1 Oct 2026): EIB's register misses recent procedures (CFT-1847
# and CFT-1856 were open on TED and absent from it). Every EIB notice on TED is read;
# a procedure none of whose notices sits in a register page's history becomes its own
# row. Only notices where EIB is the SOLE buyer: an interinstitutional procedure led by
# another body (EC-COMM/2026/OP/0019, CURIA/2026/OP/0001) is not EIB's.
_EIB_TED_FIELDS = ["publication-number", "notice-title", "publication-date", "notice-type",
                   "form-type", "deadline-receipt-request", "deadline-receipt-tender-date-lot",
                   "internal-identifier-proc", "buyer-name"]


def _eib_ted_notices() -> list[dict]:
    """Every TED notice naming EIB as a buyer, in ITERATION mode (no page skips).
    Fails loudly: an error is not "no notices"."""
    out, token = [], None
    while True:
        body = {"query": 'buyer-name="European Investment Bank"', "fields": _EIB_TED_FIELDS,
                "limit": 250, "paginationMode": "ITERATION"}
        if token:
            body["iterationNextToken"] = token
        r = requests.post(_TED_API, json=body, headers=_HEADERS, timeout=60)
        r.raise_for_status()
        d = r.json()
        out += d.get("notices") or []
        token = d.get("iterationNextToken")
        if not token or not d.get("notices"):
            break
    total = d.get("totalNoticeCount")
    if total and len(out) < total:
        raise RuntimeError(f"TED returned {len(out)} of {total} EIB notices")
    return out


def _ted_first(value) -> str:
    if isinstance(value, list):
        return str(value[0]) if value else ""
    if isinstance(value, dict):
        for v in value.values():
            if v:
                return str(v[0] if isinstance(v, list) else v)
        return ""
    return str(value or "")


def _ted_day(value: str) -> datetime | None:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value or "")
    return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc) if m else None


def _eib_sole_buyer(n: dict) -> bool:
    """EIB alone: every language lists exactly one buyer. A joint procedure lists them all
    (EC-COMM/2026/OP/0019 names 18 bodies, EIB among them)."""
    names = n.get("buyer-name")
    if not isinstance(names, dict) or not names:
        return False
    return all(len(v if isinstance(v, list) else [v]) == 1 for v in names.values())


def _eib_ted_supplement(register: list[Item], now: datetime) -> list[Item]:
    known = set()
    for it in register:
        known.update(re.findall(r"NOTICE:(\d+-\d{4}):", it.body_txt or ""))
    register_titles = [k for k in (_title_key(it.title) for it in register) if len(k) >= 20]
    register_refs = {(it.extras.get("tender_reference") or "").lower() for it in register} - {""}
    groups: dict = {}
    for n in _eib_ted_notices():
        if not _eib_sole_buyer(n):
            continue
        pn = n.get("publication-number") or ""
        key = _ted_first(n.get("internal-identifier-proc")) or pn
        groups.setdefault(key, []).append(n)
    items = []
    for key, notices in groups.items():
        if any((n.get("publication-number") or "") in known for n in notices) \
                or key.lower() in register_refs:
            continue                      # the register has this procedure (by notice, or TED names it: CFT-1788)
        calls = [n for n in notices if (n.get("form-type") or "") in ("competition", "planning")]
        if not calls:
            continue                      # an award or change with no call: nothing to tender for
        calls.sort(key=lambda n: _ted_first(n.get("publication-date")))
        cn = next((n for n in calls if n.get("form-type") == "competition"), calls[0])
        pn = cn.get("publication-number") or ""
        title = clean(_ted_text(cn.get("notice-title")) or pn)
        # A register page can omit one of its notices (often the planning notice): a
        # TED title whose core matches a register title is the register's procedure.
        core = _title_key(re.split(r"\s[–-]\s|:\s", title)[-1].replace("EIB - ", ""))
        if len(core) >= 20 and any(core in k or k in core for k in register_titles):
            continue
        deadlines = [d for n in notices for d in (
            [_ted_day(x) for x in (n.get("deadline-receipt-tender-date-lot") or [])]
            + [_ted_day(_ted_first(n.get("deadline-receipt-request")))]) if d]
        deadline = max(deadlines) if deadlines else None
        competition = [n for n in calls if n.get("form-type") == "competition"]
        published = _ted_day(_ted_first(competition[0].get("publication-date"))) if competition else None
        latest = max((_ted_day(_ted_first(n.get("publication-date"))) for n in notices),
                     default=None, key=lambda d: d or datetime.min.replace(tzinfo=timezone.utc))
        if not competition:
            # a planning notice with no call after a year announces nothing still to come
            status = "forthcoming" if latest and (now - latest).days <= 365 else "closed"
        elif deadline is not None and deadline >= now:
            status = "open"
        else:
            status = "closed"
        ref = _ted_first(cn.get("internal-identifier-proc")) or None
        url = f"https://ted.europa.eu/en/notice/-/detail/{pn}"
        hist = sorted(notices, key=lambda n: _ted_first(n.get("publication-date")))
        lines = [f"{n.get('notice-type')}: TED {n.get('publication-number')} of "
                 f"{_ted_first(n.get('publication-date'))[:10]} https://ted.europa.eu/en/notice/-/detail/"
                 f"{n.get('publication-number')}" for n in hist]
        facts = [("Reference (TED procedure identifier)", ref or ""),
                 ("Published", published.date().isoformat() if published else ""),
                 ("Deadline", deadline.date().isoformat() if deadline else ""),
                 ("Source", "TED (not yet on EIB's procurement register)")]
        facts = [(k, v) for k, v in facts if v]
        item_type = "eoi_call" if "expression of interest" in title.lower() else "tender"
        items.append(Item(
            body_code="eib", item_type=item_type, title=title[:120], public_url=url,
            summary=clean(" · ".join(b for b in [status, deadline.date().isoformat() if deadline else ""] if b)),
            body_txt=clean("\n".join([title, *(f"{k}: {v}" for k, v in facts), *lines])),
            body_html=clean(f"<h1>{_html.escape(title)}</h1><dl>" + "".join(
                f"<dt>{_html.escape(k)}</dt><dd>{_html.escape(v)}</dd>" for k, v in facts) + "</dl><ul>"
                + "".join(f"<li>{_html.escape(l)}</li>" for l in lines) + "</ul>"),
            document_date=published if published and (deadline is None or published <= deadline) else None,
            creation_date=now, source_kind="eib_ted", guid=ref or pn,
            extras={"tender_reference": ref, "status": status, "deadline": deadline}))
    return items


def ingest_eib_procurement(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return [it for it in _eib_all(fetch_bodies=fetch_bodies) if it.item_type == "tender"]


def ingest_eib_calls(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return [it for it in _eib_all(fetch_bodies=fetch_bodies) if it.item_type == "eoi_call"]


# --- Move 5 (15 Jun 2026): EU-institution framework contracts via TED ----- #
# Pulls open Framework Contract (FWC) notices from TED API v3 for the major
# EU institutions. FWCs are the parent contracts under which specific re-
# openings are later published (TAS's Lot 1 OCA / Lot 5 / Lot 8 lives here).
# Each notice → economy_items(body_code='<inst>', item_type='framework').

_EU_INSTITUTION_BUYERS = (
    ("commission", "European Commission"),
    ("eib", "European Investment Bank"),
    ("eeas", "European External Action Service"),
    ("parliament", "European Parliament"),
    ("council", "Council of the European Union"),
    ("ecb", "European Central Bank"),
)


def ingest_eu_institution_frameworks(*, fetch_bodies: bool = True, **_) -> list[Item]:
    """One pass per institution. The TED API does not expose an
    is-framework-agreement filter we can rely on, so we use the practical
    heuristic 'notice-title contains framework' + open deadline. This
    matches the Commission's Lot N OCA / EISMEA / DG-INTPA FWCs that
    actually carry 'framework' in the published title."""
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    out: list[Item] = []
    for body_code, buyer in _EU_INSTITUTION_BUYERS:
        q = (
            f'buyer-name="{buyer}" '
            f'AND notice-title="framework" '
            f'AND deadline-receipt-request>={today}'
        )
        notices = _ted_search(q, limit=200)
        for n in notices:
            item = _ted_to_item(
                n, body_code=body_code, item_type="framework",
                source_kind="eu_inst_framework",
            )
            if item:
                out.append(item)
    return out
