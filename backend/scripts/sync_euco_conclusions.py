#!/usr/bin/env python3.12
"""European Council conclusions, read by reference from the Council's public register.

Why (27 Dec 2026): /euco-conclusions served 16 rows loaded once on 5 June 2026, each with a
one-line body; the June, October and 16 December 2026 conclusions were absent. The loader read
www.consilium.europa.eu, which answers 403 to a plain client.

The item is the English original; corrigenda and translations are not separate items. The
conclusions are Council register documents, `ST-<n>-<year>-INIT`, numbered from 1 each year
in the European Council's own series (the cover reads "EUCO n/yy ... CONCL n"), and served by
reference from data.consilium.europa.eu. Each run asks every number of the year until a run of
absences, keeps the documents whose cover is a conclusions cover, and checks that the CONCL numbers of
each year have no hole. A 404 is an answer (the number is unused or restricted); a timeout, a 403, a 5xx or a
200 that is not a PDF is not one, and is never read as absence. Nothing is ever removed.

A conclusions document already read is not downloaded again, except on the Sunday morning run
(or with --full), which reads the whole span anew.

    python3.12 scripts/sync_euco_conclusions.py                         # dry run, last two years
    python3.12 scripts/sync_euco_conclusions.py --apply
    python3.12 scripts/sync_euco_conclusions.py --from-year 2019 --apply --max-seconds 0   # backfill
"""
from __future__ import annotations

import argparse
import html
import io
import json
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

CONTENT_TYPE = "euco_conclusions"
_UA = {"User-Agent": "Mozilla/5.0 (compatible; BrubruIngest/1.0)"}
MISS_LIMIT = 25          # the series has holes of a few numbers (restricted or unused)
MAX_NUMBER = 200
PACE_SECONDS = 1.0

_EUCO_RE = re.compile(r"\bEUCO\s+(\d{1,3}/\d{2})\b")
_CONCL_RE = re.compile(r"\bCONCL\s*(\d+)\b")
_SUBJECT_RE = re.compile(r"Subject\s*:\s*(.+?)(?=\s+Delegations\s+will\s+find|\s+(?:1|I)\.\s+[A-Z]|$)")
_DATE_RE = re.compile(r"Brus\s?sels\s*,\s*(\d{1,2})\s+([A-Z][a-z]+)\s+(\d{4})")


class Unanswered(Exception):
    """The register did not say whether the document exists."""


def url_of(ref: str) -> str:
    return f"https://data.consilium.europa.eu/doc/document/{ref}/en/pdf"


def fetch(client, ref: str) -> bytes | None:
    """The PDF, None when the register says there is none; raises Unanswered otherwise."""
    try:
        r = client.get(url_of(ref))
    except httpx.HTTPError as exc:
        raise Unanswered(f"{ref}: {type(exc).__name__}") from exc
    finally:
        time.sleep(PACE_SECONDS)
    if r.status_code in (404, 410):
        return None
    if r.status_code == 200 and r.content[:4] == b"%PDF":
        return r.content
    raise Unanswered(f"{ref}: HTTP {r.status_code} without a PDF")


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)
    return text.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8").strip()


def parse(text: str) -> dict | None:
    """The cover of a European Council conclusions document, or None for any other paper
    (agendas, minutes, decisions and the Council's other register documents)."""
    head = " ".join(text[:3000].split())
    number = _EUCO_RE.search(head)
    subject = _SUBJECT_RE.search(head[:1500])
    concl = _CONCL_RE.search(head[:600])
    if not (number and subject and concl and "conclusions" in subject.group(1).lower()):
        return None
    dated = _DATE_RE.search(head[:600])
    day = None
    if dated:
        try:
            day = datetime.strptime(" ".join(dated.groups()), "%d %B %Y").date()
        except ValueError:
            pass
    return {"title": subject.group(1).strip()[:400], "date": day, "euco_number": f"EUCO {number.group(1)}",
            "concl": int(concl.group(1))}


def body_html(text: str) -> str:
    return "".join(f"<p>{html.escape(' '.join(p.split()))}</p>"
                   for p in re.split(r"\n\s*\n", text) if p.strip())


def row_of(ref: str, meta: dict, text: str) -> dict:
    """The council_register_items row. `item_key` and `document_ref` keep the form the first
    load used ("euco_conclusions:st-1-2026-init", "ST 1 2026 INIT"), so ids already given out stay."""
    spoken = ref.replace("-", " ")
    return {"item_key": f"{CONTENT_TYPE}:{ref.lower()}", "content_type": CONTENT_TYPE,
            "title": meta["title"], "public_url": url_of(ref), "pdf_url": url_of(ref),
            "source_url": url_of(ref), "body_txt": text, "body_html": body_html(text),
            "document_date": meta["date"], "document_ref": spoken,
            "extra": {"euco_number": meta["euco_number"], "concl": meta["concl"], "text_language": "en"}}


def read_year(client, year: int, deadline: float, out: dict) -> None:
    """Fill out["rows"] with the year's conclusions, their corrigenda and revisions."""
    misses = 0
    for n in range(1, MAX_NUMBER + 1):
        if time.monotonic() > deadline:
            out["cut"].append(year)
            return
        if misses >= MISS_LIMIT:
            return
        ref = f"ST-{n}-{year}-INIT"
        if ref in out["held"]:            # read before: no download, and the series goes on
            out["skipped"].append((year, out["held"][ref]))
            misses = 0
            continue
        try:
            data = fetch(client, ref)
        except Unanswered as exc:
            out["unanswered"].append(str(exc))
            if len(out["unanswered"]) >= 8 and not out["answered"]:
                return
            continue
        out["answered"] += 1
        if data is None:
            misses += 1
            continue
        misses = 0
        text = pdf_text(data)
        meta = parse(text)
        if not meta:
            continue
        out["rows"].append(row_of(ref, meta, text))


