"""
Europe's Rail JU (api_euratom_ju.md). /api/v2/europes-rail.

rail-research.europa.eu is a WordPress/Elementor site: news comes from its own WordPress
REST API (never a browser: D12, B151), the about and reference pages are plain HTML.
Source map:
  - news  : /wp-json/wp/v2/posts — /latest-news/ and /press-releases/ posts.
  - topic : about, members, governance, projects, pillars and reference-document pages.

Europe's Rail is the EU Joint Undertaking that funds research and innovation to
deliver an integrated European railway network (succeeding Shift2Rail). Reads from
economy_items (body row seeded by migration 189); 5 mandatory datapoints. Scope:
read:economy. No LLM is used.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from services.scrapers.economy_common import (
    Item, clean, norm_url, fetch_detail_dated, snapshot_topics,
    http_get, error_body_reason,
)

_BASE = "https://rail-research.europa.eu"
_TOPIC_PATHS = [
    "/about-europes-rail/",
    "/about-europes-rail/europes-rail-ju-members/",
    "/about-europes-rail/europes-rail-structure-of-governance/",
    "/rail-projects",
    "/solutions-catalogue",
    "/shift2rail-projects/",
    "/innovation-pillar/",
    "/system_pillar/",
    "/about-deployment-group/",
    "/participate/call-for-proposals/",
    "/about-europes-rail/europes-rail-reference-documents/europes-rail-key-documents/",
    "/about-europes-rail/europes-rail-reference-documents/europes-rail-annual-activity-report/",
    "/about-europes-rail/europes-rail-reference-documents/europes-rail-annual-work-plan-and-budget/",
]


# EU-Rail runs WordPress and exposes the REST API, which is a far better source than
# rendering the listing (measured 8 September 2026):
#
#   * DISCOVERY: the Playwright listing yielded ONE item, against 17 rows already in
#     the store and `x-wp-total: 528` posts actually published. The rendered page is
#     anchor-tags-only and the selector was finding almost nothing.
#   * DATE: every post carries `date_gmt`, authoritative and needing no extraction.
#   * NO BROWSER: one HTTP call replaces a Chromium launch, which matters on a
#     memory-constrained machine (feedback_mac_has_8gb_never_fan_out_local_workers).
#
# The BODY still comes from the item page, deliberately. `content.rendered` is
# unreliable here: some posts return raw Divi page-builder shortcodes
# (`[et_pb_section fb_built="1" ...]`) rather than prose, and storing that as body_txt
# is the same class of defect as storing a 404 page. `error_body_reason` now rejects
# page-builder markup, and fetch_detail_dated gets clean text from the rendered page.
# Which WP URL sections are news, and what each maps to on the v2 contract. Anything
# not listed here is deliberately dropped rather than mislabelled as news.
_RAIL_KIND_BY_PATH = {
    "latest-news": "news",
    "press-releases": "press_release",
}


def _rail_section(url: str) -> str:
    m = re.match(r"^https?://[^/]+/([^/]+)/", url or "")
    return m.group(1) if m else ""


_WP_POSTS = f"{_BASE}/wp-json/wp/v2/posts"
_WP_FIELDS = "id,date_gmt,link,title"


def _wp_posts(per_page: int, max_pages: int) -> list[dict]:
    import json as _json
    out: list[dict] = []
    for page in range(1, max_pages + 1):
        url = (f"{_WP_POSTS}?per_page={per_page}&page={page}"
               f"&_fields={_WP_FIELDS}&orderby=date&order=desc")
        r = http_get(url)
        if r is None:
            break
        try:
            batch = _json.loads(r.text)
        except Exception:  # noqa: BLE001
            break
        if not isinstance(batch, list) or not batch:
            break
        out.extend(batch)
        if len(batch) < per_page:
            break
    return out


def ingest_rail_news(*, fetch_bodies: bool = True, per_page: int = 50,
                     max_pages: int = 1, **_) -> list[Item]:
    """News from the WordPress REST API. Nothing from it is a failure of the run, never a
    quiet zero."""
    import html as _html
    from datetime import datetime as _dt

    posts = _wp_posts(per_page, max_pages)
    if not posts:
        raise RuntimeError("rail news: the WordPress API gave no post")

    now = datetime.now(timezone.utc)
    items: list[Item] = []
    seen: set[str] = set()
    for p in posts:
        link = norm_url((p.get("link") or "").strip())
        if not link or link in seen:
            continue
        # The WP `posts` collection is NOT all news. Measured on page 1 of 50:
        # 42 /latest-news/, 2 /press-releases/, 5 /procurement-opportunities/ and
        # 1 /publications/. Procurement notices are tenders and belong to the tender
        # surface; a publication is a document. Admitting them would put six
        # non-news rows in the news feed and create a second home for facts that
        # already have one, which is what the /news/all union exists to avoid.
        kind = _RAIL_KIND_BY_PATH.get(_rail_section(link))
        if kind is None:
            continue
        seen.add(link)
        title = clean(_html.unescape((p.get("title") or {}).get("rendered") or ""))
        if not title:
            continue
        doc_dt = None
        raw = (p.get("date_gmt") or "").strip()
        if raw:
            try:
                doc_dt = _dt.fromisoformat(raw).replace(tzinfo=timezone.utc)
            except ValueError:
                doc_dt = None
        items.append(Item(body_code="rail", item_type=kind, title=title[:300],
                          public_url=link, document_date=doc_dt, creation_date=now,
                          source_kind="html", guid=link))
    if fetch_bodies:
        for it in items:
            body_txt, body_html, kind, doc_dt, _c = fetch_detail_dated(it.public_url)
            reason = error_body_reason(body_txt)
            if reason:
                print(f"[rail] discarding body for {it.public_url}: {reason}")
            else:
                it.body_txt, it.body_html = body_txt, body_html
            if it.document_date is None and doc_dt is not None:
                it.document_date = doc_dt
    return items


def ingest_rail_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return snapshot_topics("rail", _BASE, _TOPIC_PATHS, fetch_bodies=fetch_bodies)
