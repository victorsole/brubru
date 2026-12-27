#!/usr/bin/env python3.12
"""The body of every adopted text, from EP Open Data's XML (27 Dec 2026, Open Data reform).

Why: the doceo page of an adopted text says "This text is still being processed for
publication in your language" for weeks after the vote. That sentence was stored as the
text of 110 rows, every November 2026 text among them, and never read again. EP Open Data
serves the English XML of the same text.

This job owns `texts_adopted.full_text`. It reads the rows whose body is empty, a doceo
header box, the placeholder, or a Position cut after its announcement, and takes the text
from the XML. It never stores a placeholder. A text EP Open Data lists and the table does
not hold is inserted (10th term only).

    python3.12 scripts/sync_adopted_texts_epod.py                 # dry run
    python3.12 scripts/sync_adopted_texts_epod.py --apply --limit 150
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from sqlalchemy import create_engine, text  # noqa: E402

from scripts import _ep_open_data as ep  # noqa: E402
from services.scrapers.texts_adopted_scraper import TextsAdoptedScraper, is_page_furniture  # noqa: E402

_REF = re.compile(r"^P(\d+)_TA\((\d{4})\)(\d{4})$")
_ID = re.compile(r"^TA-(\d+)-(\d{4})-(\d{4})$")
_PLACEHOLDER = "This text is still being processed for publication"
_BLOCKS = {"IDENT", "TI", "STI", "P", "ROW", "CELL", "PRINIT", "ACTLST", "ACTION", "VISA", "CONS", "TITLE"}
MIN_BODY_CHARS = 200

HELD = text("SELECT ta_reference FROM texts_adopted")
NEEDING = text(f"""
    SELECT ta_reference, adoption_date FROM texts_adopted
     WHERE full_text IS NULL
        OR full_text ILIKE '%{_PLACEHOLDER}%'
        OR full_text ~* '^\\s*Select a document\\s*:'
        OR (full_text ~ 'hereinafter set out' AND full_text !~ 'Position of the European Parliament')
     ORDER BY adoption_date DESC NULLS LAST""")
UPDATE = text("""UPDATE texts_adopted SET full_text = :body, last_updated = now()
                  WHERE ta_reference = :ref AND full_text IS DISTINCT FROM :body""")
INSERT = text("""
    INSERT INTO texts_adopted (id, ta_reference, title, text_type, parliamentary_term, full_text,
                               adoption_date, source_url, full_text_url, pdf_url,
                               scraped_at, first_seen, last_updated)
    VALUES (gen_random_uuid(), :ref, :title, :text_type, :term, :body, :day, :html, :html, :pdf,
            now(), now(), now())
    ON CONFLICT (ta_reference) DO NOTHING""")


def identifier_of(ta_reference: str) -> str | None:
    m = _REF.match(ta_reference or "")
    return f"TA-{m[1]}-{m[2]}-{m[3]}" if m else None


def reference_of(identifier: str) -> str | None:
    m = _ID.match(identifier or "")
    return f"P{m[1]}_TA({m[2]}){m[3]}" if m else None


def xml_text(raw: bytes) -> str:
    """The readable text of a TA XML file, one paragraph a line. HIDDEN matter is left out."""
    out: list[str] = []

    def walk(el):
        if el.tag == "HIDDEN":
            return
        if el.tag in _BLOCKS:
            out.append("\n")
        if el.text:
            out.append(el.text)
        for child in el:
            walk(child)
            if child.tail:
                out.append(child.tail)
        if el.tag == "NO.P":
            out.append(" ")
        elif el.tag in _BLOCKS:
            out.append("\n")

    walk(ET.fromstring(raw))
    lines = (" ".join(line.split()) for line in "".join(out).split("\n"))
    return "\n".join(line for line in lines if line)


def usable(body: str | None) -> bool:
    """A real text: long enough, and neither the placeholder nor doceo's header box."""
    return bool(body) and len(body) >= MIN_BODY_CHARS and _PLACEHOLDER not in body and not is_page_furniture(body)


