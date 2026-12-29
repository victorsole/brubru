"""
Shared primitives for the economy & finance scrapers (ECB, the EU financial
institutions, ESM). Each body's module (economy_ecb.py, economy_eba.py, ...)
imports these and adds its own source map + extraction strategy.

No LLM is used anywhere in economy ingestion.
"""
from __future__ import annotations

import codecs
import io
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Optional

import requests
from urllib.parse import urlsplit
from bs4 import BeautifulSoup

_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 BrubruBot/1.0"
_TIMEOUT = 30
_BODY_CAP = 800_000  # chars; working-paper PDFs can be large


# A part of a resource that could not be read while the rest was (one of an agency's two lists).
# sync_economy reports the run degraded with these words; the items that were read are still stored.
_PARTIAL: list[str] = []


def note_partial_read(what: str) -> None:
    _PARTIAL.append(what)


def note_refused(what: str) -> None:
    """A refusal met part-way, with items still to be written: sync_economy takes these at the end of the run
    and reports them as "blocked by the site", as it does a refused page. Not a partial read. An entry is
    free text; http_get's own are "<host> HTTP <code>"."""
    _REFUSALS.append(what[:300])


def take_partial_reads() -> list[str]:
    out = list(_PARTIAL)
    _PARTIAL.clear()
    return out


class SourceBlocked(Exception):
    """The site refuses us: its firewall answers 403, 429 or a block page (Victor, 29 Oct 2026). A
    known break, not a failed job: sync_economy records the run `degraded: blocked by the site`,
    which is never red. A block is reported, never worked around by a reader that does not already
    have an exception (see euda_content._cffi_session)."""


# Listings that stopped part-way this run: what was read is kept, and sync_economy says so.
PARTIAL: list = []

_BLOCK_STATUSES = (401, 403, 429)
_BLOCK_WORDS = "you have been blocked"          # Cloudflare's page, whatever its status


def raise_if_blocked(scope: str, status: int, text: str = "") -> None:
    if status in _BLOCK_STATUSES or _BLOCK_WORDS in (text or "")[:20000].lower():
        raise SourceBlocked(f"{scope}: HTTP {status}")


@dataclass
class Item:
    # CANONICAL item shape. The 5 "target" datapoints (public_url, body_txt, body_html,
    # document_date, creation_date) are BEST-EFFORT, not guaranteed: creation_date is
    # always set; public_url is always non-empty (extract handlers fall back to a
    # synthetic guid); body_txt/body_html are populated only on the deep/detail-fetch
    # path; document_date is best-effort. Type does not enforce this — see
    # extract_engine_plan.md Contract A (relaxed to match reality).
    body_code: str
    item_type: str            # canonical, caller-supplied page-level hint:
                              # news | event | publication | topic | consultation | tender | legal
    title: str
    public_url: str
    summary: str | None = None
    body_txt: str | None = None
    body_html: str | None = None
    document_date: datetime | None = None
    creation_date: datetime | None = None
    source_kind: str | None = None
    guid: str | None = None
    extras: dict = field(default_factory=dict)

    def __post_init__(self):
        # The key every reader writes, whether or not it called norm_url.
        self.public_url = _INDEX_PHP.sub("", self.public_url) if self.public_url else self.public_url
        self.guid = _INDEX_PHP.sub("", self.guid) if self.guid else self.guid


def brussels_day(value):
    """A stated day must not reach the table as Brussels midnight, which is served as the day before
    (O307): exactly 00:00:00 in Brussels becomes that date at 00:00 UTC. Every other value is kept."""
    if not isinstance(value, datetime) or value.tzinfo is None:
        return value
    local = value.astimezone(ZoneInfo("Europe/Brussels"))
    if (local.hour, local.minute, local.second, local.microsecond) != (0, 0, 0, 0):
        return value
    return datetime(local.year, local.month, local.day, tzinfo=timezone.utc)


@dataclass(frozen=True)
class Known:
    """What economy_items already holds for one public_url."""
    title: str | None
    document_date: datetime | None
    body_len: int
    guid: str | None


# (body_code, item_type) -> {public_url: Known}. sync_economy fills it before each
# ingestor runs. Empty for any other caller, so an ingestor that consults it behaves
# exactly as before outside the sync.
#
# Why (6 Oct 2026): SRB, Parliament and EUDA failed EVERY economy run on the 600s
# timeout because each run re-fetched every item it listed (every register PDF, ~720
# MEP lookups, every sitemap page) to rebuild text and dates already stored. The
# upsert never shortens a stored body, so skipping a known item loses nothing.
_KNOWN: dict[tuple[str, str], dict[str, Known]] = {}

# A stored item younger than this is fetched again: publishers correct recent items.
REFETCH_RECENT_DAYS = 14
_FULL_BODY_CHARS = 200


def set_known(body_code: str, item_type: str, rows) -> None:
    """rows: (public_url, title, document_date, body_len, guid) tuples."""
    _KNOWN[(body_code, item_type)] = {
        r[0]: Known(r[1], r[2], int(r[3] or 0), r[4]) for r in rows if r[0]}


def known(body_code: str, item_type: str) -> dict[str, Known]:
    return _KNOWN.get((body_code, item_type), {})


def needs_fetch(body_code: str, item_type: str, url: str, *, want_body: bool = True,
                want_date: bool = True, now: datetime | None = None) -> bool:
    """False when the item is stored complete (a title; a date when `want_date`; a full
    body when `want_body`) and is not recent. True for anything new, incomplete or recent.
    Pass want_date=False only where the source publishes no date at all."""
    k = known(body_code, item_type).get(url)
    if k is None or not k.title:
        return True
    if want_body and k.body_len < _FULL_BODY_CHARS:
        return True
    if k.document_date is None:
        return want_date
    now = now or datetime.now(timezone.utc)
    dd = k.document_date if k.document_date.tzinfo else k.document_date.replace(tzinfo=timezone.utc)
    return now - dd < timedelta(days=REFETCH_RECENT_DAYS)


# The (body_code, item_type) sync_economy is running, and how to read what is stored for
# it. While set, fetch_detail_dated answers "known" for an item stored complete, without
# touching the network. None everywhere else, so every other caller fetches as before.
#
# Why here and not in each ingestor (13 Oct 2026): the 6 Oct skip was written into three
# scrapers. The other 43 kept re-fetching every item they listed on every run, and timed
# out whenever a source was slow: 10 of the 54 "Deploy Crashed" mails of 6-13 October.
# ESMA lists about 140 publication PDFs and had no new one in a week; reading them all
# again ran past 16 minutes against a 10-minute limit. Every ingestor reaches an item's
# page through this one function, so the rule lives in it.
_SCOPE: tuple[str, str, object] | None = None


def set_scope(body_code: str, item_type: str, loader=None) -> None:
    """`loader()` returns set_known's rows for this scope. It is called once, on the first
    item page asked for, so an ingestor that reads no item page never pays for it."""
    global _SCOPE
    _SCOPE = (body_code, item_type, loader)


def clear_scope() -> None:
    global _SCOPE
    _SCOPE = None


def stored_complete(url: str) -> bool:
    """True when the running sync already holds this item complete and it is not recent."""
    if _SCOPE is None:
        return False
    body_code, item_type, loader = _SCOPE
    if (body_code, item_type) not in _KNOWN:
        rows = []
        if loader is not None:
            try:
                rows = loader() or []
            except Exception as exc:  # noqa: BLE001 -- unknown means fetch, as before
                print(f"[WARN] {body_code}/{item_type}: stored items unreadable "
                      f"({type(exc).__name__}); fetching every item", flush=True)
        set_known(body_code, item_type, rows)
    return not needs_fetch(body_code, item_type, url)


_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")  # C0 controls except \t \n \r


def intentionally_empty(reason: str):
    """Mark an ingestor that returns [] BY DESIGN, so the health detector can
    tell intentional silence from a regression.

    Without this, `_classify` sees `parse_count == 0` with historical rows and
    reports BROKEN "regression" -- correctly, on the evidence available to it,
    and permanently wrong. That is exactly what happened to
    `edps/press_release` and `edps/publication`: they were deliberately
    switched to `return []` on 17 Aug 2026 (EDPS merged press-releases and
    publications into one press-news feed), the detector shipped two days
    later, and it alerted every night on a state somebody had just created on
    purpose. `consecutive_fails` could never reset, because the condition was
    permanent by design.

    The marker lives on the FUNCTION, next to the `return []`, rather than in a
    registry somewhere else, so the two cannot drift: re-enabling the scraper
    and deleting the marker are the same edit.

    Usage::

        @intentionally_empty("upstream merged this feed into `news`, Aug 2026")
        def ingest_x(*, fetch_bodies: bool = True, **_) -> list[Item]:
            return []
    """
    def deco(fn):
        fn.intentionally_empty = reason
        return fn
    return deco


