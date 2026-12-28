"""European Chemicals Agency database — REACH Candidate List of Substances of
Very High Concern (SVHC). Backs /api/v2/echa/candidate-list.

The Candidate List is the set of substances of very high concern that may be
placed on the Authorisation List under REACH. ECHA publishes it on a Liferay
portlet behind a legal-notice gate; the table is paginated 50 rows per page.
We read it plainly (no browser, nothing accepted on our behalf), one row
per substance: name, EC and CAS numbers, date of inclusion, the reason for
inclusion (SVHC property) and the substance-information link. Row IS the content.
"""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone

from services.scrapers.agency_consultations import _degraded, _fetch
from services.scrapers.economy_common import Item, SourceBlocked, clean

_URL = "https://echa.europa.eu/candidate-list-table"
_SUBSTANCE = "https://echa.europa.eu/substance-information/-/substanceinfo/{sid}"
_ROW = re.compile(
    r'id="_disslists_WAR_disslistsportlet_dislistSearchResultVOsSearchContainer_\d+"')


def _txt(x: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", x)).strip()


def _parse_date(d: str) -> datetime | None:
    d = (d or "").strip()
    for fmt in ("%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(d, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _parse_rows(html: str, now: datetime) -> list[Item]:
    items: list[Item] = []
    for seg in _ROW.split(html)[1:]:
        seg = seg.split("</tr>")[0]
        cells = [_txt(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", seg, re.S)]
        if not cells or not cells[0] or cells[0] == "-":
            continue
        name = cells[0]
        ec = cells[1] if len(cells) > 1 else ""
        cas = cells[2] if len(cells) > 2 else ""
        date_s = cells[3] if len(cells) > 3 else ""
        reason = cells[4] if len(cells) > 4 else ""
        decision = cells[5] if len(cells) > 5 else ""
        href = re.search(r"substanceinfo/([0-9.]+)", seg)
        sid = href.group(1) if href else None
        url = _SUBSTANCE.format(sid=sid) if sid else f"{_URL}#{ec or name}"
        ec_clean = ec if ec and ec != "-" else ""
        cas_clean = cas if cas and cas != "-" else ""
        lines = [f"SVHC: {name}",
                 f"EC number: {ec_clean}" if ec_clean else "",
                 f"CAS number: {cas_clean}" if cas_clean else "",
                 f"Date of inclusion: {date_s}" if date_s and date_s != "-" else "",
                 f"Reason for inclusion: {reason}" if reason and reason != "-" else "",
                 f"Decision: {decision}" if decision and decision != "-" else ""]
        lines = [l for l in lines if l]
        items.append(Item(
            body_code="echa", item_type="svhc_substance",
            title=clean(name)[:120], public_url=url,
            summary=clean(" | ".join(x for x in [ec_clean, cas_clean, reason] if x)) or clean(name)[:120],
            body_txt=clean("\n".join(lines)),
            body_html=clean("<ul>" + "".join(f"<li>{l}</li>" for l in lines) + "</ul>"),
            document_date=_parse_date(date_s), creation_date=now,
            source_kind="echa_candidate_list", guid=sid or (ec_clean or name)))
    return items


_NEXT = re.compile(r'<a[^>]+href="([^"]*_cur=\d+[^"]*)"[^>]*>\s*(?:<[^>]+>\s*)*Next\b', re.S)


def ingest_echa_candidate_list(*, fetch_bodies: bool = True, max_pages: int = 12, **_) -> list[Item]:
    """Read plainly under our own name (D12, B103). A refusal, a challenge or the legal-notice page
    in place of the table is a wall (SourceBlocked): no challenge is run and no notice accepted."""
    now = datetime.now(timezone.utc)
    out: dict[str, Item] = {}
    url = _URL
    for _page in range(max_pages):
        try:
            content = _fetch(url)
        except SourceBlocked as exc:
            if not out:
                raise
            _degraded(f"echa candidate list: page {_page + 1} not read ({exc}); {len(out)} read before it")
            break
        new = 0
        for it in _parse_rows(content, now):
            if it.guid not in out:
                out[it.guid] = it
                new += 1
        if not out:
            if "legal notice" in content.lower():
                raise SourceBlocked("echa candidate list: a legal notice to accept stands before the table")
            raise RuntimeError("ECHA candidate list parsed to 0 substances: a layout change")
        nxt = _NEXT.search(content)
        if not nxt or not new:
            break
        url = html.unescape(nxt.group(1))
    return list(out.values())
