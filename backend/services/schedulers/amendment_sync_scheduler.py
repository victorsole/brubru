"""
Amendment Sync Scheduler

Daily incremental sync of EP amendment documents from the EP Open Data API.

Schedule: Daily at 22:00 UTC, as a child process (scripts/sync_ep_amendments.py), so parsing
documents never holds the web process's memory or event loop.
Fetches new AM/PR documents for the current year and parses their DOCX files.

Follows the same singleton pattern as rss_scheduler.py and email_scheduler.py.

Created: February 2026
"""

import asyncio
import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from core.database import SessionLocal

logger = logging.getLogger(__name__)

_amendment_scheduler: AsyncIOScheduler | None = None


async def _daily_amendment_sync():
    """
    Background job: fetch new AM/PR/PA documents from EP Open Data API.
    Runs in its own DB session.
    """
    from services.scrapers.bulk_amendment_sync_service import BulkAmendmentSyncService

    logger.info("[AMENDMENT-SCHEDULER] Starting daily incremental sync")

    from datetime import datetime, timezone
    from services.sync.freshness import record_run

    db = SessionLocal()
    started = datetime.now(timezone.utc)
    try:
        service = BulkAmendmentSyncService(db=db)
        result = await service.sync_incremental()

        logger.info(
            f"[OK] Daily amendment sync: "
            f"{result.documents_parsed} docs parsed, "
            f"{result.amendments_stored} amendments stored, "
            f"{result.documents_skipped} skipped, "
            f"{result.documents_failed} failed, "
            f"{result.documents_unsupported} unsupported format, "
            f"{result.documents_not_found} not found, "
            f"{result.documents_deferred} left for the next run; "
            f"texts read {result.texts_filled}, not readable {result.texts_unread}, "
            f"still without text {result.texts_remaining}; "
            f"listed {result.documents_listed_by_type} "
            f"({result.duration_seconds}s)"
        )
        # A run that discovered nothing is not a quiet day. EP Open Data answers 200
        # with an error in the body, which used to read as an empty page, so this job
        # stored nothing from 3 May to 28 Sep 2026 while logging success every night
        # and leaving no durable trace at all.
        if result.errors:
            status = "failed"
        elif result.documents_discovered == 0:
            status = "failed"
            result.errors.append("discovered 0 documents: the source is down or changed")
        elif result.documents_listed_by_type.get("AM", 0) == 0 and started.timetuple().tm_yday > 45:
            # The committees table amendments all year round. Until 11 Nov 2026 a run
            # could find draft reports only and still say success: 15 of the year's 839
            # amendment documents were held, none dated after 6 July. (The list is per
            # year, so the first weeks of a year may truly hold none.)
            status = "failed"
            result.errors.append("listed 0 amendment documents (AM): the list is down or changed")
        elif result.documents_failed:
            status = "degraded"
        else:
            status = "success"
        # `failed` is the run failing (above). A document that could not be read makes the
        # run `degraded`, and its reason is recorded: until 12 Oct 2026 every such document
        # was also a run error, so `degraded` could never be reached and 41 documents kept
        # the job red for two weeks while it stored amendments normally.
        notes = list(result.errors) + list(result.document_errors)
        # Documents held without their own text are a backlog the run works through, and
        # a number on the run row: before 11 Nov 2026 nothing counted them, and 541 were
        # served with a line of metadata for a body.
        if result.texts_remaining or result.texts_unread:
            notes.insert(0, f"{result.texts_remaining} document(s) held without their text "
                            f"({result.texts_filled} read this run, {result.texts_unread} not readable)")
        if result.documents_deferred:
            notes.insert(0, f"{result.documents_deferred} listed document(s) not read yet "
                            f"(limit a run); listed {result.documents_listed_by_type}")
        record_run(
            db, source_key="ep_amendments", tier="warm", status=status,
            items_added=result.amendments_stored,
            error="; ".join(notes)[:2000] or None,
            started_at=started,
        )
    except Exception as e:
        logger.error(f"[ERROR] Daily amendment sync failed: {e}")
        record_run(db, source_key="ep_amendments", tier="warm", status="failed",
                   error=f"{type(e).__name__}: {e}", started_at=started)
    finally:
        db.close()


async def _run_amendment_sync_in_a_child():
    """Run the sync in its own process. The child records its own run; a child that dies or
    times out cannot, so that run row is written here."""
    from datetime import datetime, timezone
    from api.cron import _run_script_async

    started = datetime.now(timezone.utc)
    res = await _run_script_async("ep_amendments", "scripts/sync_ep_amendments.py", [], timeout=3600)
    if res.get("status") in ("success", "degraded"):
        return
    if res.get("status") == "skipped":
        # not started: EP's planned holiday closure (services/sync/ep_closure.py). The child wrote
        # nothing, so its run row is written here, as skipped and with the reason.
        await asyncio.to_thread(_record_child_skip, str(res.get("reason") or "")[:1000], started)
        return
    error = str(res.get("stderr_tail") or res.get("error") or res.get("reason") or "")[:1000]
    await asyncio.to_thread(_record_child_failure, error, started)


def _record_child_failure(error: str, started) -> None:
    from services.sync.freshness import record_run

    db = SessionLocal()
    try:
        record_run(db, source_key="ep_amendments", tier="warm", status="failed",
                   error=error, started_at=started)
    finally:
        db.close()


def _record_child_skip(reason: str, started) -> None:
    from services.sync.freshness import record_run

    db = SessionLocal()
    try:
        record_run(db, source_key="ep_amendments", tier="warm", status="skipped",
                   error=reason, started_at=started)
    finally:
        db.close()


def start_amendment_sync_scheduler():
    """Start the amendment sync scheduler (called from app lifespan)."""
    global _amendment_scheduler

    if _amendment_scheduler is not None:
        logger.warning("[AMENDMENT-SCHEDULER] Already running")
        return

    _amendment_scheduler = AsyncIOScheduler()

    # Daily at 22:00 UTC (04:00 until 27 Dec 2026, inside the daily tier's hours)
    _amendment_scheduler.add_job(
        _run_amendment_sync_in_a_child,
    # timezone pinned explicitly (10 Sep 2026). A bare `hour=` resolves against
    # the scheduler's default timezone, which is the HOST's local zone, while
    # this file has always documented and logged UTC. Production is a
    # python:3.11-slim container with no TZ set, so it is UTC and this was
    # accidentally correct there; on any other host it silently shifts.
        trigger=CronTrigger(hour=22, minute=0, timezone="UTC"),
        id="daily_amendment_sync",
        name="Daily EP Amendment Sync",
        replace_existing=True,
        max_instances=1,
    )

    _amendment_scheduler.start()
    logger.info("[AMENDMENT-SCHEDULER] Started (runs daily at 22:00 UTC, as a child process)")


def stop_amendment_sync_scheduler():
    """Stop the amendment sync scheduler (called from app lifespan)."""
    global _amendment_scheduler

    if _amendment_scheduler:
        _amendment_scheduler.shutdown(wait=False)
        _amendment_scheduler = None
        logger.info("[AMENDMENT-SCHEDULER] Stopped")