def clean(s: str | None) -> str | None:
    """Strip NUL + other C0 control chars Postgres TEXT rejects (PDF extraction emits them)."""
    if not s:
        return s
    return _CTRL_RE.sub("", s)


# Drupal answers the same page with and without "index.php/" (or "index%2Ephp/") in the path; one
# address is the key, or each form is stored as its own item (BEREC 121 rows, EBA 14, 28 Dec 2026).
_INDEX_PHP = re.compile(r"/index(?:\.|%2[eE])php(?=/)")


def norm_url(url: str) -> str:
    """One address per page: doubled slashes after the host collapsed (some feeds emit
    ecb.europa.eu//press/...) and "index.php/" removed. Trailing slashes and #fragments are part of
    stored keys (600 rows end in a slash, 230,000 rows are told apart by a fragment), so they stay."""
    if not url:
        return url
    url = _INDEX_PHP.sub("", url.strip())
    m = re.match(r"^(https?://[^/]+)(/.*)$", url)
    if not m:
        return url
    return m.group(1) + re.sub(r"/{2,}", "/", m.group(2))


# Sites that refused us this run (D12): a 202, 401, 403, 429 or a WAF challenge. http_get still answers
# None so no caller changes, but each refusal is recorded and sync_economy names it in its degraded
# line. A 429, a 202 or a challenge closes the host for the run at once; a 401 or 403 can be one
# forbidden file, so the host closes at its second. Until 28 Dec 2026 it was silence, and a run that read
# nothing from a refusing site was recorded `success` (sesarju.eu).
_REFUSALS: list[str] = []
_REFUSED_HOSTS: set[str] = set()
_HOSTS_WITH_A_403: set[str] = set()


def take_refusals() -> list[str]:
    out = list(_REFUSALS)
    _REFUSALS.clear()
    return out


def reset_refusals() -> None:
    _REFUSALS.clear()
    _REFUSED_HOSTS.clear()
    _HOSTS_WITH_A_403.clear()


def http_get(url: str) -> requests.Response | None:
    host = urlsplit(url).netloc
    if host in _REFUSED_HOSTS:
        return None
    try:
        r = requests.get(url, headers={"User-Agent": _UA}, timeout=_TIMEOUT, allow_redirects=True)
        challenged = (getattr(r, "headers", None) or {}).get("x-amzn-waf-action")
        if r.status_code in (202, 401, 403, 429) or challenged:
            # 401 and 403 can be one closed file; the host closes at the second of them.
            if r.status_code not in (401, 403) or challenged or host in _HOSTS_WITH_A_403:
                _REFUSED_HOSTS.add(host)
            if r.status_code in (401, 403):
                _HOSTS_WITH_A_403.add(host)
            _REFUSALS.append(f"{host} HTTP {r.status_code}")
            print(f"[WARN] refused by {host}: HTTP {r.status_code} {url}", flush=True)
            return None
        if r.status_code == 200:
            return r
    except requests.RequestException:
        return None
    return None


def _cp1252_for_invalid_utf8(err: UnicodeDecodeError):
    return err.object[err.start:err.end].decode("cp1252", errors="replace"), err.end


codecs.register_error("cp1252_fallback", _cp1252_for_invalid_utf8)


def decode_mixed(raw: bytes) -> str:
    """UTF-8, with any byte that is not valid UTF-8 read as Windows-1252.

    A file can be UTF-8 with Windows quotes pasted in: the Court of Auditors' news
    body.html holds “ as E2 80 9C in one paragraph and as a bare 0x93 in the next. Decoded
    as UTF-8 the bare bytes become U+FFFD, and 81 ECA bodies were storing "the �industrial
    leadership� priority" (18 Oct 2026)."""
    return raw.decode("utf-8", errors="cp1252_fallback")


def moved_to_parent(requested: str, final: str | None) -> bool:
    """True when a request was redirected UP to a parent section of the same site.

    The item is gone and what came back is its section's listing: EU-OSHA removed 11
    highlights whose URLs now lead to /en/highlights, and the stored "body" of each was the
    same page of other items (18 Oct 2026). http -> https, www., a trailing slash or a
    language default are not this."""
    from urllib.parse import urlparse

    if not final:
        return False
    a, b = urlparse(requested), urlparse(final)
    host = lambda u: u.netloc.lower().removeprefix("www.")  # noqa: E731
    pa, pb = a.path.rstrip("/"), b.path.rstrip("/")
    return host(a) == host(b) and pa != pb and pa.startswith(pb + "/")


_RETURN_PARAMS = ("destination", "returnurl", "return_url", "return", "redirect", "redirect_to",
                  "redirect_uri", "next", "backurl", "goto")


def redirected_to_a_gate(requested: str, final: str | None) -> bool:
    """True when a request was redirected to a page that sends the reader back to it once they
    accept or sign in: ?destination=<the requested path> and its kin.

    The European Stability Mechanism answers every funding press release with its investor
    disclaimer (/investors/esm/disclaimer?destination=/press-releases/...), which asks the
    reader to confirm they are not a U.S. person and "will not copy, transmit or otherwise
    send any information on this web site to any person". 64 rows stored that disclaimer as
    their article (18 Oct 2026). A gate is never clicked through and never stored."""
    from urllib.parse import parse_qsl, unquote, urlparse

    if not final:
        return False
    a, b = urlparse(requested), urlparse(final)
    if a.netloc.lower().removeprefix("www.") != b.netloc.lower().removeprefix("www."):
        return False
    target = a.path.rstrip("/")
    for key, value in parse_qsl(b.query):
        if key.lower() in _RETURN_PARAMS and urlparse(unquote(value)).path.rstrip("/") == target:
            return True
    return False


def to_dt(struct) -> datetime | None:
    if not struct:
        return None
    try:
        return datetime(*struct[:6], tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


# The junk guards live here because this is the ONE extractor both paths use: the economy
# scrapers on ingest and the body backfill. Putting them only in the backfill was the mistake
# that let 100 ECA rows of pure navigation come back four days after they were cleared: the
# cleared rows held NULL, and on the next sync anything beat NULL.
_MIN_BODY_AFTER_STRIPPING = 200


def extract_html(html: str, *, listing_ok: bool = False) -> tuple[str | None, str | None]:
    """(body_txt, body_html) from a server-rendered detail page, or (None, None).

    Returns nothing rather than furniture: a bot challenge, a WAF rejection, a listing index
    or a page that is navigation and nothing else are all long enough to pass a length check
    and are not the document. listing_ok=True is for a curated reference page, where the page
    itself is the item: an overview of links and "read more" cards is then its content.
    """
    from services.news.rendered_article import (looks_like_challenge, looks_like_listing,
                                                strip_page_furniture)

    from services.news.page_widgets import clean_html as _no_widgets, clean_text as _no_widget_lines

    soup = BeautifulSoup(_no_widgets(html), "html.parser")
    # The page's own title sits in the ECL page header, which goes with the furniture below:
    # the article then never names itself, and the news text job refused 36 Commission
    # articles as "text does not name the item" (16 Oct 2026). Kept and put back on top.
    h1 = soup.find("h1")
    h1_text = " ".join(h1.get_text(" ", strip=True).split()) if h1 else ""
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer", "aside", "form"]):
        tag.decompose()

    def _from(node):
        body_html = clean(str(node)[:_BODY_CAP])
        body_txt = clean(_no_widget_lines(node.get_text("\n", strip=True))[:_BODY_CAP])
        if body_txt and len(h1_text) >= 15 and h1_text.lower() not in body_txt[:1500].lower():
            import html as _html_mod
            body_txt = f"{h1_text}\n{body_txt}"
            body_html = f"<h1>{_html_mod.escape(h1_text)}</h1>{body_html or ''}"

        if body_txt:
            if looks_like_challenge(body_txt) or (not listing_ok and looks_like_listing(body_txt)):
                return None, None
            # Strip the navigation run a page opens with, then judge what is left. An article
            # BEHIND a nav bar survives; a page that is only the nav bar does not.
            stripped = strip_page_furniture(body_txt)
            if len(stripped) < _MIN_BODY_AFTER_STRIPPING:
                return None, None
            body_txt = stripped

        return (body_txt or None), (body_html or None)

    first = soup.find("main") or soup.find("article") or soup.body or soup
    result = _from(first)
    if result[0]:
        return result
    # A page without <main> falls back to its FIRST <article>, and on EU-OSHA that is a
    # 141-character related-publication card, so every highlight came out as nothing
    # (18 Oct 2026). Only when that choice yields no text are the page's own content
    # containers tried: the Drupal full-view node, then role="main", then id="main".
    for node in (soup.select_one('[class*="view-mode-full"]'), soup.find(attrs={"role": "main"}),
                 soup.find(id="main")):
        if node is not None and node is not first:
            got = _from(node)
            if got[0]:
                return got
    return result


def extract_pdf(content: bytes) -> str | None:
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(content))
        parts, total = [], 0
        for page in reader.pages:
            t = page.extract_text() or ""
            parts.append(t)
            total += len(t)
            if total > _BODY_CAP:
                break
        return clean("\n".join(parts).strip()[:_BODY_CAP]) or None
    except Exception:
        return None


