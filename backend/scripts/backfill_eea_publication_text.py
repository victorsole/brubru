#!/usr/bin/env python3.12
"""
Give EEA publications that are only a one-line description the text of their own PDF (Victor, 28 Dec 2026).

The listing the nightly job reads holds title, date and description. The report is a PDF file under the
publication (Plone `++api++`), often beside annexes and translations. The file is chosen by its title,
and stored only when its first pages carry the publication's title and it reads as English: otherwise
the row is left and named. Rows from 2019 on with under 200 characters only; the description is kept at
the head of the text. A body cut at the cap ends by saying so, and a file that is only an introduction
says that, each with the PDF's link. Dry run by default.

    python3.12 scripts/backfill_eea_publication_text.py                # read, measure, show head and tail
    python3.12 scripts/backfill_eea_publication_text.py --apply
"""
from __future__ import annotations

import argparse
import io
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402

from api.v1._body import body_from_html_or_text  # noqa: E402
from services.scrapers.economy_common import _BODY_CAP, clean  # noqa: E402
from services.scrapers.user_agent import BOT_UA  # noqa: E402

SITE = "https://www.eea.europa.eu"
PACE_SECONDS = 1.1
STUB = 200                    # under this the row holds a description, not a text
MIN_TEXT = 2000               # a PDF giving less is a scan or a cover
MAX_PDF_BYTES = 80_000_000
FRONT_PAGES = 6               # where a report prints its own title
CUT_MARK = f"Text cut at {_BODY_CAP:,} characters; full report: "
INTRO_MARK = "Introduction only; full report: "
_SKIP = re.compile(r"annex|crf|\.zip|\.xls|status updates", re.I)
_SELECT = ("SELECT id, public_url, title, coalesce(body_txt, '') FROM economy_items WHERE body_code = 'eea' "
           "AND item_type = 'publication' AND document_date >= '2019-01-01' "
           "AND length(coalesce(body_txt, '')) < %s ORDER BY id")
_UPDATE = ("UPDATE economy_items SET body_txt = %s, body_html = %s, fetched_at = now() "
           "WHERE id = %s AND length(coalesce(body_txt, '')) < %s")


def words(s: str) -> list[str]:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return [w for w in re.findall(r"[a-z0-9]+", s) if len(w) >= 3]


def found_share(title: str, text: str) -> float:
    """The share of the title's words found in the text (spacing ignored: covers extract badly)."""
    want = words(title)
    have = "".join(words(text))
    return sum(w in have for w in want) / len(want) if want else 0.0


def is_english(text: str) -> bool:
    tokens = re.findall(r"[^\W\d_]+", text[:40000].lower())
    return bool(tokens) and sum(t in ("the", "and", "of") for t in tokens) / len(tokens) > 0.06


def candidates(item: dict, title: str) -> list[dict]:
    """The item's File children that could be the report, best title match first."""
    found = [c for c in item.get("items") or []
             if c.get("@type") == "File" and not _SKIP.search(c.get("title") or "")]
    return sorted(found, key=lambda c: -found_share(title, c.get("title") or ""))


def marked(body: str, link: str, *, cut: bool, intro: bool) -> str:
    """The body as stored: within the cap, and saying at its end what the reader is not getting."""
    note = f"{INTRO_MARK}{link}" if intro else ""
    if cut or len(body) + (len(note) + 2 if note else 0) > _BODY_CAP:
        note = f"{note}\n{CUT_MARK}{link}".lstrip()
        body = body[:_BODY_CAP - len(note) - 2].rstrip()
    return f"{body}\n\n{note}" if note else body


def read_pdf(data: bytes) -> tuple[str, str, int, bool]:
    """(text of the first pages, whole text up to the body cap, number of pages, whether it was cut)."""
    from pypdf import PdfReader
    pages = PdfReader(io.BytesIO(data)).pages
    parts, total = [], 0
    for page in pages:
        parts.append(page.extract_text() or "")
        total += len(parts[-1])
        if total > _BODY_CAP:
            break
    whole = "\n".join(parts).strip()
    cut = len(parts) < len(pages) or len(whole) > _BODY_CAP
    return "\n".join(parts[:FRONT_PAGES]), (clean(whole[:_BODY_CAP]) or ""), len(pages), cut


