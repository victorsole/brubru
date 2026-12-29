#!/usr/bin/env python3.12
"""One scheduled sync service as its own process.

The hot and warm tiers and the journey precompute awaited these services inside the web
process. They do synchronous database, parsing and file work inside `async def`, so /health
went unanswered and Railway restarted the backend (21 to 27 Dec 2026, B093).

    python3.12 scripts/run_scheduled_service.py oeil --days 2
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.database import SessionLocal  # noqa: E402


async def _oeil(db, args):
    from services.scrapers.oeil_sync_service import OEILSyncService
    return await OEILSyncService(db=db).sync_all(
        procedures_days=args.days, documents_days=args.days, reports_days=30, skip_existing=True)


async def _eurlex(db, args):
    from services.scrapers.eurlex_sync_service import EURLexSyncService
    return await EURLexSyncService(db=db).sync_all(
        legislation_days=args.days, proposals_days=args.days, skip_existing=True)


async def _texts_adopted_rss(db, args):
    from services.scrapers.texts_adopted_sync_service import TextsAdoptedSyncService
    return await TextsAdoptedSyncService(db=db).sync_rss(skip_existing=True)


async def _commission_docs(db, args):
    from services.scrapers.commission_doc_sync_service import CommissionDocSyncService
    return await CommissionDocSyncService(db=db).sync_all(days=args.days, skip_existing=True)


async def _committee_work(db, args):
    from services.scrapers.committee_work_sync_service import CommitteeWorkSyncService
    return await CommitteeWorkSyncService(db=db).sync_all(skip_existing=True)


async def _journey_precompute(db, args):
    from services.analysis.legislative_journey_service import precompute_tracked
    return await precompute_tracked(db, limit=args.limit)


SERVICES = {
    "oeil": _oeil,
    "eurlex": _eurlex,
    "texts_adopted_rss": _texts_adopted_rss,
    "commission_docs": _commission_docs,
    "committee_work": _committee_work,
    "journey_precompute": _journey_precompute,
}


def count_line(service: str, out) -> str:
    """The line api/cron reads the run's counts from: every number the service returned, as k=v."""
    counts = " ".join(f"{k}={v}" for k, v in (out.items() if isinstance(out, dict) else ())
                      if isinstance(v, int) and not isinstance(v, bool))
    return f"[OK] {service}: {counts or str(out)[:300]}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("service", choices=sorted(SERVICES))
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--limit", type=int, default=5)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    db = SessionLocal()
    try:
        out = asyncio.run(SERVICES[args.service](db, args))
        print(count_line(args.service, out), flush=True)
        if isinstance(out, dict) and out.get("degraded"):
            # The service ran but a source refused it (committee work behind the EP's wall):
            # api/cron reads this line and records the run as degraded, not as a success.
            print(f"[SYNC_STATUS] degraded: {out['degraded']}", flush=True)
        if isinstance(out, dict) and out.get("lost"):
            print(f"[ERROR] {args.service}: {out['lost']} result(s) produced and not saved", flush=True)
            return 1
        return 0
    except Exception as exc:  # noqa: BLE001 -- the runner reads the reason from this line
        print(f"[ERROR] {args.service}: {type(exc).__name__}: {exc}", flush=True)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
