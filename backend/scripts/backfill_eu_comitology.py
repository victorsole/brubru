"""
Backfill EU Comitology Register from the live JSON API.

Discovery method: Playwright network capture on
ec.europa.eu/transparency/comitology-register/screen/documents
revealed the real backend lives at /core/api/front/ (not the /api/front/
that the SPA's `<base href>` would suggest). The same API serves both
committees and documents.

Endpoints used:
  POST /core/api/front/documents/search?page=N&size=N   — list documents
  GET  /core/api/front/committees/codes                  — committee code list
  GET  /core/api/front/committees/{code}                 — single committee
  GET  /core/api/front/documentTypes                     — lookup
  GET  /core/api/front/legislativeProcedures             — lookup

Universe at time of writing: 112,832 documents across ~300 committees.

Run:
    python3.12 backend/scripts/backfill_eu_comitology.py            # dry-run
    python3.12 backend/scripts/backfill_eu_comitology.py --apply
    python3.12 backend/scripts/backfill_eu_comitology.py --apply --skip-documents
    python3.12 backend/scripts/backfill_eu_comitology.py --apply --skip-committees
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Optional
from urllib import request as ureq

from psycopg2.extras import Json

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _specialised_helpers import ChunkedDb  # noqa: E402
from services.retention import COMITOLOGY_FROM, expired_comitology  # noqa: E402

BASE = "https://ec.europa.eu/transparency/comitology-register/core/api/front"
# The Comitology Register is an Angular SPA. /screen/documents/{ref} on its own
# loads the SPA shell which then routes to the home screen unless the action
# segment (/consult) + language query are present. The "/consult?lang=en" form
# is the SPA's own deep-link convention — it's what the search UI navigates to
# when a user clicks a result. /committees/{code}/consult?lang=en mirrors the
# pattern for the committee detail view.
PUBLIC_DOC_URL_TPL = "https://ec.europa.eu/transparency/comitology-register/screen/documents/{reference}/consult?lang=en"
PUBLIC_COM_URL_TPL = "https://ec.europa.eu/transparency/comitology-register/screen/committees/{code}/consult?lang=en"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36"
PAGE_SIZE = 100
THROTTLE_S = 0.15


def get_json(url: str) -> dict | list:
    req = ureq.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with ureq.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def post_json(url: str, body: dict) -> dict:
    data = json.dumps(body).encode()
    req = ureq.Request(url, data=data, headers={
        "User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json",
    })
    with ureq.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


# ─────────────────────── Committees ──────────────────────────────────────


COMMITTEE_UPSERT_SQL = """
INSERT INTO eu_comitology_committees (
    code, title, dg_code, dg_title, parent_code, abolished_since,
    rules_procedure_filename, public_url, raw_json,
    fetched_at, updated_at
) VALUES (
    %(code)s, %(title)s, %(dg_code)s, %(dg_title)s, %(parent_code)s, %(abolished_since)s,
    %(rules_procedure_filename)s, %(public_url)s, %(raw_json)s,
    NOW(), NOW()
)
ON CONFLICT (code) DO UPDATE SET
    title = COALESCE(EXCLUDED.title, eu_comitology_committees.title),
    dg_code = COALESCE(EXCLUDED.dg_code, eu_comitology_committees.dg_code),
    dg_title = COALESCE(EXCLUDED.dg_title, eu_comitology_committees.dg_title),
    parent_code = COALESCE(EXCLUDED.parent_code, eu_comitology_committees.parent_code),
    abolished_since = EXCLUDED.abolished_since,
    rules_procedure_filename = COALESCE(EXCLUDED.rules_procedure_filename, eu_comitology_committees.rules_procedure_filename),
    public_url = EXCLUDED.public_url,
    raw_json = EXCLUDED.raw_json,
    fetched_at = NOW(),
    updated_at = NOW();
