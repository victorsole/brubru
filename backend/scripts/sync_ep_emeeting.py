"""Backfill / refresh EP eMeeting committee agendas (ep_emeeting_agendas).

Pure-JSON integration with the European Parliament eMeeting open API (no WAF).
Fetches the most recent agendas for each committee, normalises items + documents,
composes bodies, and upserts into ep_emeeting_agendas (migration 110).

Usage:
    cd backend
    python3.12 scripts/sync_ep_emeeting.py                       # 6 newest per committee, all 26
    python3.12 scripts/sync_ep_emeeting.py --per-committee 10
    python3.12 scripts/sync_ep_emeeting.py --committee AFCO --committee ENVI
    python3.12 scripts/sync_ep_emeeting.py --dry-run
    python3.12 scripts/sync_ep_emeeting.py --reread-days 540     # weekly: every agenda of the last 540 days

Every run reads each committee's whole archive list once (26 calls) and records, on every
agenda, every committee whose archive lists it (`committee_codes`, migration 332, O277).

The twice-daily run re-reads each committee's newest agendas; minutes and late language
versions arrive weeks later, so 27 older agendas had changed at eMeeting unseen (O282).
The Sunday run adds --reread-days: every agenda the archives list for that span, inside a
time budget (--max-seconds), which also fetches any agenda the newest-first window passed.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from core.database import SessionLocal
from models.ep_emeeting_agenda import EpEmeetingAgenda
from models.ep_emeeting_document import EpEmeetingDocument
from services.scrapers.ep_emeeting_client import (
    _client, _compose_body, _parse_date, archive_listers, committee_codes, committee_index, documents_from_agenda,
    fetch_committee, read_agenda, read_archives, with_committee,
)
from sqlalchemy import text

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("sync_ep_emeeting")


def upsert(db, row: dict):
    """Upsert an agenda. Returns (EpEmeetingAgenda, is_new)."""
    existing = db.query(EpEmeetingAgenda).filter(
        EpEmeetingAgenda.oj_reference == row["oj_reference"]
    ).first()
    if existing is None:
        obj = EpEmeetingAgenda(**row)
        db.add(obj)
        return obj, True
    for k, v in row.items():
        setattr(existing, k, v)
    return existing, False


def keep_home_committee(db, row: dict) -> dict:
    """A joint meeting (CJnn) stays under the committee it was first filed under.

    The run reads committee by committee and files a joint agenda under the first committee
    whose newest agendas list it. When that committee's window moves past the agenda while a
    partner's still holds it, the next run filed it under the partner: the row, its title and
    text and its documents changed committee with nothing changed at eMeeting, and since
    migration 329 that would be dated as a change (15 Dec 2026)."""
    if not str(row.get("oj_reference") or "").upper().startswith("CJ"):
        return row
    home = db.query(EpEmeetingAgenda.committee_code, EpEmeetingAgenda.committee_name).filter(
        EpEmeetingAgenda.oj_reference == row["oj_reference"]).first()
    if home is None or not home.committee_code or home.committee_code == row.get("committee_code"):
        return row
    return with_committee(row, home.committee_code, home.committee_name)


def upsert_document(db, row: dict) -> bool:
    existing = db.query(EpEmeetingDocument).filter(
        EpEmeetingDocument.document_key == row["document_key"]
    ).first()
    if existing is None:
        db.add(EpEmeetingDocument(**row))
        return True
    for k, v in row.items():
        setattr(existing, k, v)
    return False


SOURCE_KEY = "ep_emeeting"
TIER = "ep_emeeting"


def _record(outcome: dict, started) -> None:
    """One sync_runs row per run (23 Sep 2026).

    The daily cron refreshed this store for four weeks without ever writing a
    row, so /api/sync/health could not see it fail. Counts PERSISTED documents,
    and treats a committee whose fetch came back empty as a failure to fetch:
    every EP committee has an agenda archive, so "nothing" there means the
    request failed, not that the committee was quiet.
    """
    from services.sync.freshness import record_run
    if outcome.get("error"):
        status, err = "failed", outcome["error"]
    elif outcome["committees"] and len(outcome["empty"]) == outcome["committees"]:
        status, err = "failed", "every committee fetch returned nothing"
    elif outcome["empty"] or outcome["skipped"] or outcome.get("reread_stopped"):
        parts = []
        if outcome["empty"]:
            parts.append("no agendas fetched for " + ", ".join(outcome["empty"]))
        if outcome["skipped"]:
            parts.append(f"{outcome['skipped']} agenda(s) failed to write")
        if outcome.get("reread_stopped"):
            # The span outgrew the budget: the oldest agendas went unread this week.
            parts.append("re-read " + outcome["reread_stopped"])
        status, err = "degraded", "; ".join(parts)
    else:
        status, err = "success", None
    db = SessionLocal()
    try:
        record_run(db, source_key=SOURCE_KEY, tier=TIER, status=status,
                   items_added=outcome.get("docs_new", 0), error=err, started_at=started)
    finally:
        db.close()


def main():
    import datetime as _dt
    started = _dt.datetime.now(_dt.timezone.utc)
    outcome = {"committees": 0, "empty": [], "skipped": 0, "docs_new": 0}
    try:
        return _main(outcome)
    except Exception as exc:
        outcome["error"] = f"{type(exc).__name__}: {exc}"[:500]
        raise
    finally:
        if not outcome.get("dry_run"):
            _record(outcome, started)


def write_agenda(db, r: dict, listers: dict, complete: bool, stats: dict, outcome: dict) -> None:
    """One agenda and its documents in their own small transaction."""
    try:
        r = keep_home_committee(db, r)
        held = None if complete else db.query(EpEmeetingAgenda.committee_codes).filter(
            EpEmeetingAgenda.oj_reference == r["oj_reference"]).scalar()
        r = {**r, "committee_codes": committee_codes(r, listers, held)}
        agenda_obj, is_new = upsert(db, r)
        db.flush()
        pending_new = pending = 0
        for doc in documents_from_agenda(r):
            doc["agenda_id"] = agenda_obj.id
            if upsert_document(db, doc):
                pending_new += 1
            pending += 1
        db.commit()
        # Counted only once committed: a rolled-back agenda used to
        # add its documents to the "new" total anyway.
        stats["docs_new"] += pending_new
        stats["docs"] += pending
        stats["agendas"] += 1
        stats["agendas_new"] += int(is_new)
    except Exception as exc:
        db.rollback()
        outcome["skipped"] += 1
        log.warning("[emeeting] skip %s: %s", r.get("oj_reference"), str(exc)[:140])


def refresh_committee_codes(db, listers: dict, complete: bool) -> int:
    """Bring every stored agenda's committee list in line with the archive lists read this run.

    Complete lists (every archive read) replace what is stored; otherwise they only add. An agenda
    no archive lists any more keeps what it has. Not a change of the agenda: the change trigger
    ignores this column (migration 332)."""
    A = EpEmeetingAgenda
    changed = 0
    for agenda_id, ref, home, held in db.query(A.id, A.oj_reference, A.committee_code, A.committee_codes).all():
        if ref not in listers:
            continue
        want = committee_codes({"oj_reference": ref, "committee_code": home}, listers, None if complete else held)
        if list(held or []) != want:
            db.query(A).filter(A.id == agenda_id).update({A.committee_codes: want}, synchronize_session=False)
            changed += 1
    db.commit()
    return changed


def recompose_bodies(db, apply: bool, batch: int = 100) -> tuple:
    """Rewrite each stored agenda's text from its stored items with the current composer (B047).

    A backfill of facts the agenda always had, not a change of it: each batch is written in a
    transaction that sets brubru.keep_change_signal to its own id, so updated_at holds and nothing
    is logged as a change. Returns (agendas read, texts that differ)."""
    A = EpEmeetingAgenda
    rows = db.query(A.id, A.committee_name, A.committee_code, A.meeting_date, A.items, A.agenda_pdf_url,
                    A.body_txt, A.body_html).order_by(A.id).all()
    todo = []
    for r in rows:
        body_txt, body_html = _compose_body(r.committee_name, r.committee_code, r.meeting_date, r.items or [], r.agenda_pdf_url)
        if body_txt != r.body_txt or body_html != r.body_html:
            todo.append((r.id, body_txt, body_html))
    if apply:
        for i in range(0, len(todo), batch):
            db.execute(text("SELECT set_config('brubru.keep_change_signal', txid_current()::text, true)"))
            for agenda_id, body_txt, body_html in todo[i:i + batch]:
                db.query(A).filter(A.id == agenda_id).update(
                    {A.body_txt: body_txt, A.body_html: body_html}, synchronize_session=False)
            db.commit()
    return len(rows), len(todo)


def reread_plan(index: list, archives: dict, seen: set, days: int, today: date | None = None) -> list:
    """[(reference, committee read, stub)] for every agenda the archives list with a day in the last
    `days` days and not read already this run, newest first; a joint agenda once, under the first
    committee (in index order) that lists it, as the newest-first pass files it."""
    since = (today or date.today()) - timedelta(days=days)
    plan: dict = {}
    for code, _name in index:
        for stub in archives.get(code) or []:
            ref = stub.get("ojReference")
            if not ref or ref in seen or ref in plan:
                continue
            day = _parse_date(stub.get("date") or "")
            if day is not None and day >= since:
                plan[ref] = (code, stub, day)
    return [(ref, code, stub) for ref, (code, stub, day) in sorted(plan.items(), key=lambda kv: kv[1][2], reverse=True)]


def _main(outcome: dict):
    ap = argparse.ArgumentParser(description="Backfill EP eMeeting committee agendas.")
    ap.add_argument("--committee", action="append", dest="committees",
                    help="committee code (repeatable). Default: all 26.")
    ap.add_argument("--per-committee", type=int, default=6, help="newest agendas per committee")
    ap.add_argument("--reread-days", type=int, default=0,
                    help="also re-read every agenda the archives list with a day in the last N days")
    ap.add_argument("--max-seconds", type=int, default=1500,
                    help="time budget of the re-read; it stops between agendas")
    ap.add_argument("--recompose-bodies", action="store_true",
                    help="only rewrite every stored agenda's text from its stored items (B047), without re-dating it")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    outcome["dry_run"] = args.dry_run

    if args.recompose_bodies:
        outcome["dry_run"] = True          # a one-off backfill, not a sync run: no sync_runs row
        db = SessionLocal()
        try:
            read, differ = recompose_bodies(db, apply=not args.dry_run)
        finally:
            db.close()
        log.info("[emeeting] recompose: %d agendas read, %d texts %s", read, differ,
                 "listed (dry run)" if args.dry_run else "rewritten without re-dating")
        return

    index = committee_index(args.committees)
    outcome["committees"] = len(index)
    name_by_code = {code: name for code, name in index}
    archives = read_archives([code for code, _ in index])
    listers = archive_listers(archives)
    # Every committee's archive read: the lists are whole and replace what is stored. A --committee
    # run or a failed archive read sees part of them: they only add.
    complete = not args.committees and bool(index) and all(archives.get(code) for code, _ in index)
    log.info("[emeeting] %d archives read (%s), %d agendas listed; streaming %d newest per committee",
             len(index), "all" if complete else "not all", len(listers), args.per_committee)

    db = SessionLocal()
    stats = {"agendas": 0, "agendas_new": 0, "docs": 0, "docs_new": 0}
    seen_oj = set()
    try:
        # Stream COMMITTEE BY COMMITTEE: fetch one committee, write+commit its
        # agendas (each in its own tiny transaction), then move on. Survives
        # timeouts (completed committees persist) and never holds a long txn.
        for code, name in index:
            if not archives.get(code):
                outcome["empty"].append(code)
                continue
            if args.per_committee <= 0:
                continue
            rows = fetch_committee(code, name, args.per_committee, name_by_code, stubs=archives[code])
            if not rows:
                outcome["empty"].append(code)
            # dedupe joint-committee OJs already written this run
            rows = [r for r in rows if r["oj_reference"] not in seen_oj]
            for r in rows:
                seen_oj.add(r["oj_reference"])

            if args.dry_run:
                log.info("    [%s] %d agendas, %d docs", code, len(rows),
                         sum(r["document_count"] for r in rows))
                continue
            before = stats["agendas"]
            for r in rows:
                write_agenda(db, r, listers, complete, stats, outcome)
            log.info("    [%s] %d agendas", code, stats["agendas"] - before)

        if args.reread_days > 0:
            plan = reread_plan(index, archives, seen_oj, args.reread_days)
            outcome["reread_listed"] = len(plan)
            deadline = time.monotonic() + args.max_seconds
            read = unserved = 0
            with _client() as c:
                for ref, code, stub in plan:
                    if time.monotonic() > deadline:
                        outcome["reread_stopped"] = f"time budget ({args.max_seconds}s) reached after {read} of {len(plan)} agendas"
                        break
                    row = read_agenda(c, stub, code, name_by_code.get(code), name_by_code)
                    read += 1
                    if row is None:
                        unserved += 1
                        log.info("[emeeting] eMeeting serves nothing for %s", ref)
                        continue
                    seen_oj.add(ref)
                    if not args.dry_run:
                        write_agenda(db, row, listers, complete, stats, outcome)
            outcome["reread_read"], outcome["reread_unserved"] = read, unserved
            log.info("[emeeting] re-read %d of %d agendas listed in the last %d days (%d served nothing)%s",
                     read, len(plan), args.reread_days, unserved,
                     "; " + outcome["reread_stopped"] if outcome.get("reread_stopped") else "")

        outcome["docs_new"] = stats["docs_new"]
        if not args.dry_run:
            outcome["codes_updated"] = refresh_committee_codes(db, listers, complete)
            log.info("[emeeting] DONE: %d agendas (%d new) + %d documents (%d new); %d skipped; "
                     "committee lists updated on %d agendas",
                     stats["agendas"], stats["agendas_new"], stats["docs"], stats["docs_new"],
                     outcome["skipped"], outcome["codes_updated"])
    finally:
        db.close()


if __name__ == "__main__":
    main()