def extract_office(raw: bytes, pdf_text=None) -> str | None:
    """Text of a .docx / .pptx / .xlsx, or of the PDFs and Office files inside a .zip.

    One parser for both paths (it was the body fetcher's alone, so the economy scrapers had
    none; 18 Oct 2026). `pdf_text` reads a PDF found inside a zip (default extract_pdf)."""
    import zipfile
    from xml.etree import ElementTree as ET

    pdf_text = pdf_text or extract_pdf
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        return None
    names = z.namelist()

    def runs(xml: bytes, para_tag: str, text_tag: str) -> list[str]:
        out = []
        for el in ET.fromstring(xml).iter():
            if el.tag.endswith(para_tag):
                t = "".join(x.text or "" for x in el.iter() if x.tag.endswith(text_tag)).strip()
                if t:
                    out.append(t)
        return out

    if "word/document.xml" in names:
        return "\n".join(runs(z.read("word/document.xml"), "}p", "}t")) or None
    if any(n.startswith("ppt/slides/slide") for n in names):
        slides = sorted(n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n))
        return "\n".join(t for n in slides for t in runs(z.read(n), "}p", "}t")) or None
    if "xl/sharedStrings.xml" in names:
        return "\n".join(runs(z.read("xl/sharedStrings.xml"), "}si", "}t")) or None
    parts = []
    for n in names:
        if n.lower().endswith(".pdf"):
            parts.append(pdf_text(z.read(n)) or "")
        elif n.lower().endswith((".docx", ".pptx", ".xlsx")):
            parts.append(extract_office(z.read(n), pdf_text) or "")
    return "\n\n".join(p for p in parts if p).strip() or None


def looks_like_file_bytes(text: str | None) -> bool:
    """True when a "body" is a file's bytes read as text: a zip/Office container or a PDF."""
    if not text:
        return False
    head = text[:4000]
    return ((head.startswith("PK") and ("[Content_Types].xml" in head or "\x00" in head or "\ufffd" in head[:200]))
            or head.startswith("%PDF-"))


_FILE_EXT = re.compile(r"\.(docx|xlsx|pptx|zip|odt|ods|odp|doc|xls|ppt)(?:$|[?#])", re.I)


def fetch_detail(url: str) -> tuple[str | None, str | None, str]:
    """Return (body_txt, body_html, source_kind) for one item URL.

    HTML -> parsed; PDF -> text-extracted; any other type (Office docs, zip,
    images) -> a link wrapper, never fed to the HTML parser as binary.
    """
    body_txt, body_html, kind, _dt, _carrier = fetch_detail_dated(url)
    return body_txt, body_html, kind


def fetch_detail_dated(url: str):
    """fetch_detail plus the publication date, from the SAME single fetch.

    Returns (body_txt, body_html, source_kind, document_date, date_carrier).

    Needed because `extract_html` decomposes <script> and reads from
    <main>/<article>/<body>, so the JSON-LD block and the <head> <meta> tags -- the
    two carriers the EIB and EU-Rail publish their dates in -- are gone by the time
    body_html exists. Extracting the date here means one request, not two, on
    scrapers that already fetch every item page.

    Inside a sync, an item already stored complete is not fetched: the answer is
    (None, None, "known", None, None), and the upsert keeps what is stored (it never
    shortens a body, never nulls a date, and source_kind follows the body it kept).
    """
    if stored_complete(url):
        return None, None, "known", None, None
    r = http_get(url)
    if r is None:
        return None, None, "unreachable", None, None
    if moved_to_parent(url, getattr(r, "url", None)):
        return None, None, "moved", None, None
    if redirected_to_a_gate(url, getattr(r, "url", None)):
        return None, None, "gated", None, None
    ctype = (r.headers.get("content-type") or "").lower()
    raw = r.content or b""
    if "application/pdf" in ctype or url.lower().endswith(".pdf") or raw[:5] == b"%PDF-":
        return (extract_pdf(raw),
                f'<p>PDF document: <a href="{url}">{url}</a></p>', "pdf", None, None)
    if raw[:4] == b"PK\x03\x04":
        # An Office file or a zip, judged by its bytes, not its type: a .docx is served as
        # application/vnd.openxmlformats-officedocument.wordprocessingml.document, which
        # CONTAINS "xml", so it passed as a page and its bytes were stored as the body of
        # 84 publications (ESMA 60, EBA 16, AMLA 7, EISMEA 1; 18 Oct 2026).
        m = _FILE_EXT.search(url)
        kind = m.group(1).lower() if m else "zip"
        text = extract_office(raw)
        return ((text[:_BODY_CAP] if text and len(text) >= 200 else None),
                f'<p>Document: <a href="{url}">{url}</a></p>', kind, None, None)
    if "html" not in ctype and "xml" not in ctype:
        # Office docs (.docx/.xlsx), archives, images, etc. — do not parse as HTML.
        kind = (ctype.split(";")[0].split("/")[-1] or "file")[:20] or "file"
        return None, f'<p>Document: <a href="{url}">{url}</a></p>', kind, None, None
    body_txt, body_html = extract_html(r.text)
    doc_dt, carrier = extract_item_date(r.text)
    return body_txt, body_html, "html", doc_dt, carrier


# --- date parsing ----------------------------------------------------------
# Handles: 11/06/2026 ; 29.05.2026 ; "8 June 2026" / "8 JUNE 2026" ; "8 Dec 2026" ;
# ordinals "2nd June 2026" ; ranges "11/06/2026 - 12/06/2026" and "18-19 Nov 2026"
# (-> the start day).
_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_NUM_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_DOT_DATE_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
_ORDINAL_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.IGNORECASE)
_NAME_DATE_RE = re.compile(r"\b(\d{1,2})(?:\s*[-–]\s*\d{1,2})?\s+([A-Za-z]{3,9})\.?\s+(\d{4})\b")


