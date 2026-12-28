"""EU general publications from Cellar (works of resource type PUB_GEN).

Two questions are asked, each as the union of repeated runs (Cellar answers the same
query with different row counts, see services/sync/cellar_union):

* a document-date window, which is how months are reconciled and backfilled;
* works modified since a moment, which is how late corrections arrive.

Nothing here removes anything: a publication Cellar did not return is not gone.
Feeds eu_general_publications (migration 114).
"""

from __future__ import annotations

import html as _html
import logging
import re
from datetime import date, datetime
from typing import Optional

from services.sync import cellar_union as cu

logger = logging.getLogger(__name__)

DETAIL = "https://op.europa.eu/en/publication-detail/-/publication/{uuid}"
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_PUB_GEN = "<http://publications.europa.eu/resource/authority/resource-type/PUB_GEN>"
_ENG = "<http://publications.europa.eu/resource/authority/language/ENG>"

# Never aggregate in Cellar: MIN(?d) under GROUP BY returned wrong dates at random (27 Dec 2026,
# 125 to 162 of 477 works for October; works from 1996 dated 2026-12-15 on the modified-since path),
# and MIN(?t) picked a Bulgarian title. Dates and titles are two plain DISTINCT reads; the choice
# is made here. The title's language tag ranks it (English, then untagged, then multilingual): a
# strict LANG = "en" filter would drop works whose English title is tagged "fr" or "mul" (5 of 478
# in October 2026).
_QUERY = cu.PREFIXES + (
    "SELECT DISTINCT ?w {columns} WHERE {{\n"
    f" ?w cdm:work_has_resource-type {_PUB_GEN} .\n"
    f" ?e cdm:expression_belongs_to_work ?w ; cdm:expression_uses_language {_ENG} ; cdm:expression_title ?t .\n"
    " {where}\n}}"
)


def _best_title(found: list[tuple[str, str]]) -> str:
    """The title among a work's (language tag, title) pairs."""
    rank = {"en": 0, "": 1, "mul": 2}
    return min(found, key=lambda p: (rank.get(p[0].split("-")[0], 3), p[1]))[1]


def _date(s) -> Optional[date]:
    """A date-only value stays that calendar day: no time zone is applied to it."""
    m = _ISO.match(s or "")
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _rows(bindings: list[dict]) -> list[dict]:
    out = []
    for b in bindings:
        w, title = b.get("w"), (b.get("title") or "").strip()
        if not w or not title:
            continue
        uuid = w.rstrip("/").split("/")[-1]
        row = {
            "publication_id": uuid, "cellar_uri": w, "title": title[:1000],
            "publication_date": _date(b.get("date")), "public_url": DETAIL.format(uuid=uuid),
            "source_url": w,
        }
        row["body_txt"], row["body_html"] = _body(row)
        out.append(row)
    return out


def _union(columns: str, where: str, key: str, ask) -> list[dict]:
    try:
        return cu.union_select(_QUERY.format(columns=columns, where=where), ("w", key), ask=ask)
    except cu.UnstableAnswer as exc:
        # The union is a lower bound, and this feed only adds and updates, so it is safe.
        logger.warning("[WARN] Cellar answer did not settle (%s); using the %d rows seen", exc, len(exc.rows))
        return exc.rows


def _ask(where: str, ask) -> list[dict]:
    dates: dict[str, list] = {}
    for b in _union("?d", where, "d", ask):
        dates.setdefault(b.get("w"), []).append(b.get("d") or "")
    titles: dict[str, list] = {}
    for b in _union("?t (LANG(?t) AS ?l)", where, "t", ask):
        if (b.get("t") or "").strip():
            titles.setdefault(b.get("w"), []).append((b.get("l") or "", b["t"].strip()))
    # A work the date read did not return is left for the next run: it must not be written dateless.
    return _rows([{"w": w, "title": _best_title(found), "date": min(filter(None, dates[w]), default=None)}
                  for w, found in titles.items() if w in dates])


def fetch_window(start: date, end: date, *, ask=cu.post_query) -> list[dict]:
    """Publications whose document date lies in [start, end]."""
    return _ask(
        f' ?w cdm:work_date_document ?d . FILTER(?d >= "{start.isoformat()}"^^xsd:date '
        f'&& ?d <= "{end.isoformat()}"^^xsd:date)', ask)


def fetch_modified(since: datetime, *, ask=cu.post_query) -> list[dict]:
    """Publications Cellar modified since `since` (UTC), whatever their document date."""
    stamp = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    return _ask(
        " ?w cmr:lastModificationDate ?m . OPTIONAL { ?w cdm:work_date_document ?d . }"
        f' FILTER(?m >= "{stamp}"^^xsd:dateTime)', ask)


def _body(r: dict) -> tuple:
    """The short stand-in body until fetch_general_publication_bodies.py reads the PDF."""
    lines = [r["title"], "EU general publication (Publications Office of the European Union)."]
    if r.get("publication_date"):
        lines.append(f"Date: {r['publication_date'].isoformat()}")
    lines.append(f"Read / download: {r['public_url']}")
    txt = "\n".join(lines)
    html = (f"<article><h2>{_html.escape(r['title'])}</h2>"
            f"<p>EU general publication (Publications Office of the European Union).</p>"
            + (f"<p><strong>Date:</strong> {r['publication_date'].isoformat()}</p>" if r.get("publication_date") else "")
            + f'<p><a href="{_html.escape(r["public_url"])}">Read / download</a></p></article>')
    return txt, html