def numbering_gaps(concls_by_year: dict) -> dict:
    """year -> the CONCL numbers absent below the highest one held. The European Council numbers
    its conclusions 1, 2, 3 ... within a year, so a hole is a document not held."""
    gaps = {}
    for year, numbers in concls_by_year.items():
        missing = sorted(set(range(1, max(numbers) + 1)) - set(numbers))
        if missing:
            gaps[year] = missing
    return gaps


_COMPARED = ("title", "public_url", "pdf_url", "source_url", "body_txt", "document_date", "document_ref", "extra")


def plan(db, rows: list) -> tuple[list, list, int]:
    """(new rows, (stored row, new values) to change, unchanged count)."""
    from models.council_register_item import CouncilRegisterItem
    held = {r.item_key: r for r in db.query(CouncilRegisterItem)
            .filter(CouncilRegisterItem.content_type == CONTENT_TYPE).all()}
    new, changed, same = [], [], 0
    for row in rows:
        old = held.get(row["item_key"])
        if old is None:
            new.append(row)
        elif any(getattr(old, k) != row[k] for k in _COMPARED):
            changed.append((old, row))
        else:
            same += 1
    return new, changed, same


def held_conclusions() -> dict:
    """ST-n-year-INIT -> CONCL number, of the rows this script has read (the first load's rows
    carry no CONCL number, so they are read)."""
    from core.database import SessionLocal
    from models.council_register_item import CouncilRegisterItem
    db = SessionLocal()
    try:
        rows = db.query(CouncilRegisterItem).filter(CouncilRegisterItem.content_type == CONTENT_TYPE).all()
        return {r.document_ref.replace(" ", "-"): r.extra["concl"] for r in rows
                if r.document_ref and (r.extra or {}).get("concl")}
    finally:
        db.close()


def write(db, new: list, changed: list) -> None:
    from models.council_register_item import CouncilRegisterItem
    now = datetime.now(timezone.utc)
    for row in new:
        db.add(CouncilRegisterItem(**row))
    for old, row in changed:
        for k, v in row.items():
            setattr(old, k, v)
        old.fetched_at = now          # the route's updated_from/to read this column
    db.commit()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="write (default: dry run)")
    ap.add_argument("--from-year", type=int, default=date.today().year - 1)
    ap.add_argument("--to-year", type=int, default=date.today().year)
    ap.add_argument("--max-seconds", type=int, default=360, help="time budget; 0 = none")
    ap.add_argument("--full", action="store_true", help="download the documents already held too")
    args = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    full = args.full or (now.weekday() == 6 and now.hour < 12)

    deadline = time.monotonic() + (args.max_seconds or 10 ** 9)
    out = {"rows": [], "unanswered": [], "answered": 0, "cut": [], "skipped": [],
           "held": {} if full else held_conclusions()}
    with httpx.Client(timeout=40, headers=_UA, follow_redirects=True) as client:
        # Newest year first: a cut run has read what matters.
        for year in range(args.to_year, args.from_year - 1, -1):
            read_year(client, year, deadline, out)
    if not out["answered"]:
        print(f"[ERROR] data.consilium answered nothing: {out['unanswered'][:3]}")
        return 1
    if not out["rows"] and not out["skipped"]:
        print(f"[ERROR] {out['answered']} answers and not one conclusions document: "
              "the cover or the numbering has changed")
        return 1

    from core.database import SessionLocal
    db = SessionLocal()
    try:
        new, changed, same = plan(db, out["rows"])
        print(f"[euco] read {len(out['rows'])} conclusions documents from {args.from_year}-{args.to_year}; "
              f"{len(new)} new, {len(changed)} changed, {same} unchanged, {len(out['skipped'])} held and not re-read")
        for row in new[:8]:
            print(f"  new {row['document_ref']}: {row['document_date']} {row['title'][:80]}")
        if args.apply:
            write(db, new, changed)
            print(f"[APPLIED] {len(new)} inserted, {len(changed)} updated")
        else:
            print("[DRY-RUN] nothing written")
    finally:
        db.close()
    why = []
    if out["unanswered"]:
        why.append(f"{len(out['unanswered'])} register requests unanswered, e.g. {out['unanswered'][0]}")
    found: dict = {}
    for row in out["rows"]:
        found.setdefault(int(row["document_ref"].split()[2]), []).append(row["extra"]["concl"])
    for year, concl in out["skipped"]:
        found.setdefault(year, []).append(concl)
    gaps = numbering_gaps(found)
    print(f"[euco] CONCL numbers read per year: { {y: sorted(n) for y, n in sorted(found.items())} }")
    if gaps:
        why.append(f"conclusions numbers not found: {gaps}")
    if out["cut"]:
        why.append(f"time budget reached; years not finished: {sorted(set(out['cut']))}")
    if why:
        print("[SYNC_STATUS] degraded: " + "; ".join(why))
    return 0


if __name__ == "__main__":
    sys.exit(main())