def _iso_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_listing_date(text: str) -> datetime | None:
    text = _ORDINAL_RE.sub(r"\1", text or "")    # "2nd June 2026" -> "2 June 2026"
    m = _NUM_DATE_RE.search(text)                # 11/06/2026 (ranges -> first match = start)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            return None
    m = _DOT_DATE_RE.search(text)                # 29.05.2026 (day.month.year)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            return None
    m = _US_NAME_DATE_RE.search(text)            # Jun. 22, 2026 / June 22, 2026
    if m:
        month = _MONTHS.get(m.group(1).lower().rstrip("."))
        if month:
            try:
                return datetime(int(m.group(3)), month, int(m.group(2)), tzinfo=timezone.utc)
            except ValueError:
                return None
    m = _NAME_DATE_RE.search(text)               # 8 June 2026 / 8 Dec 2026 / 18-19 Nov 2026
    if m:
        month = _MONTHS.get(m.group(2).lower().rstrip("."))
        if not month:
            return None
        try:
            return datetime(int(m.group(3)), month, int(m.group(1)), tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


# --- is this "body" actually an error page? ---------------------------------
#
# Why (measured 8 September 2026)
# -------------------------------
# `extract_html` will happily turn a 404 page into a body_txt, and nothing
# downstream can tell the difference: the row satisfies "body_txt is not null",
# passes every five-datapoint check, and feeds chat and RAG as though it were the
# article. The Ombudsman scraper stored 4 such rows whose entire body was
#
#     "You have a complaint against an EU institution or body? ... Oops!
#      404 Not Found  Sorry, an error has occured. Requested page not found!"
#
# plus 2 whose body was unrendered template placeholders
# (`![template_principal_interactiveguide]`). A non-empty body is not a valid body,
# and passing a coverage check on junk is worse than failing it honestly.
#
# Deliberately conservative: it matches explicit error/placeholder signatures and a
# hard length floor, NOT "short" in general. Plenty of legitimate agency notices are
# two sentences long, and suppressing those would trade a false positive for a false
# negative. Returns a reason string so a caller can log WHY, never a bare bool.

# The sentence every form of the Commission's outage page carries. It comes with the languages named
# ("bg български Сървърът...") or without them, and with or without its heading: EEAS serves the shorter
# forms, which the first version of this check missed (30 rows, 2 Nov 2026; register O72).
_OUTAGE_PAGE = re.compile(r"Сървърът е временно недостъпен")


def is_outage_page(text: str | None) -> bool:
    return bool(text) and bool(_OUTAGE_PAGE.search(text))


# STRONG signatures: phrases and markup that effectively never appear in EU-body
# prose, so they are decisive at any body length.
_ERROR_BODY_STRONG = (
    ("404_not_found", re.compile(r"\b404\s+not\s+found\b", re.I)),
    # The Commission's outage page, in 24 languages ("Server inaccessibility ... Försök
    # igen senare."): stored as the body of 12 EU GovTech items (16 Oct 2026).
    ("ec_server_inaccessible", _OUTAGE_PAGE),
    ("page_not_found", re.compile(r"requested page not found", re.I)),
    ("error_occurred", re.compile(r"an error has occ?ur+ed", re.I)),
    ("unrendered_template", re.compile(r"!\[template[_.]")),
    # WordPress page-builder shortcodes leaking into the text. rail-research.europa.eu
    # serves some posts' content.rendered as raw Divi markup
    # (`[et_pb_section fb_built="1" _builder_version="4.16"]...`), which as body_txt is
    # markup noise, not prose. Measured 8 September 2026.
    ("page_builder_shortcode", re.compile(r"\[(?:et_pb_|vc_|fusion_)\w+", re.I)),
)

# WEAK signatures: real error-page wording that ALSO occurs in legitimate prose, so
# they only count on a body too short to be an article.
#
# Why this split exists (measured 8 September 2026)
# ------------------------------------------------
# The first version treated "access denied" as decisive and threw away 2,612 chars of
# a genuine Ombudsman article -- "Ombudsman asks Commission to deal urgently with
# systemic delays in processing public access to documents requests" -- because it
# quoted the idiom *"access delayed is access denied"*. Access-to-documents complaints
# are the Ombudsman's single most characteristic subject, so that guard would have
# silently suppressed exactly the content the body is known for.
#
# An error page is defined by having NO CONTENT; the phrase only tells you why. So a
# weak signature is decisive below _WEAK_MAX_CHARS and ignored above it.
_ERROR_BODY_WEAK = (
    ("access_denied", re.compile(r"\b(?:403\s+forbidden|access denied)\b", re.I)),
    ("page_not_found_loose", re.compile(r"page (?:could )?not be found", re.I)),
    ("server_error", re.compile(r"\b(?:500|502|503)\s+(?:internal server error|bad gateway|service unavailable)\b", re.I)),
    ("js_required", re.compile(r"(?:requires|enable)\s+javascript", re.I)),
)

_BODY_MIN_CHARS = 40
# A real error page is short. The ones measured: 404 panel 203 chars, template
# placeholders 130, chrome-only 109. Real articles ran 1,714 to 8,305.
_WEAK_MAX_CHARS = 600


def error_body_reason(body_txt: str | None) -> str | None:
    """Why this body must not be stored, or None if it looks like real content."""
    if body_txt is None:
        return None                      # absent is a different state from invalid
    txt = body_txt.strip()
    if not txt:
        return "empty"
    for name, rx in _ERROR_BODY_STRONG:
        if rx.search(txt):
            return name
    if len(txt) < _WEAK_MAX_CHARS:
        for name, rx in _ERROR_BODY_WEAK:
            if rx.search(txt):
                return name
    if len(txt) < _BODY_MIN_CHARS:
        return "below_min_chars"
    return None


# --- publication date, read off the ITEM'S OWN page -------------------------
#
# Why this exists (measured 8 September 2026)
# -------------------------------------------
# 1,761 of 12,509 news rows in economy_items carry no document_date, across 17
# bodies, and for five of them the FETCHER IS ALIVE -- recent creation_date, every
# row undated. Those are not dead scrapers; they never extracted the date. The
# worst case hardcoded it: euda_content.py passed `document_date=None` for 978 rows.
#
# The three carriers below cover the live sites checked on that date:
#   euda  <time datetime="2026-06-30T11:50:03+01:00">      4/4 pages
#   rail  <meta property="article:published_time">         2/2 pages
#   eib   JSON-LD "datePublished"                           3/4 pages
#
# What this must never do
# -----------------------
# Read the date the publisher states for THAT item, on THAT item's page, or return
# None. Specifically NOT the sitemap <lastmod> (a modification date is a different
# fact), NOT the ingest time, and NOT a date inferred from the URL. Returning None
# is correct and honest; `/api/v2/news/all` coalesces to creation_date for FILTERING
# and still reports document_date as null so the caller knows it is unknown.
# See feedback_backfill_no_hallucination.

# Month-first, as SESAR JU renders it: "Jun. 22, 2026".
_US_NAME_DATE_RE = re.compile(r"\b([A-Z][a-z]{2,8})\.?\s+(\d{1,2}),\s*(\d{4})\b")

_ITEM_DATE_CARRIERS = (
    ("time_datetime",
     re.compile(r"<time[^>]*\sdatetime=[\"']([^\"']+)[\"']", re.I)),
    ("og_published",
     re.compile(r"property=[\"']article:published_time[\"'][^>]*content=[\"']([^\"']+)[\"']", re.I)),
    ("og_published_rev",
     re.compile(r"content=[\"']([^\"']+)[\"'][^>]*property=[\"']article:published_time[\"']", re.I)),
    ("jsonld_datePublished",
     re.compile(r'"datePublished"\s*:\s*"([^"]+)"', re.I)),
    # LAST on purpose: a class-named element is weaker evidence than a machine-readable
    # meta tag, so this only fires when none of the above matched. Two agencies publish
    # their date ONLY this way and nowhere else -- SESAR JU in
    # `<div class="published-date">Jun. 22, 2026</div>` (18 rows undated) and the EIF in
    # `<span class="eif-inner-date">4 Sept 2026</span>` (37 rows undated).
    #
    # Matches any class ending in `-date` or named exactly `date`, so a third site does
    # not need a fourth entry here -- minus the suffixes that mean something OTHER than
    # publication. That exclusion is the important half: these pages are full of dates
    # that are not the publication date. The SESAR Innovation Days item carries
    # "21 September 2026" twice as the EVENT date, which is why this reads the matched
    # element's own text and never the page.
    # Loose here, precise in Python: the regex only requires "date" somewhere in the
    # class attribute (which keeps the candidate list short), and extract_item_date
    # then checks the individual class TOKENS. Trying to express "a class token that
    # is `date` or ends in -date, anywhere in a multi-class attribute" as one regex
    # produced a pattern that silently missed both `class="date"` and
    # `class="field eif-inner-date field__item"`.
    ("date_class",
     re.compile(r'class=["\']([^"\']*date[^"\']*)["\'][^>]*>\s*([^<]{4,40})<', re.I)),
    # LABELLED carriers, added 11 September 2026 and appended AFTER everything above,
    # so no page that was already dated can get a different date. Both are the
    # publisher naming the date as the publication date, in words:
    #   * the Europa Component Library page header, "Publication 12 June 2026"
    #     (digital-strategy.ec.europa.eu: agreed with the item's listing card on 39 of
    #     39 comparable items, none disagreed);
    #   * "Published: 10 September 2026" (EUAA item pages: 24 of 24 agreed).
    # The label must be followed directly by the date, so "Published: 3 reports"
    # or a "Publication" heading over a document list cannot match.
    ("ecl_publication_header",
     re.compile(r'ecl-page-header__meta-item["\'][^>]*>\s*Publication\s+'
                r'(\d{1,2}\s+[A-Za-z]{3,9}\.?\s+\d{4})\s*<', re.I)),
    ("published_label",
     re.compile(r'\bPublished:\s*(?:<[^>]+>\s*)*(\d{1,2}\s+[A-Za-z]{3,9}\.?\s+\d{4})\b')),
    # EUAA procurement pages (20 Oct 2026): "Published on the EUAA website: 20/12/2024",
    # beside "Validity CEI until: 19/12/2029" and "Deadline: 19 December 2029". The page has
    # no other date carrier, and the listing gave only the deadline, which was stored as the
    # item's date. Day first, as everywhere on that site.
    ("published_on_website_label",
     re.compile(r'\bPublished on (?:the )?[A-Za-z][\w .-]{0,40}?website:\s*(?:<[^>]+>\s*)*(\d{1,2}/\d{1,2}/\d{4})\b')),
)

# Class suffixes that end in -date but do not mean "published on". Checked against the
# matched class attribute before the value is trusted.
# Publication-date classes that do NOT end in "-date" and so fail the generic
# shape test above. Added 10 September 2026: EIT publishes its date inside
# `<div class="metadata"> ... <div class="date-place">17/12/2025</div>`, which is
# a byline element, not body prose -- verified by reading the surrounding HTML,
# not inferred from the text containing a date.
#
# The DD/MM order was DERIVED, not assumed: across 14 EIT pages the first field
# ranged 3-29 and the second never exceeded 12. `01/04/2026` alone would have
# been ambiguous and was not parsed on its own.
#
# This is an ALLOWLIST on purpose. Relaxing the shape test to `startswith("date")`
# would have re-admitted every event and deadline class the blocklist below exists
# to keep out.
_PUBLICATION_DATE_CLASSES = ("date-place",)

_NON_PUBLICATION_DATE_CLASSES = (
    "event-date", "deadline-date", "expiry-date", "end-date", "start-date",
    "update-date", "updated-date", "modified-date", "closing-date", "due-date",
)

_LOOSE_YMD_RE = re.compile(
    r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](\d{1,2}):(\d{2})(?::(\d{2}))?)?")


