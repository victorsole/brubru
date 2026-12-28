"""Full text of EFSA Journal articles from Europe PMC.

212 EFSA publications in economy_items link the EFSA Journal on Wiley
(efsa.onlinelibrary.wiley.com), which answers every request with a Cloudflare
challenge, so they served no body (5 Oct 2026). The journal is open access and
Europe PMC holds the same articles: DOI -> PMCID -> full-text XML.

A body is stored only when Europe PMC's title matches the row's own title, so a
DOI that resolves to another article can never write its text here. Where Europe PMC
has no full text, its abstract is stored, marked as such, and asked again each run so
the full text replaces it when it arrives. Weekly (api/cron.py) since 28 Dec 2026.

    python3.12 scripts/fetch_efsa_journal_bodies.py            # dry run
    python3.12 scripts/fetch_efsa_journal_bodies.py --apply
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import text  # noqa: E402

from api.v1._body import body_from_html_or_text  # noqa: E402
from core.database import SessionLocal  # noqa: E402

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
ABSTRACT_MARK = "Abstract only (EFSA Journal article)."
PACE_SECONDS = 1.1
# Rows with no text, and rows holding only the abstract this script stored.
_SELECT = ("SELECT id, title, public_url, coalesce(body_txt, '') AS held FROM economy_items WHERE body_code = 'efsa' "
           "AND public_url LIKE '%onlinelibrary.wiley.com/doi/%' "
           "AND (coalesce(length(body_txt), 0) = 0 OR body_txt LIKE :mark) "
           # a new order each week: a run stopped at its time budget reaches the others next time
           "ORDER BY md5(id::text || to_char(now(), 'IYYY-IW'))")
_UPDATE = ("UPDATE economy_items SET body_txt = :t, body_html = :h, fetched_at = now() WHERE id = :id "
           "AND (coalesce(length(body_txt), 0) = 0 OR (body_txt LIKE :mark AND length(body_txt) < length(:t)))")


def _norm(s: str) -> str:
    # Europe PMC writes species names as escaped markup: "&lt;i&gt;Cannabis sativa&lt;/i&gt;".
    s = re.sub(r"<[^>]+>", " ", html.unescape(html.unescape(s or "")))
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _plain(markup: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html.unescape(markup or "")).split())


def _get(url: str) -> bytes:
    time.sleep(PACE_SECONDS)
    req = urllib.request.Request(url, headers={"User-Agent": "Brubru/1.0 (hello@beresol.eu)"})
    return urllib.request.urlopen(req, timeout=60).read()


def full_text(doi: str, title: str) -> tuple[str | None, str]:
    q = urllib.parse.quote(f'DOI:"{doi}"')
    hits = json.loads(_get(f"{EPMC}/search?query={q}&format=json&resultType=core"))
    results = hits.get("resultList", {}).get("result", [])
    if not results:
        return None, "not in Europe PMC"
    hit = results[0]
    if _norm(hit.get("title", ""))[:80] != _norm(title)[:80]:
        return None, "Europe PMC title differs"
    pmcid = hit.get("pmcid")
    if not pmcid:
        abstract = _plain(hit.get("abstractText"))
        if len(abstract) < 200:
            return None, "no PMCID and no abstract"
        return f"{ABSTRACT_MARK}\n\n{abstract}", "abstract"
    root = ET.fromstring(_get(f"{EPMC}/{pmcid}/fullTextXML"))
    parts = []
    for abstract in root.iter("abstract"):
        parts += [" ".join(p.itertext()).strip() for p in abstract.iter("p")]
    body = root.find(".//body")
    if body is not None:
        for el in body.iter():
            if el.tag == "title" and (el.text or "").strip():
                parts.append(" ".join(el.itertext()).strip())
            elif el.tag == "p":
                parts.append(" ".join(el.itertext()).strip())
    txt = "\n\n".join(p for p in parts if p)
    return (txt, "") if len(txt) >= 500 else (None, "full text too short")


def _store(rid, txt: str, mark: str) -> int:
    db = SessionLocal()
    try:
        n = db.execute(text(_UPDATE), {"t": txt, "h": body_from_html_or_text(txt)[0], "id": rid, "mark": mark}).rowcount
        db.commit()
        return n
    finally:
        db.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--max-seconds", type=float, default=0, help="stop after this long; the rest waits")
    args = ap.parse_args(argv)
    started = time.monotonic()
    mark = ABSTRACT_MARK + "%"
    db = SessionLocal()
    rows = db.execute(text(_SELECT), {"mark": mark}).fetchall()
    db.close()                       # the reads take minutes: no connection is held across them
    full, abstracts, errors, stored, reasons, found = 0, 0, 0, 0, {}, []
    for n, r in enumerate(rows):
        if args.max_seconds and time.monotonic() - started >= args.max_seconds:
            print(f"[INFO] stopped at the time budget: {len(rows) - n} of {len(rows)} rows left for next week")
            rows = rows[:n]
            break
        doi = r.public_url.split("/doi/", 1)[1].split("?")[0]
        try:
            txt, why = full_text(doi, r.title)
        except Exception as exc:  # noqa: BLE001
            txt, why = None, type(exc).__name__
            errors += 1
        if txt and why == "abstract" and r.held:
            reasons["abstract already held"] = reasons.get("abstract already held", 0) + 1
        elif txt:
            abstracts += why == "abstract"
            full += why != "abstract"
            found.append((r.id, txt))
            if args.apply:           # written as found: a run cut at its time limit keeps what it read
                stored += _store(r.id, txt, mark)
        else:
            reasons[why] = reasons.get(why, 0) + 1
    sizes = sorted(len(t) for _, t in found)
    print(f"[INFO] {len(rows)} rows; full text for {full}; abstract for {abstracts}; not stored: {reasons}; "
          f"characters min {sizes[0] if sizes else 0}, median {sizes[len(sizes) // 2] if sizes else 0}, "
          f"max {sizes[-1] if sizes else 0}")
    if args.apply and found:
        print(f"[OK] stored {stored}")
    # Most weeks there is nothing new, which is not a failure. A source that did not answer is.
    if rows and errors == len(rows):
        print("[ERROR] Europe PMC answered for no row")
        return 1
    if errors:
        print(f"[SYNC_STATUS] degraded: {errors} of {len(rows)} EFSA articles not read from Europe PMC")
    return 0


if __name__ == "__main__":
    sys.exit(main())