class Web:
    def __init__(self, sleep=time.sleep):
        self.s, self.sleep = requests.Session(), sleep
        self.s.headers["User-Agent"] = BOT_UA

    def get(self, url: str, **kw):
        self.sleep(PACE_SECONDS)
        r = self.s.get(url, timeout=180, **kw)
        r.raise_for_status()
        return r

    def item(self, url: str) -> dict:
        return self.get(url.replace(SITE + "/", SITE + "/++api++/", 1) if "++api++" not in url else url,
                        headers={"Accept": "application/json"}).json()


def report_text(web, url: str, title: str) -> tuple[str | None, str, dict]:
    """(text, note, how to mark it). The text is None when no file proves to be this publication's own report."""
    why = "no PDF file under the item"
    for child in candidates(web.item(url), title)[:3]:
        f = web.item(child["@id"]).get("file") or {}
        if f.get("content-type") != "application/pdf" or not f.get("download"):
            continue
        if (f.get("size") or 0) > MAX_PDF_BYTES:
            why = f"{f['size'] / 1e6:.0f} MB PDF, over the limit"
            continue
        front, text, pages, cut = read_pdf(web.get(f["download"]).content)
        share = found_share(title, front)
        if len(text) < MIN_TEXT:
            why = f"{len(text)} characters only ({f.get('filename')})"
        elif share < 0.8:
            why = f"title not on the first pages ({share:.0%}, {f.get('filename')})"
        elif not is_english(text):
            why = f"not English ({f.get('filename')})"
        else:
            mark = {"link": f["download"], "cut": cut,
                    "intro": (f.get("filename") or "").lower().startswith("introduction")}
            return text, f"{(f.get('size') or 0) / 1e6:.1f} MB, {pages} pages, title {share:.0%}, {f.get('filename')}", mark
    return None, why, {}


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def main(argv=None, *, conn=None, web=None) -> int:
    ap = argparse.ArgumentParser(description="PDF text for EEA's description-only publications.")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=100)
    args = ap.parse_args(argv)
    given = conn
    conn = given or connect()
    cur = conn.cursor()
    if not args.apply:
        cur.execute("SET TRANSACTION READ ONLY")
    cur.execute(_SELECT, (STUB,))
    rows = cur.fetchall()[:args.limit]
    conn.rollback()
    if given is None:
        conn.close()       # the reads take many minutes: no connection is held across them
    web = web or Web()
    found, sizes, left = [], [], []
    for item_id, url, title, held in rows:
        try:
            text, note, mark = report_text(web, url, title)
        except Exception as exc:  # noqa: BLE001 - one item never stops the rest
            text, note = None, f"{type(exc).__name__}: {str(exc)[:80]}"
        if not text:
            left.append(title)
            print(f"[LEFT] {title[:60]} | {note}", flush=True)
            continue
        body = f"{held.strip()}\n\n{text}" if held.strip() else text
        body = marked(body, **mark)
        found.append((item_id, body))
        sizes.append(len(found[-1][1]))
        if body.endswith(mark["link"]):
            print(f"[MARK] {title[:60]} | {body.rsplit(chr(10), 1)[-1]}", flush=True)
        flat = " ".join(text.split())
        print(f"[TEXT] {title[:60]} | {len(text)} chars | {note}\n       head: {flat[:110]}\n       tail: {flat[-110:]}",
              flush=True)
    print(f"[INFO] {len(rows)} rows; text for {len(found)}; left {len(left)}; characters "
          f"min {min(sizes, default=0)}, median {sorted(sizes)[len(sizes) // 2] if sizes else 0}, "
          f"max {max(sizes, default=0)}, total {sum(sizes)}")
    if args.apply and found:
        conn = given or connect()
        cur = conn.cursor()
        written = 0
        for item_id, body in found:
            cur.execute(_UPDATE, (body, body_from_html_or_text(body)[0], item_id, STUB))
            written += cur.rowcount
            conn.commit()
        print(f"[OK] stored {written}")
    return 0 if found or not rows else 1


if __name__ == "__main__":
    sys.exit(main())