def _normalise_dt_string(s: str) -> str:
    """Zero-pad a loose ISO-ish Y-M-D so fromisoformat will take it.

    The EIB publishes `"datePublished": "2026-09-7 02:30"` -- single-digit day and a
    space separator. datetime.fromisoformat rejects that outright, so every EIB news
    row lost its date silently. Verified 8 Sep 2026.
    """
    m = _LOOSE_YMD_RE.match(s or "")
    if not m:
        return (s or "").strip()
    y, mo, d, hh, mm, ss = m.groups()
    out = f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
    if hh is not None:
        out += f"T{int(hh):02d}:{mm}:{ss or '00'}"
    return out + (s[m.end():].strip() if hh is not None else "")


def extract_item_date(html: str, *, today: datetime | None = None):
    """Return (datetime, carrier_name) from an item page, or (None, None).

    Tries each carrier in order and takes the FIRST that parses to a sane date.
    Sanity bounds are deliberate: a future publication date is not a publication
    date, and `/api/v2/news/latest` already had to stop a scraped deadline setting
    the corpus freshness anchor to 2031 and making `stale` False for ever.
    """
    if not html:
        return None, None
    today = today or datetime.now(timezone.utc)
    floor = datetime(1990, 1, 1, tzinfo=timezone.utc)
    ceiling = today + timedelta(days=1)          # tz slop only, not a real window
    for name, rx in _ITEM_DATE_CARRIERS:
        for raw in rx.findall(html)[:12]:
            if name == "date_class":
                # (class_attr, text). Skip classes that end in -date but mean
                # something other than "published on"; an event or deadline date is
                # often in the past and would be stored as a publication date without
                # anything looking wrong.
                cls, raw = raw
                tokens = [t.lower() for t in cls.split()]
                if any(bad in t for t in tokens for bad in _NON_PUBLICATION_DATE_CLASSES):
                    continue
                if not any(t == "date" or t.endswith("-date") or t in _PUBLICATION_DATE_CLASSES
                           for t in tokens):
                    continue
            dt = _iso_dt(_normalise_dt_string(raw)) or parse_listing_date(raw)
            if dt is None:
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if floor <= dt <= ceiling:
                return dt, name
    return None, None


# --- generic EU ECL (Europa Component Library) listing scraper --------------
# Many europa.eu bodies (EIOPA, AMLA, EPPO, Commission DGs) render listings as
# .ecl-content-item cards with a <time datetime> date, a standalone title link
# and a description. Server-rendered + ?page=N paginated.


def _parse_ecl_cards(html: str, base: str):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for ci in soup.select(".ecl-content-item"):
        a = ci.select_one(".ecl-content-block__title a[href]") or ci.select_one("a[href]")
        if not a or not a.get("href"):
            continue
        href = a["href"]
        url = norm_url(href if href.startswith("http") else base + href)
        title = clean(a.get_text(" ", strip=True))
        if not title:
            continue
        t = ci.select_one("time[datetime]")
        doc_dt = _iso_dt(t["datetime"]) if (t and t.get("datetime")) else None
        if doc_dt is None:
            # ECL date-block component (events): day / month / year split spans.
            db = ci.select_one(".ecl-date-block")
            if db:
                day = db.select_one(".ecl-date-block__day")
                mon = db.select_one(".ecl-date-block__month")
                yr = db.select_one(".ecl-date-block__year")
                mon_txt = (mon.get("title") or mon.get_text(strip=True)) if mon else ""
                if day and mon_txt and yr:
                    day_txt, year_txt = day.get_text(strip=True), yr.get_text(strip=True)
                    if "-" in mon_txt:
                        # A range across two months ("30-02", "November-December") starts on the first
                        # of each. Across the new year the one year shown may be either: left undated.
                        first, last = [_MONTHS.get(m.strip().lower().rstrip(".")) for m in mon_txt.split("-", 1)]
                        day_txt, mon_txt = day_txt.split("-")[0], mon_txt.split("-")[0]
                        if not first or not last or first > last:
                            mon_txt = ""
                    if mon_txt:
                        doc_dt = parse_listing_date(f"{day_txt} {mon_txt} {year_txt}")
        if doc_dt is None:
            meta = ci.select_one(".ecl-content-block__primary-meta-item time") or t
            doc_dt = parse_listing_date(meta.get_text(" ", strip=True)) if meta else None
        # A call or tender card prints "Opening date ..." and "Deadline date ..." (HaDEA,
        # ECCC, EISMEA, the JUs). The opening date is when the call was published; the
        # deadline never is. On 20 Oct 2026 HaDEA's calls carried their deadlines (17 of 34
        # in the future) and its tenders, which print only a deadline, the same. Read the
        # labelled opening date, and nothing else, on such a card.
        card_text = ci.get_text(" ", strip=True)
        if "Deadline date" in card_text or "Opening date" in card_text:
            om = re.search(r"Opening date\s+(\d{1,2}\s+[A-Za-z]{3,9}\.?\s+\d{4})", card_text)
            doc_dt = parse_listing_date(om.group(1)) if om else None
        desc = ci.select_one(".ecl-content-block__description")
        summary = clean(desc.get_text(" ", strip=True)[:1000]) if desc else None
        out.append((url, title, doc_dt, summary))
    return out


# An ECL event listing shows upcoming events only unless its status filter asks for the past ones too.
# Until 28 Dec 2026 the event feeds read the default page, so an event announced and held between two
# runs, or published late, never came in (386 missing on eight sites).
ECL_PAST_AND_UPCOMING = "f%5B0%5D=oe_event_status%3Apast&f%5B1%5D=oe_event_status%3Aupcoming"
ECL_EVENT_MAX_PAGES = 25          # ten cards a page; the longest list read was 19 pages (REA, 28 Dec 2026)


def ecl_events_url(listing: str) -> str:
    return f"{listing}?{ECL_PAST_AND_UPCOMING}"