def fetch_body(identifier: str) -> str | None:
    raw = ep.get_bytes(f"{ep.DISTRIBUTION}/doc/{identifier}_en.xml", accept="application/xml")
    if not raw:
        return None
    body = xml_text(raw)
    return body if usable(body) else None


def list_years(years: list[int]) -> dict[str, dict]:
    """ta_reference -> list record, for every adopted text EP Open Data lists."""
    out = {}
    for year in years:
        for rec in ep.list_all("/adopted-texts", year=year):
            ref = reference_of(rec.get("identifier", ""))
            if ref:
                out[ref] = rec
    return out


def new_row(ref: str, body: str) -> dict:
    """The values of a text only EP Open Data lists."""
    identifier = identifier_of(ref)
    record = (ep.get_data(f"/adopted-texts/{identifier}", language="en") or [{}])[0]
    title = (record.get("title_dcterms") or {}).get("en") or ref
    day = record.get("document_date")
    doceo = f"https://www.europarl.europa.eu/doceo/document/{identifier}_EN"
    return {"ref": ref, "title": " ".join(title.split())[:500],
            "text_type": TextsAdoptedScraper()._classify_text_type(title, "").value,
            "term": int(_REF.match(ref)[1]), "body": body,
            "day": date.fromisoformat(day[:10]) if day else None,
            "html": f"{doceo}.html", "pdf": f"{doceo}.pdf"}


def run(conn, apply: bool, limit: int, years: list[int]) -> int:
    listed = list_years(years)
    if not listed:
        print("[ERROR] EP Open Data listed no adopted text")
        return 1
    held = {r[0] for r in conn.execute(HELD)}
    needing = [r[0] for r in conn.execute(NEEDING)]
    unheld = set(listed) - held
    missing = sorted(r for r in unheld if r.startswith("P10_"))
    older = len(unheld) - len(missing)
    todo = missing + needing
    if limit:
        todo = todo[:limit]
    print(f"[INFO] listed {len(listed)}, held {len(held)}; not held {len(missing)} (10th term) and {older} (9th term, not inserted); "
          f"rows without a real body {len(needing)}; reading {len(todo)}")
    print(f"[INFO] sample not held: {missing[:5]}")
    print(f"[INFO] sample without a body: {needing[:5]}")
    inserted, updated, none_yet, failed = [], [], [], []
    for ref in todo:
        identifier = identifier_of(ref)
        try:
            body = fetch_body(identifier) if identifier else None
            if body is None:
                none_yet.append(ref)
                continue
            if ref in missing:
                row = new_row(ref, body)
                if apply:
                    conn.execute(INSERT, row)
                inserted.append(ref)
            else:
                if apply:
                    conn.execute(UPDATE, {"ref": ref, "body": body})
                updated.append(ref)
            if apply:
                conn.commit()
        except Exception as exc:  # noqa: BLE001
            failed.append(ref)
            print(f"  [ERROR] {ref}: {type(exc).__name__}: {str(exc)[:80]}")
            if apply:
                conn.rollback()
    verb = "" if apply else "would be "
    print(f"[OK] {len(updated)} bodies {verb}written, {len(inserted)} texts {verb}inserted; "
          f"no English XML yet {len(none_yet)} {none_yet[:5]}; failed {len(failed)}"
          + ("" if apply else " (DRY RUN, nothing written)"))
    print(f"[INFO] sample written: {updated[:5]}")
    # One unreadable file is read again next run; most of them failing is an outage.
    return 1 if len(failed) > len(todo) / 2 else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="persist (default: dry run)")
    ap.add_argument("--limit", type=int, default=0, help="texts to read this run (0 = all)")
    ap.add_argument("--since-year", type=int, default=2024)
    args = ap.parse_args(argv)
    url = os.environ["DATABASE_URL"].replace("postgres://", "postgresql://", 1)
    engine = create_engine(url, pool_pre_ping=True)
    with engine.connect() as conn:
        if not args.apply:
            conn.execute(text("SET TRANSACTION READ ONLY"))
        return run(conn, args.apply, args.limit, list(range(args.since_year, date.today().year + 1)))


if __name__ == "__main__":
    sys.exit(main())
