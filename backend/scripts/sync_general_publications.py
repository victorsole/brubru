"""Keep eu_general_publications level with Cellar (resource type PUB_GEN).

Daily run: the last 45 days by document date, plus every work Cellar modified in the
last 7 days. Backfill: `--from 2026-01-01 --to 2026-12-27`, read month by month.

It adds missing publications and corrects title, date and Cellar address. It never
writes over a body (the PDF job fills those) and never removes a row.

    python3.12 scripts/sync_general_publications.py                 # dry run
    python3.12 scripts/sync_general_publications.py --apply
"""
from __future__ import annotations

import argparse
import logging
import sys
import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.general_publication import EuGeneralPublication
from services.scrapers import general_publications_ingest as gp

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("sync_general_publications")

UPDATABLE = ("title", "publication_date", "cellar_uri")
CHUNK = 500
RECONCILE_FROM = date(2026, 1, 1)    # the whole span the backfill covers; recheck the cron timeout each January


def months(start: date, end: date):
    """(first, last) day pairs covering [start, end], one per calendar month."""
    first = start
    while first <= end:
        nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
        yield first, min(end, nxt - timedelta(days=1))
        first = nxt


def collect(start: date, end: date, modified_since: datetime | None, *, ask=gp.cu.post_query) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for lo, hi in months(start, end):
        rows = gp.fetch_window(lo, hi, ask=ask)
        log.info("[INFO] %s..%s: %d publication(s) at Cellar", lo, hi, len(rows))
        found.update({r["publication_id"]: r for r in rows})
    if modified_since:
        rows = gp.fetch_modified(modified_since, ask=ask)
        log.info("[INFO] modified since %s: %d publication(s)", modified_since.date(), len(rows))
        for r in rows:
            found.setdefault(r["publication_id"], r)
    return found


def plan(session, found: dict[str, dict]) -> tuple[list[dict], list[tuple]]:
    """(rows to insert, (existing row, changes)) against the table."""
    ids = list(found)
    held = {}
    for i in range(0, len(ids), CHUNK):
        q = session.query(
            EuGeneralPublication.id, EuGeneralPublication.publication_id, EuGeneralPublication.title,
            EuGeneralPublication.publication_date, EuGeneralPublication.cellar_uri,
        ).filter(EuGeneralPublication.publication_id.in_(ids[i:i + CHUNK]))
        held.update({r.publication_id: r for r in q.all()})
    inserts = [row for pid, row in found.items() if pid not in held]
    updates = []
    for pid, old in held.items():
        changes = {c: found[pid][c] for c in UPDATABLE
                   if found[pid][c] is not None and found[pid][c] != getattr(old, c)}
        if changes:
            updates.append((old, changes))
    return inserts, updates


def write(session, inserts: list[dict], updates: list[tuple]) -> None:
    for i in range(0, len(inserts), CHUNK):
        session.add_all([EuGeneralPublication(id=uuid.uuid4(), **row) for row in inserts[i:i + CHUNK]])
        session.commit()
    for old, changes in updates:
        session.query(EuGeneralPublication).filter(EuGeneralPublication.id == old.id).update(
            changes, synchronize_session=False)
    session.commit()


def run(session_factory, *, start: date, end: date, modified_since: datetime | None,
        apply: bool, ask=gp.cu.post_query, passes: int = 1, reconcile: bool = False) -> int:
    found = gp.cu.read_passes(lambda: collect(start, end, modified_since, ask=ask), passes)
    if not found:
        log.error("[ERROR] Cellar returned no publication for %s..%s: refusing to report a clean run", start, end)
        return 1
    # Short sessions: the reading above takes minutes, a connection held across it dies.
    session = session_factory()
    try:
        inserts, updates = plan(session, found)
        if reconcile:
            updates = []                 # it adds what is missing; corrections are the frequent run's
        log.info("[%s] source=%d insert=%d update=%d",
                 "APPLY" if apply else "DRY-RUN", len(found), len(inserts), len(updates))
        per_month = lambda rows: dict(sorted(Counter(str(r["publication_date"])[:7] for r in rows).items()))
        log.info("  Cellar by month %s", per_month(found.values()))
        log.info("  insert by month %s", per_month(inserts))
        for row in inserts[:5]:
            log.info("  insert %s %s | %s", row["publication_id"], row["publication_date"], row["title"][:60])
        for old, changes in updates[:5]:
            log.info("  update %s %s", old.publication_id, sorted(changes))
        if apply:
            write(session, inserts, updates)
            log.info("[OK] inserted=%d updated=%d", len(inserts), len(updates))
        if reconcile and inserts:
            print(f"[SYNC_STATUS] degraded: general publications reconcile found {len(inserts)} publication(s) "
                  f"the table lacked ({'inserted' if apply else 'not written, dry run'})", flush=True)
    finally:
        session.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    today = datetime.now(timezone.utc).date()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write; without it nothing is written")
    ap.add_argument("--dry-run", action="store_true", help="the default")
    ap.add_argument("--from", dest="start", type=date.fromisoformat, help="first document date (default: 45 days ago)")
    ap.add_argument("--to", dest="end", type=date.fromisoformat, default=today)
    ap.add_argument("--modified-days", type=int, default=7, help="0 skips the modification pass")
    ap.add_argument("--reconcile", action="store_true",
                    help="weekly: read everything from January 2026 twice; report degraded if anything was missing")
    a = ap.parse_args(argv)
    if a.apply and a.dry_run:
        ap.error("--apply and --dry-run exclude each other")
    from core.database import SessionLocal

    days = 0 if a.reconcile else a.modified_days
    since = (datetime.now(timezone.utc) - timedelta(days=days)) if days else None
    start = a.start or (RECONCILE_FROM if a.reconcile else today - timedelta(days=45))
    return run(SessionLocal, start=start, end=a.end, modified_since=since, apply=a.apply,
               passes=2 if a.reconcile or a.start else 1, reconcile=a.reconcile)   # a backfill reads twice


if __name__ == "__main__":
    sys.exit(main())