def scrape_ecl_listing(body_code: str, item_type: str, listing_urls, base: str,
                       *, fetch_bodies: bool = True, max_pages: int = 6):
    """Page through ECL .ecl-content-item listings and build Items."""
    items = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for listing in listing_urls:
        for page in range(max_pages):
            sep = "&" if "?" in listing else "?"
            url = listing if page == 0 else f"{listing}{sep}page={page}"
            if page:
                time.sleep(1.0)                  # one request a second a host
            r = http_get(url)
            if r is None:
                if page:                         # a later page lost: what was read is not the whole list
                    note_partial_read(f"page {page + 1} of {listing} not read")
                break
            rows = _parse_ecl_cards(r.text, base)
            if not rows:
                break
            new = 0
            for url_i, title, doc_dt, summary in rows:
                if url_i in seen:
                    continue
                seen.add(url_i)
                new += 1
                items.append(Item(body_code=body_code, item_type=item_type, title=title,
                                  public_url=url_i, summary=summary, document_date=doc_dt,
                                  creation_date=now, source_kind="html", guid=url_i))
            if new == 0:
                break
    if fetch_bodies:
        for it in items:
            if it.document_date is None and item_type in ("call", "tender", "eoi_call", "grant"):
                # A tender card prints only its deadline, which is not kept (_parse_ecl_cards);
                # its own page names the publication date (HaDEA, 20 Oct 2026: "Publication
                # date 11 June 2026", read from the page's first <time>).
                body_txt, body_html, kind, page_dt, _carrier = fetch_detail_dated(it.public_url)
                it.document_date = page_dt
            else:
                body_txt, body_html, kind = fetch_detail(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind != "known":
                time.sleep(1.0)
            if kind == "pdf":
                it.source_kind = "pdf"
            if item_type in ("call", "tender", "eoi_call", "grant") and body_txt:
                # The page labels its facts ("Status Upcoming", "Reference HADEA/2026/OP/0020",
                # "Deadline date 15 October 2026"); until 26 Oct 2026 they reached only the text.
                from services.funding.agency_status import from_source, page_facts
                word, ref, deadline = page_facts(body_txt)
                it.extras = {"tender_reference": ref, "deadline": deadline,
                             "status": from_source(word, deadline, now.date())}
    return items


# --- generic EU ECL file-library scraper -----------------------------------
# ECL document libraries (AMLA, and other europa.eu bodies) render each document
# as an .ecl-file card: a title in .ecl-file__title, type + date in
# .ecl-file__detail-meta-item spans, and a /document/download/<uuid> PDF link.
# Server-rendered + ?page=N paginated.
def _parse_ecl_file_cards(html: str, base: str):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for f in soup.select(".ecl-file"):
        a = f.select_one("a[href]")
        title_el = f.select_one(".ecl-file__title")
        if not a or not a.get("href") or not title_el:
            continue
        href = a["href"]
        url = norm_url(href if href.startswith("http") else base + href)
        title = clean(title_el.get_text(" ", strip=True))
        if not title:
            continue
        doc_dt = None
        metas = f.select(".ecl-file__detail-meta-item")
        for m in metas:                       # the date meta is the one that parses
            d = parse_listing_date(m.get_text(" ", strip=True))
            if d:
                doc_dt = d
                break
        out.append((url, title, doc_dt))
    return out


def scrape_ecl_file_listing(body_code: str, item_type: str, listing_urls, base: str,
                            *, fetch_bodies: bool = True, max_pages: int = 8):
    """Page through ECL .ecl-file document libraries and build Items (PDFs)."""
    items = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for listing in listing_urls:
        for page in range(max_pages):
            sep = "&" if "?" in listing else "?"
            url = listing if page == 0 else f"{listing}{sep}page={page}"
            r = http_get(url)
            if r is None:
                break
            rows = _parse_ecl_file_cards(r.text, base)
            if not rows:
                break
            new = 0
            for url_i, title, doc_dt in rows:
                if url_i in seen:
                    continue
                seen.add(url_i)
                new += 1
                items.append(Item(body_code=body_code, item_type=item_type, title=title,
                                  public_url=url_i, document_date=doc_dt, creation_date=now,
                                  source_kind="pdf", guid=url_i))
            if new == 0:
                break
    if fetch_bodies:
        for it in items:
            body_txt, body_html, kind = fetch_detail(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            it.source_kind = kind if kind in ("pdf", "html") else it.source_kind
    return items


# --- generic curated-page "topics" snapshotter -----------------------------
# Snapshot a curated list of stable reference / thematic landing pages as topic
# Items: title from the page h1 (or <title>, else the slug) and the body via
# extract_html. Reference pages carry no publication date, so document_date is
# left null. Used across single-body agency folders for their "topics" resource.
class NothingRead(RuntimeError):
    """A read that expected pages and got none: the run has failed, it did not find "nothing new"."""


def snapshot_topics(body_code: str, base: str, paths, *, fetch_bodies: bool = True,
                    title_max: int = 300, pace: float = 1.0, retries: int = 2,
                    prefer_title: bool = False):
    # prefer_title=True reads the title from <title> before the page h1 — for sites
    # whose h1 is a fixed banner/slogan repeated on every page (e.g. CdT).
    # A page that cannot be fetched is named: the run is degraded; with no page at all it has failed.
    items, unread = [], []
    now = datetime.now(timezone.utc)
    for path in paths:
        url = base + path if path.startswith("/") else path
        # ec.europa.eu subdomains rate-limit bursts: pace requests and retry the
        # transient blocks (None) a couple of times before giving up on a page.
        r = http_get(url)
        attempt = 0
        while r is None and attempt < retries:
            attempt += 1
            time.sleep(1.5 * attempt)
            r = http_get(url)
        time.sleep(pace)
        if r is None:
            unread.append(url)
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        h1 = soup.select_one("main h1, h1")
        title_tag = soup.title.get_text(strip=True) if soup.title else ""
        if prefer_title and title_tag:
            title = clean(title_tag.split(" | ")[0].split(" - ")[0])
        elif h1 and len(h1.get_text(strip=True)) > 2:
            title = clean(h1.get_text(" ", strip=True))
        elif title_tag:
            title = clean(title_tag.split(" | ")[0].split(" - ")[0])
        else:
            title = clean(url.rstrip("/").rsplit("/", 1)[-1].replace("_en", "").replace("-", " ").title())
        body_txt, body_html = (extract_html(r.text, listing_ok=True) if fetch_bodies else (None, None))
        items.append(Item(body_code=body_code, item_type="topic", title=(title or url)[:title_max],
                          public_url=norm_url(url), creation_date=now, source_kind="html",
                          guid=norm_url(url), body_txt=body_txt, body_html=body_html))
    if unread:
        missed = f"{len(unread)} of {len(items) + len(unread)} topic pages not read: {', '.join(unread)}"
        if not items:
            # Every page refused is a wall (D12: degraded, never failed); anything else has failed.
            refused = {r.split(" HTTP ")[0] for r in _REFUSALS if " HTTP " in r}
            if all(urlsplit(u).netloc in refused for u in unread):
                raise SourceBlocked(missed)
            raise NothingRead(missed)
        note_partial_read(missed)
    return items


# --- generic ECB/ESRB date-indexed <dl> listing scraper --------------------
# ECB-CMS bodies (ECB, ESRB) render listings as <dt>(date) + <dd>(title+link).
# Some index pages are server-rendered; others inject the <dl> client-side
# (use_playwright=True). parse_dl_cards handles either rendered HTML.
def parse_dl_cards(html: str, base: str):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for dd in soup.find_all("dd"):
        a = dd.find("a", href=True)
        if not a:
            continue
        href = a["href"]
        url = norm_url(href if href.startswith("http") else base + href)
        if "/shared/" in url:
            continue
        title = clean(a.get_text(" ", strip=True))
        if not title:
            continue
        dt_node = dd.find_previous_sibling("dt")
        doc_dt = parse_listing_date(dt_node.get_text(" ", strip=True)) if dt_node else None
        out.append((url, title, doc_dt))
    return out


def scrape_dl_listing(body_code: str, item_type: str, pages, base: str, *,
                      use_playwright: bool = False, fetch_bodies: bool = True,
                      settle_ms: int = 6000):
    items = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)

    def _collect(html: str):
        for url, title, doc_dt in parse_dl_cards(html or "", base):
            if url in seen:
                continue
            seen.add(url)
            items.append(Item(body_code=body_code, item_type=item_type, title=title,
                              public_url=url, document_date=doc_dt, creation_date=now,
                              source_kind="html", guid=url))

    if use_playwright:
        from services.scrapers.waf_browser_fetcher import WafBrowserFetcher
        with WafBrowserFetcher(settle_ms=settle_ms, refuse_challenges=True) as f:
            for page in pages:
                res = f.fetch(page, strip_chrome=False)
                _collect(res.html)
    else:
        for page in pages:
            r = http_get(page)
            if r is not None:
                _collect(r.text)

    if fetch_bodies:
        for it in items:
            body_txt, body_html, kind = fetch_detail(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind == "pdf":
                it.source_kind = "pdf"
    return items


# --- generic .xlsx dataset ingestor ----------------------------------------
# Many EU agencies publish a register/database as a downloadable .xlsx whose rows
# are entities (medicines, shortages, varieties, ...). Each row IS the content,
# so no per-row HTTP fetch. Header is auto-detected (the row with the most cells).
def _xlsx_date(val):
    from datetime import date as _date
    if isinstance(val, datetime):
        return val.replace(tzinfo=timezone.utc)
    if isinstance(val, _date):
        return datetime(val.year, val.month, val.day, tzinfo=timezone.utc)
    return parse_listing_date(str(val)) if val else None


def ingest_xlsx_dataset(xlsx_url, body_code, item_type, *,
                        title_cols, url_cols=(), date_cols=(), max_body_cols=40,
                        sheet=None, record_url=None, timeout=180):
    """Build Items from a downloadable .xlsx register.

    title_cols / url_cols / date_cols are ordered lists of header substrings;
    the first match (that is non-empty for the row, for the title) wins.

    sheet      : worksheet name to read (default: the active sheet).
    record_url : canonical dataset URL; when a row has no own URL, the item's
                 public_url is synthesised as ``{record_url}#row=<n>`` so the
                 (body_code, item_type, public_url) UNIQUE constraint holds.
    """
    import io
    try:
        from openpyxl import load_workbook
    except ImportError:
        return []
    try:
        resp = requests.get(xlsx_url, headers={"User-Agent": _UA}, timeout=timeout,
                            allow_redirects=True)
        if resp.status_code != 200:
            return []
    except requests.RequestException:
        return []
    wb = load_workbook(io.BytesIO(resp.content), read_only=True, data_only=True)
    ws = wb[sheet] if (sheet and sheet in wb.sheetnames) else wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    scan = min(15, len(rows))
    hdr_idx = max(range(scan), key=lambda i: sum(1 for c in rows[i] if c is not None))
    header = [str(c).replace("\n", " ").strip() if c is not None else "" for c in rows[hdr_idx]]

    def cols_for(cands):
        out = []
        for cand in cands:
            for i, h in enumerate(header):
                if cand.lower() in h.lower() and i not in out:
                    out.append(i)
        return out

    title_idxs = cols_for(title_cols)
    url_idxs = cols_for(url_cols)
    date_idxs = cols_for(list(date_cols) + ["date"])
    now = datetime.now(timezone.utc)
    items, seen = [], set()
    for rownum, row in enumerate(rows[hdr_idx + 1:]):
        title = None
        for ti in title_idxs:
            if ti < len(row) and row[ti] not in (None, ""):
                title = clean(str(row[ti]).strip())
                if title:
                    break
        if not title:
            # fallback: first non-empty text cell whose header is not a url/date
            for i, h in enumerate(header):
                if i < len(row) and isinstance(row[i], str) and row[i].strip() \
                        and "url" not in h.lower() and "date" not in h.lower():
                    title = clean(row[i].strip())
                    if title:
                        break
        if not title:
            continue
        url = None
        for ui in url_idxs:
            if ui < len(row) and row[ui]:
                url = str(row[ui]).strip()
                break
        if not url and record_url:
            # no per-row URL: synthesise a unique one so the UNIQUE constraint holds
            url = f"{record_url}#row={rownum + 1}"
        guid = url or f"{item_type}:{title}:{rownum}"
        if guid in seen:
            continue
        seen.add(guid)
        doc_dt = None
        for di in date_idxs:
            if di < len(row):
                doc_dt = _xlsx_date(row[di])
                if doc_dt:
                    break
        lines = []
        for i, h in enumerate(header[:max_body_cols]):
            if h and i < len(row) and row[i] not in (None, "") and "url" not in h.lower():
                lines.append(f"{h}: {str(row[i]).strip()}")
        body_txt = clean("\n".join(lines)) or None
        body_html = clean("<ul>" + "".join(f"<li>{l}</li>" for l in lines) + "</ul>") if lines else None
        summary = clean(" | ".join(lines[:4])) if lines else None
        items.append(Item(body_code=body_code, item_type=item_type, title=title,
                          public_url=norm_url(url) if url else None,
                          summary=summary, body_txt=body_txt, body_html=body_html,
                          document_date=doc_dt, creation_date=now,
                          source_kind="dataset", guid=guid))
    return items

# --- Multilingual dateline parsing -------------------------------------------
# Press-release PDFs open with a dateline -- "22 May 2014, Barcelona",
# "Barcelone, le 22 mai 2014", "Barcelona, 17 de marc de 2014" -- which is the
# publisher's own statement of the publication date and the only date carrier some
# bodies expose. f4e publishes 157 press releases as PDFs with no date anywhere in
# the listing markup, no <time>, and no date in the link text.
#
# Six languages, matching what Brubru supports (EN, FR, ES, CA, IT, NL) plus DE,
# because F4E publishes German copies too. Accent-folded so "marc"/"marc" and
# "Marz"/"Marz" both resolve.
_DATELINE_MONTHS: dict[str, int] = {}
for _i, _names in enumerate((
    ("january", "januar", "janvier", "enero", "gener", "gennaio", "januari", "jan"),
    ("february", "februar", "fevrier", "febrero", "febrer", "febbraio", "februari", "feb"),
    ("march", "marz", "mars", "marzo", "marc", "maart", "mar"),
    ("april", "avril", "abril", "aprile", "apr"),
    ("may", "mai", "mayo", "maig", "maggio", "mei"),
    ("june", "juni", "juin", "junio", "juny", "giugno", "jun"),
    ("july", "juli", "juillet", "julio", "juliol", "luglio", "jul"),
    ("august", "aout", "agosto", "agost", "augustus", "aug"),
    ("september", "septembre", "septiembre", "setembre", "settembre", "sep", "sept"),
    ("october", "oktober", "octobre", "octubre", "ottobre", "oct", "okt"),
    ("november", "novembre", "noviembre", "novembre", "nov"),
    ("december", "dezember", "decembre", "diciembre", "desembre", "dicembre", "december", "dec", "dez"),
), start=1):
    for _n in _names:
        _DATELINE_MONTHS[_n] = _i

# "22 May 2014" / "le 22 mai 2014" / "17 de marc de 2014" / "22. Mai 2014"
_DATELINE = re.compile(
    r"\b(\d{1,2})\s*\.?\s*(?:de\s+|d'|dei\s+)?"
    r"([A-Za-z\u00C0-\u024F]{3,12})\.?"
    r"\s*(?:de\s+|del\s+|dell'|)\s*(\d{4})\b",
    re.I | re.U,
)


def _fold(t: str) -> str:
    """Strip accents so month tables need one spelling per language, not four."""
    return "".join(c for c in unicodedata.normalize("NFKD", t)
                   if not unicodedata.combining(c)).lower()


def extract_dateline_date(text: str, *, window: int = 400) -> Optional[datetime]:
    """First plausible day-precision date in the opening `window` chars of `text`.

    Scoped to the opening deliberately: a press release states its own date at the
    top, while the body may quote other years ("the 2035 target", "since 1998") and
    a whole-document scan would pick those up. Returns None rather than a guess --
    an undated row is honest, a wrong date is not (feedback_backfill_no_hallucination).
    """
    if not text:
        return None
    head = text[:window]
    for m in _DATELINE.finditer(head):
        day, name, year = m.group(1), _fold(m.group(2)), m.group(3)
        month = _DATELINE_MONTHS.get(name)
        if not month:
            continue
        try:
            dt = datetime(int(year), month, int(day), tzinfo=timezone.utc)
        except ValueError:
            continue
        # Same guards as extract_item_date: no future news, nothing pre-1990.
        if dt > datetime.now(timezone.utc) + timedelta(days=1):
            continue
        if dt.year < 1990:
            continue
        return dt
    return None


# Eight-digit date runs in a filename: Press_release_20070628_english.pdf,
# Press_release_TB06_ES_070420151200.pdf. Language-independent, which is why it
# backs up the dateline parser rather than the reverse -- F4E publishes copies in
# Finnish and other languages whose month names no table here covers.
# F4E appends a 4-digit time to most filenames -- `..._070420151200.pdf` is
# 07/04/2015 + 1200 -- so an 8-digit run is frequently EMBEDDED in a 12-digit one.
# An `(?<!\d)(\d{8})(?!\d)` pattern therefore matched none of them: 17 of the 21
# f4e rows still undated after the first pass failed for exactly this reason.
# Longest-first, so the 12-digit form is tried before its 8-digit prefix.
_URL_RUNS = re.compile(r"(?<!\d)(\d{12}|\d{8})(?!\d)")
_URL_FORMATS = {12: ("%d%m%Y%H%M", "%Y%m%d%H%M"), 8: ("%Y%m%d", "%d%m%Y")}


def extract_url_date(url: str, *, prefer: Optional[datetime] = None) -> Optional[datetime]:
    """A date embedded in the URL/filename, read as YYYYMMDD then DDMMYYYY.

    `prefer` is a partial date already read from the document itself (typically a
    dateline missing its year). When given, the interpretation landing closest to it
    wins, which resolves the genuinely ambiguous filenames -- one F4E release is
    published at `..._240320151200_080420151200.pdf`, carrying two date runs.

    Returns None when nothing parses to a plausible date. A filename is weaker
    evidence than the document's own dateline, so it is only ever a fallback.
    """
    if not url:
        return None
    now = datetime.now(timezone.utc)
    cands: list[datetime] = []
    for run in _URL_RUNS.findall(url):
        for fmt in _URL_FORMATS[len(run)]:
            try:
                dt = datetime.strptime(run, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if dt.year < 1990 or dt > now + timedelta(days=1):
                continue
            cands.append(dt)
    if not cands:
        return None
    if prefer is not None:
        # Closest to the document's own partial date, so a two-date filename cannot
        # pick the wrong run. Compare DAY-OF-YEAR, not absolute days: a yearless
        # dateline is anchored to an assumed year, and measuring against that let
        # the year dominate -- for `..._240320151200_080420151200.pdf` with a
        # "26 March" dateline it chose 8 April over 24 March.
        def _md_gap(d: datetime) -> int:
            same_year = prefer.replace(year=d.year)
            return abs((d - same_year).days)
        return min(cands, key=_md_gap)
    return min(cands)


def extract_dateline_or_url_date(text: str, url: str) -> tuple[Optional[datetime], str]:
    """(date, provenance). The document's own dateline first, the filename second.

    Provenance is returned rather than inferred later so a consumer can tell a date
    the publisher printed on the page from one read off a filename.
    """
    d = extract_dateline_date(text)
    if d is not None:
        # Cross-validate against the filename when it also carries one. A large
        # disagreement means one of the two is a misparse; keep the dateline (the
        # document's own statement) and say so.
        u = extract_url_date(url, prefer=d)
        if u is not None and abs((u - d).days) > 120:
            return d, "dateline_url_disagree"
        return d, "dateline"
    # No usable dateline: try day+month without a year, then the filename alone.
    m = re.search(r"\b(\d{1,2})\s*\.?\s*(?:de\s+|d')?([A-Za-z\u00C0-\u024F]{3,12})\b",
                  (text or "")[:200])
    partial = None
    if m and _DATELINE_MONTHS.get(_fold(m.group(2))):
        # The year here is a placeholder only: extract_url_date compares month/day.
        partial = datetime(2000, _DATELINE_MONTHS[_fold(m.group(2))],
                           min(int(m.group(1)), 28), tzinfo=timezone.utc)
    u = extract_url_date(url, prefer=partial)
    if u is not None:
        if partial is not None:
            # Best of both: the DAY AND MONTH the document prints, the YEAR only
            # the filename knows. Taking the filename wholesale lost two days on
            # the F4E/DAHER release -- filename 24 March, dateline "26 March".
            try:
                return (datetime(u.year, partial.month, partial.day,
                                 tzinfo=timezone.utc), "dateline_day_url_year")
            except ValueError:
                pass
        return u, "url_filename"
    return None, "none"


# --- last resort: the ONLY date on the page ---------------------------------
# Deliberately NOT part of _ITEM_DATE_CARRIERS. A date in running text is not
# self-describing -- the SESAR Innovation Days page carries an EVENT date twice in
# its body, and a page-wide scan would have stored that as the publication date. So
# this is opt-in per body, for pages that expose no carrier at all.
#
# The safety is the refusal, not the match: it answers only when the whole page
# contains exactly ONE distinct date. Two dates mean the page is ambiguous and it
# declines; zero means there is nothing to find. Measured across chips-ju and satcen
# item pages on 9 Sep 2026: 5 of 6 carried exactly one, the sixth carried none.
_TEXT_DATE_RE = re.compile(
    r"\b(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September"
    r"|October|November|December)\s+\d{4})\b", re.I)


def sole_text_date(html: str, *, today: datetime | None = None):
    """(datetime, "sole_text_date") when the page's text holds exactly one date.

    Returns (None, None) when there are none, when there are two or more, or when the
    one found fails the same sanity bounds every other carrier applies.
    """
    if not html:
        return None, None
    text_only = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    found = {m.group(1) for m in _TEXT_DATE_RE.finditer(text_only)}
    if len(found) != 1:
        return None, None
    dt = parse_listing_date(found.pop())
    if dt is None:
        return None, None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    today = today or datetime.now(timezone.utc)
    if not (datetime(1990, 1, 1, tzinfo=timezone.utc) <= dt <= today + timedelta(days=1)):
        return None, None
    return dt, "sole_text_date"


# --- EDPS / EDPB press-release dateline -------------------------------------------
# EDPS press releases print their official date in a fixed template block, just
# before the "Background information" boilerplate:
#
#     PRESS RELEASE  EDPS/2025/10  Brussels, 24 October 2025
#
# and joint EDPB-EDPS releases open with "Brussels, 12 March 2026 -". The opening
# lines are NOT the date: the Entry/Exit System release opens "entered into operation
# on 12 October 2025" and is dated 24 October; the UN Convention release opens "On
# 4 September 2025, the EDPS issued an Opinion" and is dated 9 September. So this
# anchors on the Brussels token, never on position.
#
# PDF extraction splits glyphs -- "Brusse ls", "1 2 March", "202 5" -- so the token is
# matched space-tolerantly and the 40 characters after it are read with ALL
# whitespace removed. Verified against the raw text on 11 Sep 2026: "1 2 March 2026"
# is day 12 (not a page number fused onto "2"), and a plain contiguous date scan
# truncated it to 2 March.
#
# Two refusals make that safe:
#   * more than one distinct Brussels date -> refuse, the document is ambiguous;
#   * the date must fall in the Drupal upload-folder month (/system/files/YYYY-MM/),
#     which the CMS stamps at upload and the text cannot influence. All 18 resolved
#     EDPS rows passed it; a fused digit that moved the day across a month boundary,
#     or a wrong year, is refused rather than stored.
# Joint EDPB-EDPS releases sometimes print NO year ("Brussels, 21 January -"). The day
# and month are then taken from the document and the year from the upload folder, but
# only when the dateline MONTH equals the folder month -- otherwise a "28 December"
# release uploaded in January would be stored a year out. Verified on 11 Sep 2026
# against the EDPB's own pages: 21 January 2026 and 11 February 2026, both matching.
#
# Deliberately NOT a resolver on the EDPB page's article-date metadata. For the NIS2 /
# Cybersecurity Act release that field reads 19 May 2026 while the release text on the
# same EDPB page, the EDPS PDF and the March upload folder all say 19 March 2026. The
# document's printed dateline outranks a CMS field that can record a later edit.
_BRUSSELS_TOKEN_RE = re.compile(r"B\s*r\s*u\s*s\s*s\s*e\s*l\s*s\s*,?", re.I)
_STRIPPED_DAY_MONTH_YEAR_RE = re.compile(r"^(\d{1,2})([A-Za-z]{3,9})(\d{4})")
_UPLOAD_FOLDER_MONTH_RE = re.compile(r"/system/files/(\d{4})-(\d{2})/")
# Day + an explicit month NAME with no year after it. Month names are spelled out
# (longest first) rather than [A-Za-z]{3,9}, because the stripped tail runs straight
# into the next word -- "21January-TheEuropean" -- and a greedy letter class would
# swallow "JanuaryTh".
_STRIPPED_DAY_MONTH_ONLY_RE = re.compile(
    r"^(\d{1,2})(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")", re.I)


def extract_brussels_dateline(text: str, url: str = "") -> tuple[Optional[datetime], str]:
    """(date, provenance) from a `Brussels, <day> <Month> <year>` dateline.

    Provenance on success is `brussels_dateline` (the document printed day, month and
    year) or `brussels_dateline_day_folder_year` (yearless dateline, year from the
    upload folder, months agreeing). On refusal it names the reason -- `none`,
    `brussels_dateline_multi`, `brussels_dateline_out_of_bounds`,
    `brussels_dateline_folder_mismatch`, `brussels_dateline_yearless_month_mismatch`
    or `brussels_dateline_yearless_unanchored` -- so a backfill can count why rows
    stayed undated instead of reporting a bare miss.
    """
    if not text:
        return None, "none"
    found: set[datetime] = set()
    yearless: set[tuple[int, int]] = set()          # (month, day)
    for m in _BRUSSELS_TOKEN_RE.finditer(text):
        tail = re.sub(r"\s+", "", text[m.end():m.end() + 40])
        d = _STRIPPED_DAY_MONTH_YEAR_RE.match(tail)
        if d and _MONTHS.get(d.group(2).lower()):
            try:
                found.add(datetime(int(d.group(3)), _MONTHS[d.group(2).lower()],
                                   int(d.group(1)), tzinfo=timezone.utc))
            except ValueError:
                pass
            continue
        y = _STRIPPED_DAY_MONTH_ONLY_RE.match(tail)
        if y:
            yearless.add((_MONTHS[y.group(2).lower()], int(y.group(1))))
    if len(found) > 1:
        return None, "brussels_dateline_multi"
    folder = _UPLOAD_FOLDER_MONTH_RE.search(url or "")
    if found:
        dt, prov = found.pop(), "brussels_dateline"
    elif len(yearless) == 1 and folder:
        month, day = yearless.pop()
        if month != int(folder.group(2)):
            return None, "brussels_dateline_yearless_month_mismatch"
        try:
            dt = datetime(int(folder.group(1)), month, day, tzinfo=timezone.utc)
        except ValueError:
            return None, "none"
        prov = "brussels_dateline_day_folder_year"
    elif yearless:
        # Several yearless datelines, or one with no upload folder to anchor a year.
        return None, "brussels_dateline_yearless_unanchored"
    else:
        return None, "none"
    if dt.year < 1990 or dt > datetime.now(timezone.utc) + timedelta(days=1):
        return None, "brussels_dateline_out_of_bounds"
    if folder and (dt.year, dt.month) != (int(folder.group(1)), int(folder.group(2))):
        return None, "brussels_dateline_folder_mismatch"
    return dt, prov
