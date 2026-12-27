#!/usr/bin/env python3
"""MEP declaration documents for /api/v2/parliament/mep-declarations.

Adds one item per document next to the one-item-per-Member page links the economy sync
already writes (those rows are not touched, so their ids keep resolving):

  * conflict-of-interest declarations: EP Open Data /meps-declarations, the signed PDF;
  * financial-interest declarations: not in EP Open Data. The PDF links are read from each
    Member's declarations page on the Parliament website with a plain browser. At most 40
    pages a run; the first page that answers with a check ends the reading and the run is
    recorded degraded.

Dry run by default.

    python3.12 scripts/sync_mep_declarations_documents.py                 # dry run
    python3.12 scripts/sync_mep_declarations_documents.py --apply
    python3.12 scripts/sync_mep_declarations_documents.py --apply --all-years
"""
from __future__ import annotations

import argparse
import html
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import _ep_open_data as epod  # noqa: E402
from services.scrapers import parliament_browser  # noqa: E402
from services.scrapers.economy_common import Item, clean  # noqa: E402

FIRST_YEAR = 2024  # start of the 10th term
BODY, ITEM_TYPE = "parliament", "mep_declaration"
_DPI_PDF = re.compile(r"/mep-documents/DPI/(\d+)/([0-9a-f-]+)_(\d+)\.pdf", re.I)
_LINK = re.compile(r'<a\b[^>]*?href="([^"]+)"[^>]*>(.*?)</a>', re.S | re.I)
_DMY = re.compile(r"(\d{2})-(\d{2})-(\d{4})")


def _day(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, tzinfo=timezone.utc)


def _item(*, guid, title, url, lines, document_date, source_kind) -> Item:
    lines = [clean(x) for x in lines if x]
    return Item(
        body_code=BODY, item_type=ITEM_TYPE, guid=guid, title=clean(title)[:300], public_url=url,
        summary=" | ".join(lines[:3]), body_txt="\n".join(lines),
        body_html="<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in lines) + "</ul>",
        document_date=document_date, creation_date=datetime.now(timezone.utc),
        source_kind=source_kind)


def conflict_item(doc: dict) -> Item | None:
    """One EP Open Data conflict-of-interest declaration; None without an id, date or PDF."""
    ident, when = doc.get("identifier"), doc.get("document_date")
    pdfs, titles = {}, {}
    for expr in doc.get("is_realized_by") or []:
        lang = str(expr.get("id", "")).rsplit("/", 1)[-1]
        titles.update(expr.get("title") or {})
        for man in expr.get("is_embodied_by") or []:
            path = man.get("is_exemplified_by") or ""
            if path.endswith(".pdf"):
                pdfs[lang] = path
    if not (ident and when and pdfs):
        return None
    path = pdfs.get("en") or sorted(pdfs.items())[0][1]
    url = f"https://data.europarl.europa.eu/{path.lstrip('/')}"
    title = (doc.get("title_dcterms") or {}).get("en") or titles.get("en") or ident
    part = next((p for p in doc.get("workHadParticipation") or []), {})
    capacity = (part.get("inCapacityOf") or {}).get("capacityActivityLabel")
    aware = doc.get("awarenessOfConflict")
    return _item(
        guid=ident, title=title, url=url, source_kind="ep_od_dci",
        document_date=_day(*map(int, when[:10].split("-"))),
        lines=[title,
               f"Date: {when[:10]}",
               None if aware is None else
               ("The Member declared a conflict of interest." if aware
                else "The Member declared no awareness of a conflict of interest."),
               f"Activity: {' '.join(capacity.split())}" if capacity else None,
               f"Signed declaration (PDF): {url}"])


def conflict_items(years) -> list[Item]:
    items: dict[str, Item] = {}
    for year in years:
        offset = 0
        while True:
            # A page can hold fewer rows than asked while more follow, so only an empty
            # page ends the year.
            rows = epod.get_data("/meps-declarations", year=year, limit=500, offset=offset)
            if not rows:
                break
            for doc in rows:
                item = conflict_item(doc)
                if item:
                    items[item.guid] = item
            offset += 500
    return list(items.values())


