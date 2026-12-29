"""
Fill the months in which /funding/tenders holds only open calls with 14 days or more to bid with
every other TED notice (owner decision, 28 Dec 2026). The daily read takes every notice itself
(fetch_tenders.py --all-notices); this is for publication dates before it did.

Dry run by default: for each day it compares TED's own count with the notices held and prints the
estimated database size of what is missing. --apply reads one day at a time, writes only notices not
yet held, in chunks of 500 by publication number (the table's unique key), each committed on its
own, and pauses between days so the live API is not starved. It refuses a range whose estimate is
above --max-mb.

Run: python3.12 scripts/backfill_ted_all_notices.py --from-date 2026-09-01 [--to-date 2026-12-27]
     [--apply] [--max-mb 2000] [--pause 30]
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402
from scripts.fetch_tenders import TenderFetcher  # noqa: E402
from services.tenders.ted_client import TEDClient  # noqa: E402

# A row without its XML plus its share of the indexes, from the newest rows held.
_ROW_BYTES = text(
    "SELECT (SELECT avg(pg_column_size(t.*) - coalesce(pg_column_size(t.xml_content), 0)) "
    "        FROM (SELECT * FROM tenders ORDER BY id DESC LIMIT 2000) t) "
    "     + pg_indexes_size('tenders') / greatest((SELECT count(*) FROM tenders), 1)")
# TED's publication date carries its own offset (+01:00 / +02:00): the Brussels day.
_HELD = text(
    "SELECT (publication_date AT TIME ZONE 'Europe/Brussels')::date AS day, count(*) AS n FROM tenders "
    "WHERE publication_date >= CAST(:a AS date) - 1 AND publication_date < CAST(:b AS date) + 2 "
    "AND coalesce(source, '') <> 'ft_portal' GROUP BY 1")


async def ted_totals(days: list, pause: float = 0.5) -> dict:
    """TED's own count of each day's notices (one small search a day)."""
    totals = {}
    async with TEDClient() as client:
        for day in days:
            found = await client.search_notices(publication_date_from=day, publication_date_to=day, page_size=1)
            totals[day] = found["total"]
            await asyncio.sleep(pause)
    return totals


def plan(days: list, totals: dict, held: dict, row_bytes: float) -> tuple[list, int, float]:
    """(days with something missing, notices missing, estimated MB they would add)."""
    missing = {d: totals[d] - held.get(d, 0) for d in days}
    todo = [d for d in days if missing[d] > 0]
    count = sum(missing[d] for d in todo)
    return todo, count, count * row_bytes / 1_000_000


async def run(args) -> int:
    start, end = date.fromisoformat(args.from_date), date.fromisoformat(args.to_date)
    if end < start:
        print("[ERROR] --to-date is before --from-date")
        return 1
    days = [end - timedelta(days=i) for i in range((end - start).days + 1)]     # newest first
    db = SessionLocal()
    try:
        row_bytes = float(db.execute(_ROW_BYTES).scalar() or 0)
        held = {r.day: r.n for r in db.execute(_HELD, {"a": start, "b": end}).fetchall()}
        size = db.execute(text("SELECT pg_size_pretty(pg_database_size(current_database()))")).scalar()
    finally:
        db.close()
    totals = await ted_totals(days)
    todo, count, megabytes = plan(days, totals, held, row_bytes)
    print(f"[INFO] {start} to {end}: TED published {sum(totals.values())} notices, "
          f"{sum(held.get(d, 0) for d in days)} held, {count} missing on {len(todo)} day(s)")
    print(f"[INFO] About {row_bytes / 1000:.1f} KB a notice without its XML: {megabytes:,.0f} MB more "
          f"(database now {size})")
    if not args.apply:
        print("[DRY-RUN] Nothing written. --apply to load.")
        return 0
    if megabytes > args.max_mb:
        print(f"[ERROR] The estimate is above --max-mb {args.max_mb}: nothing written")
        return 1
    for day in todo:
        stats = await TenderFetcher(all_notices=True, only_new=True).fetch_tenders(dates=[day])
        if stats.get("xml_walled"):
            # D12 (B168): ted.europa.eu stopped serving XML; stop the source for the run.
            print(f"[ERROR] Stopped at {day}: ted.europa.eu walled the notice XML "
                  f"({stats['xml_walled']} notice(s)); nothing more this run")
            return 1
        if stats.get("failed") or stats["errors"] or stats.get("incomplete_days"):
            print(f"[ERROR] Stopped at {day}: {stats['errors']} error(s); run again to resume")
            return 1
        print(f"[OK] {day}: {stats['new']} added")
        await asyncio.sleep(args.pause)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n", 1)[0])
    ap.add_argument("--from-date", required=True)
    ap.add_argument("--to-date", default=(datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat())
    ap.add_argument("--apply", action="store_true", help="Write (default: dry run).")
    ap.add_argument("--max-mb", type=float, default=2000)
    ap.add_argument("--pause", type=float, default=30, help="Seconds between days when writing.")
    return asyncio.run(run(ap.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