"""


def _out_of_time(deadline: float | None, margin: float = 0.0) -> bool:
    return deadline is not None and time.monotonic() + margin > deadline


def upsert_committees(db: ChunkedDb, throttle: float, dry_run: bool, limit: int = 0,
                      deadline: float | None = None) -> int:
    print("[INFO] Fetching committee codes...", flush=True)
    codes = get_json(f"{BASE}/committees/codes")
    if not isinstance(codes, list):
        print(f"[WARN] codes response shape: {type(codes)}", flush=True)
        return 0
    print(f"[INFO] {len(codes):,} committees", flush=True)
    if dry_run:
        codes = codes[:limit] if limit else codes[:5]

    upserted = 0
    for i, code in enumerate(codes, 1):
        if _out_of_time(deadline):
            print(f"[INFO] committees: time budget reached after {i - 1} of {len(codes)}", flush=True)
            break
        if i > 1:
            time.sleep(throttle)
        try:
            payload = get_json(f"{BASE}/committees/{code}")
        except Exception as exc:
            print(f"  [{i:3}] {code}: fetch error {exc!s}", flush=True)
            continue

        # Title from dg.dgTitles[0].title? No — committee TITLE is elsewhere.
        # Actually, the committee has its own titles array if present; otherwise
        # we use the DG title plus the code. Inspect the payload first time:
        title_obj = (payload.get("committeeTitles") or [{}])[0] if isinstance(payload.get("committeeTitles"), list) else {}
        title = title_obj.get("title") if isinstance(title_obj, dict) else None
        dg = payload.get("dg") or {}
        dg_code = dg.get("code") if isinstance(dg, dict) else None
        dg_titles = (dg.get("dgTitles") or [{}]) if isinstance(dg, dict) else [{}]
        dg_title = dg_titles[0].get("title") if dg_titles and isinstance(dg_titles[0], dict) else None
        parent = payload.get("parentCommittee") or {}
        parent_code = parent.get("code") if isinstance(parent, dict) else None
        rules = payload.get("rulesProcedures") or {}
        rules_filename = rules.get("filename") if isinstance(rules, dict) else None

        params = {
            "code": code,
            "title": title,
            "dg_code": dg_code,
            "dg_title": dg_title,
            "parent_code": parent_code,
            "abolished_since": payload.get("abolishedSince"),
            "rules_procedure_filename": rules_filename,
            "public_url": PUBLIC_COM_URL_TPL.format(code=code),
            "raw_json": Json(payload),
        }
        if dry_run:
            print(f"  [{i:3}] {code} | dg={dg_code or '—'} | parent={parent_code or '—'} | title={(title or '')[:60]}", flush=True)
            continue
        try:
            db.execute(COMMITTEE_UPSERT_SQL, params)
            upserted += 1
            if upserted % 50 == 0:
                db.commit()
                print(f"  [{i:3}/{len(codes)}] {code} | upserted={upserted}", flush=True)
        except Exception as exc:
            db.rollback()
            print(f"  [{i:3}] DB error {code}: {exc!s}", flush=True)

    db.commit()
    print(f"[DONE committees] upserted={upserted}/{len(codes)}")
    return upserted


# ─────────────────────── Documents ───────────────────────────────────────


DOC_UPSERT_SQL = """
INSERT INTO eu_comitology_documents (
    document_reference, title, meeting_code, committee_code, committee_title,
    document_type, document_type_label, document_type_letter,
    creation_date, update_date, meeting_start_date, meeting_end_date,
    version, public_url,
    fetched_at, updated_at
) VALUES (
    %(document_reference)s, %(title)s, %(meeting_code)s, %(committee_code)s, %(committee_title)s,
    %(document_type)s, %(document_type_label)s, %(document_type_letter)s,
    %(creation_date)s, %(update_date)s, %(meeting_start_date)s, %(meeting_end_date)s,
    %(version)s, %(public_url)s,
    NOW(), NOW()
)
ON CONFLICT (document_reference) DO UPDATE SET
    title = EXCLUDED.title,
    meeting_code = EXCLUDED.meeting_code,
    committee_code = EXCLUDED.committee_code,
    committee_title = EXCLUDED.committee_title,
    document_type = EXCLUDED.document_type,
    document_type_label = EXCLUDED.document_type_label,
    document_type_letter = EXCLUDED.document_type_letter,
    creation_date = EXCLUDED.creation_date,
    update_date = EXCLUDED.update_date,
    meeting_start_date = EXCLUDED.meeting_start_date,
    meeting_end_date = EXCLUDED.meeting_end_date,
    version = EXCLUDED.version,
    public_url = EXCLUDED.public_url,
    updated_at = NOW();