def financial_items(mid: str, name: str, links: list[tuple[str, str]]) -> list[Item]:
    """The financial-interest PDFs among a declarations page's (label, href) links."""
    out = []
    for label, href in links:
        m = _DPI_PDF.search(href or "")
        if not m:
            continue
        label = " ".join((label or "").split())
        d = _DMY.search(label)
        kind = re.sub(r"\s*-\s*\d{2}-\d{2}-\d{4}.*$", "", label) or "Declaration"
        when = _day(int(d[3]), int(d[2]), int(d[1])) if d else None
        out.append(_item(
            guid=f"DPI-{mid}-{m[2]}", url=href, source_kind="ep_dpi_pdf", document_date=when,
            title=f"{name} - declaration of financial interests ({kind}{', ' + d[0] if d else ''})",
            lines=[f"Member of the European Parliament: {name}",
                   f"Declaration of private (financial) interests: {kind}",
                   f"Date: {when.date().isoformat()}" if when else None,
                   f"The declaration text is in the PDF: {href}"]))
    return out


MAX_PAGES = 40  # per run


def read_member_pages(members: list[tuple[str, str, str]]) -> tuple[list[Item], int, str | None]:
    """(items, pages read, why the source is walled). Stops at the first check."""
    items, read = [], 0
    for mid, name, url in members:
        try:
            page = parliament_browser.get_page(url)
        except parliament_browser.Walled as exc:
            return items, read, str(exc)
        except Exception as exc:  # noqa: BLE001  a missing or slow page: counted, the run goes on
            print(f"[INFO] no declaration read for {mid}: {type(exc).__name__}")
            continue
        read += 1
        links = [(re.sub(r"<[^>]+>", " ", text), urljoin(url, html.unescape(href)))
                 for href, text in _LINK.findall(page)]
        items += financial_items(mid, name, links)
    return items, read, None


def rotating_slice(members: list, size: int, on: date) -> list:
    if size >= len(members):
        return members
    start = (on.toordinal() * size) % len(members)
    return (members + members)[start:start + size]


def stored_members(cur) -> list[tuple[str, str, str]]:
    """(person id, name, declarations page) from the rows the economy sync writes."""
    cur.execute("SELECT guid, title, public_url FROM economy_items WHERE body_code = %s AND item_type = %s "
                "AND source_kind = 'ep_meps' ORDER BY public_url LIMIT 2000", (BODY, ITEM_TYPE))
    seen = {}
    for guid, title, url in cur.fetchall():
        if guid and url.endswith("/declarations"):
            seen[guid] = (guid, re.sub(r" - declaration of financial interests$", "", title), url)
    return [seen[k] for k in sorted(seen)]


def upsert(conn, items: list[Item]) -> int:
    from psycopg2.extras import execute_values

    from scripts.sync_economy import _UPSERT_BATCH

    rows = [(i.body_code, i.item_type, i.title, i.summary, i.public_url, i.body_txt, i.body_html,
             i.document_date, i.creation_date, i.source_kind, i.guid, None, None, None)
            for i in {i.public_url: i for i in items}.values()]
    written = 0
    with conn.cursor() as cur:
        for n in range(0, len(rows), 500):
            written += len(execute_values(cur, _UPSERT_BATCH, rows[n:n + 500], page_size=500, fetch=True))
            conn.commit()
    return written


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="write (default: dry run)")
    ap.add_argument("--all-years", action="store_true", help="every year of the term, not the last two")
    ap.add_argument("--meps", type=int, default=30, help="Member pages to read this run (0 = none, at most 40)")
    args = ap.parse_args(argv)

    import psycopg2

    today = date.today()
    first = FIRST_YEAR if args.all_years else max(FIRST_YEAR, today.year - 1)
    conflicts = conflict_items(range(first, today.year + 1))
    print(f"[INFO] conflict-of-interest declarations listed since {first}: {len(conflicts)}")
    if not conflicts:
        print("[ERROR] EP Open Data listed no declarations")
        return 1
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    try:
        with conn.cursor() as cur:
            members = stored_members(cur)
        conn.rollback()
        chosen = rotating_slice(members, min(args.meps, MAX_PAGES), today) if args.meps else []
        financial, read, walled = read_member_pages(chosen)
        print(f"[INFO] member pages read {read} of {len(chosen)}; financial-interest PDFs {len(financial)}")
        if walled:
            print(f"[SYNC_STATUS] degraded: member declaration pages are walled: {walled}", flush=True)
        if not args.apply:
            for i in (conflicts[:2] + financial[:3]):
                print(f"[INFO] dry run: {i.document_date.date() if i.document_date else '?'} {i.title[:90]} {i.public_url}")
            print(f"[OK] dry run: {len(conflicts) + len(financial)} items, nothing written")
        else:
            print(f"[OK] written (new or changed): {upsert(conn, conflicts + financial)}")
    finally:
        conn.close()
    if chosen and not walled and read * 2 < len(chosen):
        print("[ERROR] more than half of the member pages could not be read")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