"""


CURSOR_KEY = "comitology_documents_page"
# Write the cursor every N pages, not only when the budget is reached. Saving it solely at the
# end means a hard stop (the machine sleeping, an OOM, a Ctrl-C) loses everything since the
# last run: a 50-minute catch-up would rewind ~500 pages. That is the same defect this fix
# exists to remove, one level down. 25 pages is ~2 minutes of work at the measured rate.
CHECKPOINT_EVERY_PAGES = 25


def read_cursor(db) -> int:
    """The page this drain should start from, or 0 when it has never run."""
    try:
        db.execute("SELECT cursor_value FROM job_cursors WHERE job_key = %(k)s",
                   {"k": CURSOR_KEY})
        row = db.fetchone()
    except Exception:  # noqa: BLE001  table missing on an un-migrated environment
        db.rollback()
        return 0
    try:
        return max(0, int(row[0])) if row else 0
    except (TypeError, ValueError):
        return 0


def write_cursor(db, page: int, note: str) -> None:
    db.execute(
        """
        INSERT INTO job_cursors (job_key, cursor_value, note, updated_at)
        VALUES (%(k)s, %(v)s, %(n)s, NOW())
        ON CONFLICT (job_key) DO UPDATE
           SET cursor_value = EXCLUDED.cursor_value,
               note         = EXCLUDED.note,
               updated_at   = NOW()
        """,
        {"k": CURSOR_KEY, "v": str(page), "n": note[:300]})
    db.commit()


def upsert_documents(db: ChunkedDb, throttle: float, dry_run: bool, limit: int = 0,
                     max_seconds: float = 0.0, deadline: float | None = None) -> int:
    # RESUME. This walked from page 0 every run and the 900-second timeout killed it around
    # page 120, so it re-read the same ~12,000 documents three times a day and never reached
    # the tail: 95,461 of 115,206 stored, ~19,700 on pages it had never visited once. A
    # bigger timeout does not fix a job that always starts at the beginning.
    #
    # The budget is the WHOLE job's (20 Oct 2026). It used to start here, after the committee
    # pass, which had grown to 631 committees (~4 minutes): 720 s of documents on top of it
    # passed the cron's 900 s timeout, and the run was killed at page 884 instead of stopping.
    # main() hands both passes one deadline; a page is not started unless the slowest page
    # seen so far still fits (a deep page takes ~8 s to fetch, plus 100 upserts).
    started = time.monotonic()
    if deadline is None and max_seconds:
        deadline = started + max_seconds
    slowest = 0.0
    page = 0 if dry_run else read_cursor(db)
    first_page = page
    if _out_of_time(deadline):
        print(f"[SYNC_STATUS] degraded: the committee pass used the time budget; documents "
              f"resume at page {page} next run", flush=True)
        return 0
    total = 0
    counts = {"upserted": 0, "errors": 0, "expired": 0}
    print("[INFO] Paging through Comitology documents...", flush=True)
    while True:
        page_started = time.monotonic()
        try:
            payload = post_json(f"{BASE}/documents/search?page={page}&size={PAGE_SIZE}", {})
        except Exception as exc:
            print(f"  [page {page}] fetch error {exc!s}", flush=True)
            counts["errors"] += 1
            page += 1
            if counts["errors"] >= 5:
                break
            continue
        if not isinstance(payload, dict):
            break
        if total == 0:
            total = payload.get("totalElements", 0)
            print(f"[INFO] {total:,} documents total", flush=True)
        rows = payload.get("content") or []
        if not rows:
            break

        for row in rows:
            doc_ref = row.get("documentReference")
            if not doc_ref:
                continue
            # The walk reads the whole register; only COMITOLOGY_FROM onwards is stored or refreshed.
            # This rule governs the SYNC only. Deletion is the purge's rule in services/retention.py,
            # still cut at FLOOR (2019): never pass COMITOLOGY_FROM there without Victor's decision.
            if expired_comitology(row.get("creationDate"), row.get("meetingStartDate"),
                                  row.get("meetingEndDate"), floor=COMITOLOGY_FROM):
                counts["expired"] += 1
                continue
            dt = row.get("documentType") or {}
            params = {
                "document_reference": doc_ref,
                "title": row.get("title"),
                "meeting_code": row.get("meetingCode"),
                "committee_code": row.get("committeeCode"),
                "committee_title": row.get("committeeTitle"),
                "document_type": Json(dt) if isinstance(dt, dict) and dt else None,
                "document_type_label": dt.get("label") if isinstance(dt, dict) else None,
                "document_type_letter": dt.get("letter") if isinstance(dt, dict) else None,
                "creation_date": row.get("creationDate"),
                "update_date": row.get("updateDate"),
                "meeting_start_date": row.get("meetingStartDate"),
                "meeting_end_date": row.get("meetingEndDate"),
                "version": row.get("version"),
                "public_url": PUBLIC_DOC_URL_TPL.format(reference=doc_ref),
            }
            if dry_run:
                print(f"  {doc_ref} | {row.get('committeeCode','—')} | {row.get('title','')[:60]}", flush=True)
                continue
            try:
                db.execute(DOC_UPSERT_SQL, params)
                counts["upserted"] += 1
            except Exception as exc:
                db.rollback()
                counts["errors"] += 1
                print(f"  [{doc_ref}] DB error: {exc!s}", flush=True)

        if not dry_run:
            db.commit()
            print(f"  [page {page:4}] upserted={counts['upserted']:,} of {total:,}", flush=True)
            if page and page % CHECKPOINT_EVERY_PAGES == 0:
                write_cursor(db, page + 1, f"checkpoint after page {page}")

        page += 1
        if dry_run and (limit and counts["upserted"] >= limit):
            break
        if payload.get("last", True):
            # End of the register: wrap to the head so new documents are picked up next run.
            if not dry_run:
                write_cursor(db, 0, f"completed at page {page}; wrapped to the head")
            break
        # Stop on the BUDGET, not on the timeout: a killed process saves no cursor and the
        # next run starts over, which is the whole defect.
        slowest = max(slowest, time.monotonic() - page_started)
        if _out_of_time(deadline, margin=slowest):
            if not dry_run:
                write_cursor(db, page, f"budget {max_seconds:.0f}s reached")
                print(f"[SYNC_STATUS] degraded: stopped at page {page} of ~{(total // PAGE_SIZE) + 1} "
                      f"after {counts['upserted']:,} document(s); resumes there next run",
                      flush=True)
            break
        time.sleep(throttle)

    if not dry_run:
        db.commit()
    print(f"[DONE documents] upserted={counts['upserted']:,} of {total:,} "
          f"(pages {first_page}..{page - 1}), {counts['expired']:,} dated before {COMITOLOGY_FROM} left out")
    return counts["upserted"]


# ─────────────────────── Main ────────────────────────────────────────────


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--throttle", type=float, default=THROTTLE_S)
    ap.add_argument("--max-seconds", type=float, default=0.0,
                    help="Stop cleanly after this long and save the cursor, so the next run "
                         "resumes. Without it a timeout kills the process and the cursor is "
                         "never written, which is how this job re-read page 0 forever.")
    ap.add_argument("--skip-committees", action="store_true")
    ap.add_argument("--skip-documents", action="store_true")
    args = ap.parse_args()

    deadline = time.monotonic() + args.max_seconds if args.max_seconds else None
    db = ChunkedDb()
    try:
        if not args.skip_committees:
            upsert_committees(db, args.throttle, dry_run=not args.apply,
                              limit=args.limit if not args.apply else 0, deadline=deadline)
        if not args.skip_documents:
            upsert_documents(db, args.throttle, dry_run=not args.apply, limit=args.limit,
                             max_seconds=args.max_seconds, deadline=deadline)
    finally:
        db.close()


if __name__ == "__main__":
    main()
