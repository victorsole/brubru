"""
Cron Job Endpoints

Internal endpoints for scheduled data synchronisation tasks.
Authenticated via CRON_SECRET header, not user JWT.

Railway cron service calls these endpoints on a schedule.
"""

import logging
import re
import time as _time
from html import escape as html_escape
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Header, Query, Request
from sqlalchemy.orm import Session

from core.config import settings
from core.database import SessionLocal

logger = logging.getLogger(__name__)

# Which cron calls are still working, so the dispatcher can tell "the tier is running"
# from "the tier has finished". It cannot tell from its own connection: Railway's edge
# closes the request at ~300s and every tier runs longer, and it cannot tell from the
# ledger either, because a single source can work for 7 minutes (votes_ep, 418s) or,
# in the daily tier, for half an hour, writing nothing until it finishes.
_IN_FLIGHT: dict = {}
# Cron calls that RAN TO THE END in this process. A container replacement empties it,
# which is the point: a deploy kills whatever tier is mid-flight (the 15:00 economy tier
# of 23 Sep died after 6 of 28 sources when another session pushed), and without this a
# dispatcher that saw nothing in flight would call a truncated run green.
_COMPLETED: dict = {}
# Work an endpoint started as a background task and answered "started" for (economy batches, the
# Commission heavy tier): path -> start time, until the task ends. `_IN_FLIGHT` cannot see it, since
# its request has already returned, so the push guard saw nothing in flight while economy batch 2
# ran and a deploy cut it after 7 of 26 bodies (30 Oct 2026). Served apart from `in_flight` on
# /runs-since: the dispatcher waits while anything is in flight, and must not wait for these.
_BACKGROUND: dict = {}


def _track_background(task, path: str) -> None:
    _BACKGROUND[path] = _time.time()
    task.add_done_callback(lambda _t: _BACKGROUND.pop(path, None))


async def _track_cron_activity(request: Request):
    """Mark a cron call in flight while it runs, and record that it finished.

    The teardown of a yield dependency runs after the response, and the endpoint runs to
    completion even when the caller has gone, which is precisely the case this exists for.
    """
    path = request.url.path
    if path.endswith("/heartbeat") or path.endswith("/runs-since"):
        yield
        return
    key = f"{path}#{_time.time():.3f}"
    _IN_FLIGHT[key] = _time.time()
    ok = True
    try:
        yield
    except Exception:
        ok = False
        raise
    finally:
        _IN_FLIGHT.pop(key, None)
        _COMPLETED[path] = {"at": _time.time(), "ok": ok}


router = APIRouter(prefix="/api/cron", tags=["Cron Jobs"], dependencies=[Depends(_track_cron_activity)])


def _verify_cron_secret(authorization: str = Header(...)):
    """Verify the cron secret key from Authorization header."""
    expected = settings.CRON_SECRET
    if not expected:
        raise HTTPException(status_code=503, detail="Cron jobs not configured")

    # Accept "Bearer <secret>" or plain "<secret>"
    token = authorization.replace("Bearer ", "").strip()
    if token != expected:
        raise HTTPException(status_code=401, detail="Invalid cron secret")


@router.post("/sync/oeil")
async def cron_sync_oeil(
    authorization: str = Header(...),
    days: int = Query(default=7, ge=1, le=30),
):
    """
    Sync OEIL XML feeds (called by Railway cron every 6 hours).

    Fetches latest procedures, documents, and committee reports from OEIL.
    """
    _verify_cron_secret(authorization)

    db = SessionLocal()
    try:
        from services.scrapers.oeil_sync_service import OEILSyncService

        logger.info(f"[CRON] OEIL sync started (days={days})")

        service = OEILSyncService(db=db)
        result = await service.sync_all(
            procedures_days=days,
            documents_days=days,
            reports_days=30,
            skip_existing=True,
        )

        logger.info(
            f"[CRON] OEIL sync complete: added={result['added']}, "
            f"updated={result['updated']}, skipped={result['skipped']}"
        )

        return {
            "status": "success",
            "source": "oeil",
            "added": result["added"],
            "updated": result["updated"],
            "skipped": result["skipped"],
            "errors": result["errors"],
        }

    except Exception as e:
        logger.error(f"[CRON] OEIL sync failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"OEIL sync failed: {str(e)}")
    finally:
        db.close()


@router.post("/sync/eurlex")
async def cron_sync_eurlex(
    authorization: str = Header(...),
    days: int = Query(default=7, ge=1, le=30),
):
    """
    Sync EUR-Lex RSS feeds (called by Railway cron every 6 hours).

    Fetches latest legislation and Commission proposals from EUR-Lex.
    """
    _verify_cron_secret(authorization)

    db = SessionLocal()
    try:
        from services.scrapers.eurlex_sync_service import EURLexSyncService

        logger.info(f"[CRON] EUR-Lex sync started (days={days})")

        service = EURLexSyncService(db=db)
        result = await service.sync_all(
            legislation_days=days,
            proposals_days=days,
            skip_existing=True,
        )

        logger.info(
            f"[CRON] EUR-Lex sync complete: added={result['added']}, "
            f"updated={result['updated']}, skipped={result['skipped']}"
        )

        return {
            "status": "success",
            "source": "eurlex",
            "added": result["added"],
            "updated": result["updated"],
            "skipped": result["skipped"],
            "errors": result["errors"],
        }

    except Exception as e:
        logger.error(f"[CRON] EUR-Lex sync failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"EUR-Lex sync failed: {str(e)}")
    finally:
        db.close()


@router.post("/sync/all")
async def cron_sync_all(
    authorization: str = Header(...),
    days: int = Query(default=7, ge=1, le=30),
):
    """
    Run all sync tasks (called by Railway cron every 6 hours).

    Runs sequentially: OEIL, EUR-Lex, Committee Work, Texts Adopted, Commission Docs.
    Each source uses its own DB session. Failures are isolated (one failing doesn't stop others).
    """
    _verify_cron_secret(authorization)

    results = {}

    # OEIL sync
    db = SessionLocal()
    try:
        from services.scrapers.oeil_sync_service import OEILSyncService

        logger.info("[CRON] Starting combined sync: OEIL")
        service = OEILSyncService(db=db)
        oeil_result = await service.sync_all(
            procedures_days=days,
            documents_days=days,
            reports_days=30,
            skip_existing=True,
        )
        results["oeil"] = {
            "status": "success",
            "added": oeil_result["added"],
            "updated": oeil_result["updated"],
        }
    except Exception as e:
        logger.error(f"[CRON] OEIL sync failed: {str(e)}")
        results["oeil"] = {"status": "failed", "error": str(e)}
    finally:
        db.close()

    # EUR-Lex sync
    db = SessionLocal()
    try:
        from services.scrapers.eurlex_sync_service import EURLexSyncService

        logger.info("[CRON] Starting combined sync: EUR-Lex")
        service = EURLexSyncService(db=db)
        eurlex_result = await service.sync_all(
            legislation_days=days,
            proposals_days=days,
            skip_existing=True,
        )
        results["eurlex"] = {
            "status": "success",
            "added": eurlex_result["added"],
            "updated": eurlex_result["updated"],
        }
    except Exception as e:
        logger.error(f"[CRON] EUR-Lex sync failed: {str(e)}")
        results["eurlex"] = {"status": "failed", "error": str(e)}
    finally:
        db.close()

    # Committee Work sync (26 EP committees)
    db = SessionLocal()
    try:
        from services.scrapers.committee_work_sync_service import CommitteeWorkSyncService

        logger.info("[CRON] Starting combined sync: Committee Work")
        service = CommitteeWorkSyncService(db=db)
        cw_result = await service.sync_all(skip_existing=True)
        results["committee_work"] = {
            "status": "success",
            "added": cw_result.get("added", 0),
            "updated": cw_result.get("updated", 0),
        }
    except Exception as e:
        logger.error(f"[CRON] Committee Work sync failed: {str(e)}")
        results["committee_work"] = {"status": "failed", "error": str(e)}
    finally:
        db.close()

    # Texts Adopted sync (EP plenary votes via RSS)
    db = SessionLocal()
    try:
        from services.scrapers.texts_adopted_sync_service import TextsAdoptedSyncService

        logger.info("[CRON] Starting combined sync: Texts Adopted")
        service = TextsAdoptedSyncService(db=db)
        ta_result = await service.sync_rss(skip_existing=True)
        results["texts_adopted"] = {
            "status": "success",
            "added": ta_result.get("added", 0),
            "updated": ta_result.get("updated", 0),
        }
    except Exception as e:
        logger.error(f"[CRON] Texts Adopted sync failed: {str(e)}")
        results["texts_adopted"] = {"status": "failed", "error": str(e)}
    finally:
        db.close()

    # Commission Documents sync (COM/OJ via EUR-Lex fallback)
    db = SessionLocal()
    try:
        from services.scrapers.commission_doc_sync_service import CommissionDocSyncService

        logger.info("[CRON] Starting combined sync: Commission Documents")
        service = CommissionDocSyncService(db=db)
        cd_result = await service.sync_all(days=days, skip_existing=True)
        results["commission_docs"] = {
            "status": "success",
            "added": cd_result.get("added", 0),
            "updated": cd_result.get("updated", 0),
        }
    except Exception as e:
        logger.error(f"[CRON] Commission Documents sync failed: {str(e)}")
        results["commission_docs"] = {"status": "failed", "error": str(e)}
    finally:
        db.close()

    logger.info(f"[CRON] Combined sync complete: {results}")

    return {"status": "success", "results": results}


# ---------------------------------------------------------------------------
# Tiered cron endpoints (14 May 2026 onwards) — driven by sync_cadence.json
# ---------------------------------------------------------------------------
#
# Each tier endpoint runs a curated set of sync services / scripts in sequence,
# fail-soft per source. Called by the single Railway service `brubru-cron-sync`
# via `scripts/cron_dispatch.py`, which decides which tier(s) to fire based on
# the current UTC time.
#
# Cadence (from backend/config/sync_cadence.json):
#   hot_6h   → 00:00 / 06:00 / 12:00 / 18:00 UTC  (calendar, OEIL, EUR-Lex, plenary)
#   warm_12h → 02:00 / 14:00 UTC                  (committees, EPRS)
#   daily    → 04:00 UTC                          (consultations, comitology, specialised mirrors)
#   weekly   → Sunday 05:00 UTC                   (slow universes — FTAs, GIs, vocabs, research)
#   monthly  → 1st of month 02:00 UTC             (officials whoiswho, NAL releases check)


def _run_service(name: str, fn):
    """Run a sync coroutine with a fresh DB session. Fail-soft + log."""
    import asyncio as _asyncio
    db = SessionLocal()
    try:
        logger.info(f"[CRON] Tier sync: {name} started")
        out = _asyncio.run(fn(db)) if _asyncio.iscoroutinefunction(fn) else fn(db)
        added = (out or {}).get("added", 0) if isinstance(out, dict) else 0
        updated = (out or {}).get("updated", 0) if isinstance(out, dict) else 0
        logger.info(f"[CRON] Tier sync: {name} done (added={added}, updated={updated})")
        return {"status": "success", "added": added, "updated": updated}
    except Exception as e:
        logger.error(f"[CRON] Tier sync: {name} failed: {e}")
        return {"status": "failed", "error": str(e)}
    finally:
        db.close()


async def _run_async_service(name: str, coro_fn):
    """Async variant — awaits the coroutine in the current event loop."""
    db = SessionLocal()
    try:
        logger.info(f"[CRON] Tier sync: {name} started")
        out = await coro_fn(db)
        added = (out or {}).get("added", 0) if isinstance(out, dict) else 0
        updated = (out or {}).get("updated", 0) if isinstance(out, dict) else 0
        logger.info(f"[CRON] Tier sync: {name} done (added={added}, updated={updated})")
        return {"status": "success", "added": added, "updated": updated}
    except Exception as e:
        logger.error(f"[CRON] Tier sync: {name} failed: {e}")
        return {"status": "failed", "error": str(e)}
    finally:
        db.close()


def _kill_process_group(proc, name: str) -> None:
    """SIGKILL the child AND every process it spawned.

    The child is a process-group leader (`start_new_session=True`), so one
    `killpg` reaches its whole descendant tree. This is the entire point: the
    scripts that time out (`sync_economy.py` for europol/cepol/eeas, `sync_oj.py`,
    `scrape_eu_news.py`, `sync_ep_votes.py`) launch headless Chromium plus a
    Playwright driver, and `subprocess.run(timeout=...)` SIGKILLs ONLY the direct
    child. Chromium survived as an orphan on every timeout.

    Incident (19-22 September 2026): 7 to 11 timeouts a day for ten days orphaned
    enough processes that the web container could no longer fork at all. Every
    sync then failed with a bare `[Errno 11] Resource temporarily unavailable`
    -- EAGAIN from the spawn itself, 479 rows, ingestion dead for 3.5 days. The
    same ceiling was hit in August (`votes_ep` 49/49 failures, `pthread_create:
    Resource temporarily unavailable (11)` / `Zygote could not fork`); that round
    was treated with Chromium flags, which lowered the slope without stopping the
    accumulation. This function stops the accumulation.
    """
    import os
    import signal
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        logger.error(f"[CRON] Tier sync: {name} process group killed after timeout")
    except (ProcessLookupError, PermissionError, OSError) as exc:
        # Already reaped, or the platform refused. Fall back to the single child
        # so a timeout never leaves the caller holding a live process.
        logger.warning(f"[CRON] Tier sync: {name} killpg failed ({exc}); killing child only")
        try:
            proc.kill()
        except Exception:
            pass


_TENDERATOR_CHAIN = (
    "tenders_fetch", "tender_deadline_repair", "tender_status", "tenders", "tenders_country_repair",
    "ft_programme_calls", "ft_news_events", "ft_funding_opportunities", "ft_cascade_calls", "project_status",
    "ft_call_budgets",
    "ft_tenders_bridge",
    "tender_matching",
    "tenderator_translations_ted", "tenderator_translations_ft_tenders",
    "tenderator_translations_ft_proposals", "tenderator_translations_ft_projects",
)

# Daily jobs whose scripts write no sync_runs row of their own (measured 25 Sep
# 2026: 11 of the 29, consultations and the Have Your Say sweep among them), so
# a failure was visible only in a log line. Recorded by the tier, like the chain
# above. A script that starts recording itself must be removed from this list,
# or it gets two rows per run. Retiring a daily job: add it to
# api/sync_status._RETIRED_JOBS too, or /sync/health reports it stale until it is.
_DAILY_TIER_RECORDED = (
    "consultations", "have_your_say", "consultation_dates", "comitology", "sanctions", "infringements",
    "transparency_register", "cor", "eesc", "jrc",
    "carriage_status_notifications", "tris_titles", "eu_laws_in_force", "eu_laws_oj_reference",
    "eu_laws_legal_basis", "ted_awards", "partner_search", "ecb_reference_rates", "retention_before_2019",
    "commission_comitology_committee", "council_sanctions_regime",
)
# "tbt" left this list on 17 Oct 2026: sync_dg_grow.py records its own run as wto_tbt, so every
# night wrote two rows for one run (tests/test_sync_health_jobs.py checks no script here records).

# The other scheduled tiers' jobs, recorded the same way (17 Oct 2026). Until then 35 of their 45
# jobs wrote no sync_runs row: a failure lived in a log line only. cellar_recent had crashed on
# every run that met a non-sector-3 act since it was scheduled on 14 May 2026 (an enum value
# that never existed) and had never inserted a row; retired the same day. Each job's script must
# not record itself (tests/test_every_tier_job_recorded.py); the ones that do are left out here.
_HOT_TIER_RECORDED = (
    "oeil", "eurlex", "texts_adopted_rss", "commission_docs", "commission_doc_procedures",
    "texts_submitted", "college_agendas", "calendar", "eu_laws_bodies",
    "commission_docs_complete", "eu_laws_eurovoc",
)
_WARM_TIER_RECORDED = (
    "committee_work", "eprs_publications", "eprs_records", "eprs_full_text",
    "committee_minutes", "committee_transcripts", "auto_archive", "statement_statistics",
)
_WEEKLY_TIER_RECORDED = (
    "eic_fund_portfolio", "cordis_projects", "ft_projects_nonh2020", "project_status_weekly", "org_identities",
    "ft_participants", "fta", "trade_defence", "trade_defence_bodies", "howtheyvote_members", "gi",
    "cohesion", "cohesion_finances", "cohesion_outcomes", "eusf", "cap_payments", "commissioner_agendas",
)
_MONTHLY_TIER_RECORDED = ("officials", "euvoc_releases", "authority_labels_freshness")


def _record_tier_results(tier: str, results: dict, keys) -> None:
    """One sync_runs row per job in `keys`, from the runner's result: a failure is then visible on
    /sync/health by name and to the dispatcher, not only in a log line. Never fails the tier.

    Stamped when recorded (the tier's end), not with the job's own times: the dispatcher judges the
    rows that FINISHED after its previous verdict, so a row inserted at the tier's end with an earlier
    finish could fall behind that cursor and never be judged."""
    try:
        from services.sync.freshness import record_run
        db = SessionLocal()
        try:
            for key in keys:
                res = results.get(key)
                if not isinstance(res, dict):
                    continue
                status = res.get("status", "failed")
                record_run(db, source_key=key, tier=tier, status=status,
                           error=(None if status == "success" else
                                  str(res.get("stderr_tail") or res.get("error") or res.get("reason") or "")[:1000]))
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001 -- recording must not fail the tier
        logger.error(f"[CRON] {tier}: could not record its jobs: {e}")


class _RecordedAsDone(dict):
    """A tier's results that write each job's run row the moment the job ends. The daily and weekly
    tiers recorded all of theirs at the end until 27 Dec 2026, so a container restarted mid-tier
    (03:07 on 21 Dec and four more nights) left no trace of the jobs that had run."""

    def __init__(self, tier: str, keys) -> None:
        super().__init__()
        self.tier, self.keys_recorded, self.written = tier, frozenset(keys), set()

    def __setitem__(self, key, value) -> None:
        super().__setitem__(key, value)
        if key in self.keys_recorded:
            _record_tier_results(self.tier, {key: value}, (key,))
            self.written.add(key)

    def unrecorded(self) -> dict:
        return {k: v for k, v in self.items() if k not in self.written}


def _last_cause(stderr: str, stdout: str) -> str:
    """The line that says why: the last [ERROR] line printed (stdout, then stderr), else the
    last stderr line that is not a warning or a warning's indented source line."""
    for text in (stdout, stderr):
        errors = [ln.strip() for ln in text.splitlines() if "[ERROR]" in ln]
        if errors:
            return errors[-1]
    kept, in_warning = [], False
    for ln in stderr.splitlines():
        if re.search(r"\b\w*Warning: ", ln):
            in_warning = True
        elif not (in_warning and ln[:1].isspace()):
            in_warning = False
            if ln.strip():
                kept.append(ln.strip())
    return kept[-1] if kept else ""


def _failure_detail(stderr: str | None, stdout: str | None, returncode=None) -> str:
    """What a failed child said, for the sync_runs error column.

    The cause first (see _last_cause): a library's deprecation warning on stderr was
    recorded as the reason while the "[ERROR]" line sat on stdout (27 Dec 2026). With
    no such line, the stdout tail: scripts that fail on purpose used to leave an empty
    error (24 Sep 2026). The return code is always named, so a failure can never be
    recorded as a blank.
    """
    err = (stderr or "").strip()
    out = (stdout or "").strip()
    cause = _last_cause(err, out)
    body = cause[-500:] if cause else (("[stdout] " + out[-480:]) if out else "(no output)")
    rc = f"rc={returncode}: " if returncode is not None else ""
    return rc + body


def _run_script(name: str, script_relpath: str, args: list[str] | None = None, timeout: int = 600):
    """Run a CLI sync script as a subprocess. Fail-soft + log.

    Uses Popen rather than `subprocess.run` so that a timeout can kill the whole
    process GROUP -- see `_kill_process_group` for why that matters.
    """
    import subprocess
    import sys
    import os
    args = args or []
    backend_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script_path = os.path.join(backend_root, script_relpath)
    if not os.path.exists(script_path):
        logger.warning(f"[CRON] Tier sync: {name} script not found at {script_path}, skipping")
        return {"status": "skipped", "reason": "script_not_found"}
    proc = None
    try:
        logger.info(f"[CRON] Tier sync: {name} started ({script_relpath})")
        proc = subprocess.Popen(
            [sys.executable, script_path, *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            cwd=backend_root,
            # Makes the child a session and process-group leader, so every
            # process it spawns inherits the group and one killpg reaches all
            # of them. Without this the group is OURS, and killing it would
            # kill the backend.
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc, name)
            # Reap, but never block for ever: the pipes are inherited by the
            # descendants we just killed, and a wedged grandchild holding the
            # write end is how a "timeout" used to become a permanent hang.
            try:
                stdout, stderr = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                logger.error(f"[CRON] Tier sync: {name} did not reap within 30s of SIGKILL")
                stdout = stderr = ""
            logger.error(f"[CRON] Tier sync: {name} timed out after {timeout}s")
            return {"status": "failed", "error": f"timeout_{timeout}s",
                    "stderr_tail": f"timeout_{timeout}s; " + _failure_detail(stderr, stdout)}
        if proc.returncode == 0:
            # A child can finish its work and still owe some (25 Sep 2026: the
            # Tenderator translator detects languages on Railway but has no engine
            # to translate with). It says so with "[SYNC_STATUS] degraded: <why>"
            # on stdout; a clean exit must not turn that into a success.
            degraded = [ln.split(":", 1)[1].strip() for ln in (stdout or "").splitlines()
                        if ln.startswith("[SYNC_STATUS] degraded:")]
            if degraded:
                logger.warning(f"[CRON] Tier sync: {name} degraded: {degraded[-1][:200]}")
                return {"status": "degraded", "stderr_tail": "; ".join(degraded)[:1000],
                        "stdout_tail": (stdout or "")[-500:]}
            logger.info(f"[CRON] Tier sync: {name} done")
            return {"status": "success", "stdout_tail": (stdout or "")[-500:]}
        detail = _failure_detail(stderr, stdout, proc.returncode)
        logger.error(f"[CRON] Tier sync: {name} exited {proc.returncode}: {detail[-300:]}")
        return {"status": "failed", "returncode": proc.returncode, "stderr_tail": detail}
    except Exception as e:
        # Includes the EAGAIN spawn failure itself. Leave a breadcrumb that says
        # WHAT ran out, because the bare OSError message does not.
        logger.error(f"[CRON] Tier sync: {name} crashed: {e}")
        if isinstance(e, OSError) and e.errno == 11:
            logger.error(
                "[CRON] EAGAIN on spawn: the container is out of processes/threads. "
                "Check /api/sync/health -> process_limits."
            )
        if proc is not None:
            _kill_process_group(proc, name)
        return {"status": "failed", "error": str(e)}


async def _run_script_async(name: str, script_relpath: str, args: list[str] | None = None, timeout: int = 600):
    """Async wrapper for `_run_script`.

    `_run_script` runs a blocking `subprocess.run`. The backend is a SINGLE
    uvicorn worker (one event loop), so calling it directly from an `async def`
    cron endpoint freezes EVERY HTTP request for the whole subprocess duration.
    A fast-tier chain (news/OJ/votes) is 15+ minutes of back-to-back scripts, so
    the entire backend went unresponsive during each cron window and all MEUB
    surfaces (Calendar, Votes, cockpit) hung on "Loading..." (incident 2 Jul 2026).

    Offloading to the threadpool keeps the event loop free to serve users while
    the sync runs. subprocess.run releases the GIL while waiting on the child, so
    the loop is genuinely unblocked.
    """
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(_run_script, name, script_relpath, args, timeout)


@router.post("/sync/hot-6h")
async def cron_sync_hot_6h(
    authorization: str = Header(...),
    days: int = Query(default=2, ge=1, le=30, description="Lookback window for delta sync"),
):
    """
    Hot-tier sync (every 6 hours): OEIL + EUR-Lex + Texts Adopted/Submitted + Commission Docs +
    College agendas + Calendar + eu_laws from Cellar (and their text and EuroVoc).

    Cadence: 00:00 / 06:00 / 12:00 / 18:00 UTC. Sources where same-day freshness is a conversion lever.
    """
    _verify_cron_secret(authorization)
    results = {}

    async def _oeil(db):
        from services.scrapers.oeil_sync_service import OEILSyncService
        return await OEILSyncService(db=db).sync_all(
            procedures_days=days, documents_days=days, reports_days=30, skip_existing=True,
        )

    async def _eurlex(db):
        from services.scrapers.eurlex_sync_service import EURLexSyncService
        return await EURLexSyncService(db=db).sync_all(
            legislation_days=days, proposals_days=days, skip_existing=True,
        )

    async def _texts_adopted(db):
        from services.scrapers.texts_adopted_sync_service import TextsAdoptedSyncService
        return await TextsAdoptedSyncService(db=db).sync_rss(skip_existing=True)

    async def _commission_docs(db):
        from services.scrapers.commission_doc_sync_service import CommissionDocSyncService
        return await CommissionDocSyncService(db=db).sync_all(days=days, skip_existing=True)

    results["oeil"] = await _run_async_service("oeil", _oeil)
    results["eurlex"] = await _run_async_service("eurlex", _eurlex)
    # its own name: the feed registry's "texts_adopted" is another job (scripts/sync_texts_adopted.py)
    results["texts_adopted_rss"] = await _run_async_service("texts_adopted_rss", _texts_adopted)
    results["commission_docs"] = await _run_async_service("commission_docs", _commission_docs)
    # The register sync takes a procedure only from a title that quotes one: 1,623 of 1,627
    # documents had none (15 Oct 2026). Cellar files each proposal and its staff working
    # documents in a dossier that carries the procedure; only empty values are written.
    results["commission_doc_procedures"] = await _run_script_async(
        "commission_doc_procedures", "scripts/backfill_commission_procedure_refs.py",
        ["--apply", "--max-seconds", "480"], timeout=600)

    # Script-based syncs (no service wrapper yet)
    # Every report and motion tabled this year, from EP Open Data, with its date and text
    # (15 Oct 2026). ingest_texts_submitted.py read only the current session's page: 46
    # texts since July 2024, none dated. Same key, so the run history continues.
    results["texts_submitted"] = await _run_script_async(
        "texts_submitted", "scripts/sync_plenary_tabled_texts.py", ["--apply", "--max-seconds", "480"], timeout=600)
    results["college_agendas"] = await _run_script_async("college_agendas", "scripts/sync_college_agendas.py", [], timeout=600)
    # Tentative agendas are a DIFFERENT document from the published order of the
    # day above: they list what the College is expected to take in the next four
    # to eight weeks, and they move. Nothing fetched them until 22 Sep 2026, when
    # commission_documents held zero rows of the type. Page 1 is the newest 20,
    # which is all a daily run needs; --backfill walks the other 600.
    results["college_tentative_agendas"] = await _run_script_async("college_tentative_agendas", "scripts/sync_college_tentative_agendas.py", [], timeout=600)
    # The Commission's own document register shows a COM document on its date; Cellar and EUR-Lex RSS
    # (everything else here) can take two days (COM(2026) 546 final, 7 Oct: in Cellar on the 9th). This
    # reads the register and reports what it holds that Cellar does not; it ingests nothing. 9 Oct 2026.
    results["com_register"] = await _run_script_async("com_register", "scripts/sync_com_register.py", ["--apply", "--record"], timeout=300)
    results["calendar"] = await _run_script_async("calendar", "scripts/sync_eu_calendar.py", [], timeout=900)
    # cellar_recent (scripts/sync_eurlex_via_sparql.py) was RETIRED on 17 Oct 2026, Victor's decision. Scheduled
    # here from 14 May 2026, it crashed on every run that met a non-sector-3 act (CarriageStatusEnum.PROPOSED
    # never existed) and never wrote a row of legislative_carriages; nothing recorded the failure. New acts reach
    # eu_laws below; what it would have added (merger and State-aid notices, corrigenda) are not legislative files.
    # eu_laws had no recurring ingest until 15 Sep 2026.
    results["eu_laws_cellar"] = await _run_script_async("eu_laws_cellar", "scripts/sync_eu_laws_from_cellar.py", ["--days", "14", "--apply"], timeout=900)
    # The sync above inserts metadata only. Nothing fetched the new acts' text until 7 Oct
    # 2026, so every law published after the 2 Oct backfill reached /laws with a null body.
    results["eu_laws_bodies"] = await _run_script_async("eu_laws_bodies", "scripts/fetch_eu_law_bodies.py", ["--limit", "300", "--apply"], timeout=900)
    # commission_docs above stores a reference and a title. The CELEX, date and text were added
    # by scripts run by hand, so 110 of the 111 documents that arrived after 5 Oct 2026 served
    # no text. After the eu_laws text fetch, because an act's text is copied from there first.
    results["commission_docs_complete"] = await _run_script_async("commission_docs_complete", "scripts/complete_commission_documents.py", ["--apply", "--limit", "60"], timeout=900)
    # /laws serves policy_area as the act's EuroVoc domain (migration 276): read it for new
    # acts, and re-ask acts the Publications Office had not indexed a week ago.
    results["eu_laws_eurovoc"] = await _run_script_async("eu_laws_eurovoc", "scripts/sync_eu_law_eurovoc.py", ["--limit", "600", "--apply"], timeout=600)

    logger.info(f"[CRON] hot-6h tier sync complete: {results}")
    _record_tier_results("hot_6h", results, _HOT_TIER_RECORDED)
    return {"status": "success", "tier": "hot_6h", "results": results}


@router.post("/sync/warm-12h")
async def cron_sync_warm_12h(
    authorization: str = Header(...),
):
    """
    Warm-tier sync (every 12 hours): EP committee work + EPRS + committee minutes + committee agendas + transcripts.

    Cadence: 02:00 / 14:00 UTC. Sources that move daily but where half-day lag is acceptable.
    """
    _verify_cron_secret(authorization)
    results = {}

    async def _committee_work(db):
        from services.scrapers.committee_work_sync_service import CommitteeWorkSyncService
        return await CommitteeWorkSyncService(db=db).sync_all(skip_existing=True)

    results["committee_work"] = await _run_async_service("committee_work", _committee_work)
    results["eprs_publications"] = await _run_script_async("eprs_publications", "scripts/sync_eprs_publications.py", ["--days", "3"], timeout=900)
    # The sync stores what the RSS carries (title, date, type, summary). The record page
    # gives authors, policy areas and the English PDF; the PDF gives the text. Neither job
    # was scheduled, so 870 of 871 publications served no author (15 Oct 2026).
    results["eprs_records"] = await _run_script_async("eprs_records", "scripts/enrich_eprs_records.py", ["--apply", "--max-seconds", "600"], timeout=900)
    results["eprs_full_text"] = await _run_script_async("eprs_full_text", "scripts/backfill_eprs_full_text.py", ["--apply", "--limit", "150"], timeout=1200)
    # `sync_eprs_legislation_in_progress.py` used to run here. Its page is gone: EPRS discontinued
    # its blog on 29 Oct 2026, and the new site's "Tracking legislation in progress" page (read on
    # 2 Nov 2026) lists no file, only a link to the Legislative Train Schedule.
    results["committee_minutes"] = await _run_script_async("committee_minutes", "scripts/sync_committee_minutes.py", ["--max-pages", "2"], timeout=600)
    # Committee agendas -> My EU Calendar.
    #
    # `sync_committee_agendas.py` used to run here. It scrapes the EP "latest
    # documents" HTML page, and it is DEAD: measured again on 22 September 2026
    # it finished in 0.3 seconds with added=0, updated=0, skipped=0, errors=0 and
    # exit code 0. Nothing-fetched reported as nothing-found, on a cron, twice a
    # day, for weeks -- so the calendar silently lost every committee meeting
    # while the job stayed green. Eight meetings were missing when this was
    # found, including SANT on 28 September and AFCO, AFET, EMPL and INTA on
    # 1 October, all of them days away.
    #
    # The data was never missing: Brubru already holds it in `ep_emeeting_agendas`
    # from the eMeeting open JSON API (no WAF, plain httpx). Feed the calendar
    # from our own store instead of from a broken HTML scrape.
    # [[feedback_silent_failure_reports_success]]
    # TRIS again, same budget: throttled days still advance (see the daily tier).
    results["tris"] = await _run_script_async(
        "tris", "scripts/sync_dg_grow.py",
        ["--source", "tris", "--days", "7", "--max-seconds", "300"], timeout=420)
    results["committee_agendas"] = await _run_script_async(
        "committee_agendas", "scripts/sync_calendar_from_emeeting_agendas.py",
        ["--back", "14", "--ahead", "45", "--apply"], timeout=600)
    results["committee_transcripts"] = await _run_script_async("committee_transcripts", "scripts/sync_committee_transcripts.py", ["--days", "30", "--max", "50"], timeout=900)
    # Auto-archive items past their lifespan (adopted carriages 90d+, closed
    # consultations 30d+, stale Commission docs 180d+). Idempotent; applies.
    results["auto_archive"] = await _run_script_async("auto_archive", "scripts/auto_archive_old_items.py", [], timeout=300)
    # The text pg_stat_statements holds: over 20 MB the store is emptied, because every read of it by
    # Supabase's metrics agent then spills to disk, twice every two minutes (O249, the Disk IO budget).
    results["statement_statistics"] = await _run_script_async(
        "statement_statistics", "scripts/guard_statement_statistics.py", ["--apply"], timeout=180)

    logger.info(f"[CRON] warm-12h tier sync complete: {results}")
    _record_tier_results("warm_12h", results, _WARM_TIER_RECORDED)
    return {"status": "success", "tier": "warm_12h", "results": results}


@router.post("/precompute-journeys")
async def cron_precompute_journeys(
    authorization: str = Header(...),
    limit: int = Query(5, ge=1, le=40, description="Max dossiers to analyse this run"),
):
    """
    Precompute the legislative-journey AI analysis for tracked dossiers that are
    missing or stale. Throttled (default 5/run) so it backfills gradually. Runs
    in the warm tier alongside the committee-document syncs that feed it.
    """
    _verify_cron_secret(authorization)
    from core.database import SessionLocal
    from services.analysis.legislative_journey_service import precompute_tracked
    db = SessionLocal()
    try:
        result = await precompute_tracked(db, limit=limit)
    finally:
        db.close()
    logger.info(f"[CRON] precompute-journeys complete: {result}")
    return {"status": "success", "results": result}


@router.post("/build-procedure-snapshots")
async def cron_build_procedure_snapshots(
    authorization: str = Header(...),
    limit: int = Query(None, ge=1, description="Cap carriages (testing); omit for all"),
):
    """
    Build today's procedure-snapshot cube: one row per legislative procedure (carriage)
    with its slow state plus the five fast-signal counts (amendments, documents, committee
    work, lobby meetings, EPRS briefings). Idempotent — re-running the same day refreshes
    rows via ON CONFLICT (carriage_id, snapshot_date). Feeds the predictors' trajectory
    features. Runs once daily on a quiet hour.
    """
    _verify_cron_secret(authorization)
    from starlette.concurrency import run_in_threadpool
    from services.snapshots.snapshot_writer import write_daily_snapshots
    db = SessionLocal()
    try:
        result = await run_in_threadpool(write_daily_snapshots, db, limit=limit)
    finally:
        db.close()
    logger.info(f"[CRON] build-procedure-snapshots complete: {result}")
    return {"status": "success", "results": result}


@router.post("/fetch-social-posts")
async def cron_fetch_social_posts(
    authorization: str = Header(...),
    mode: str = Query("open", description="'open' = Bluesky/Mastodon/YouTube batch; 'x' = paced X drip"),
    limit: int = Query(None, ge=1, le=300, description="cap accounts this run (drip size)"),
    per_account: int = Query(None, ge=1, le=20, description="posts per account (x default 10)"),
    pace: float = Query(None, ge=3.0, le=30.0,
                        description="seconds between X accounts (x default 5.0; floor 3.0, never faster)"),
    empty_streak_stop: int = Query(None, ge=1, le=20,
                                   description="stop the X run after this many consecutive empty fetches (default 8)"),
    order: str = Query("verified_first", pattern="^(verified_first|oldest)$",
                       description="x only: 'verified_first' (default) or 'oldest' (pure oldest-checked-first)"),
):
    """
    Fetch recent posts from mapped social accounts (Phase 4.2 content layer). Oldest-checked
    accounts first, so each run drips through the set over time. mode='open' pulls the robust
    keyless APIs (Bluesky/Mastodon/YouTube). mode='x' drips the X accounts (1,135 enabled as of 25 Aug 2026) via the public
    syndication endpoint with slow pacing + a throttle-stop (no paid API, no IG/LinkedIn/TikTok).
    """
    _verify_cron_secret(authorization)
    from starlette.concurrency import run_in_threadpool
    from services.social.post_fetcher import run
    db = SessionLocal()
    try:
        if mode == "x":
            # prioritise_verified added 25 Aug 2026. X throttles, so every run
            # stops early on its empty-streak guard and real throughput is ~70
            # accounts/day against 1,135 enabled -- a 16-day cycle, not the 4.9
            # the slot arithmetic predicts. More slots just hit the throttle
            # more often. Spending the scarce budget on the 464 verified
            # accounts first cycles institutions, Commissioners and confirmed
            # MEPs in ~6.6 days and lets the unverified tail lag.
            #
            # order='oldest' added 15 Sep 2026 for the daily TAIL window (see
            # scripts/cron_dispatch.py, social_x_tail). verified_first starves the
            # unverified accounts outright: on 15 Sep all 466 verified X accounts were
            # fresh (oldest 9 Sep) while 618 of 689 unverified had not been checked in
            # over 7 days (oldest 12 Aug), because a throttled run never gets past the
            # verified group. The tail window reads the same queue oldest-first, which
            # today IS the unverified backlog. Same pacing floor, same throttle-stop.
            result = await run_in_threadpool(
                run, db, platforms=("x",), limit_accounts=limit or 40,
                per_account=per_account or 10, pace=pace or 5.0,
                empty_streak_stop=empty_streak_stop or 8,
                prioritise_verified=(order == "verified_first"))
        else:
            result = await run_in_threadpool(
                run, db, platforms=("bluesky", "mastodon", "youtube"),
                limit_accounts=limit or 150, per_account=10, pace=0.4)
    finally:
        db.close()
    logger.info(f"[CRON] fetch-social-posts mode={mode} complete: {result}")
    # A run that checked accounts and stored nothing because the source refused us is a
    # FAILURE, not a success (5 Oct 2026: X returned 429 for every account for weeks while
    # this route answered 200 and the queue looked busy). 503 lets the dispatcher record it.
    if mode == "x" and result.get("accounts") and result.get("fetched_ok", 0) == 0 \
            and result.get("throttled", 0) > 0:
        raise HTTPException(status_code=503, detail={"status": "throttled", "results": result})
    return {"status": "success", "results": result}


@router.post("/transcribe-pending")
async def cron_transcribe_pending(
    authorization: str = Header(...),
    limit: int = Query(3, ge=1, le=10, description="Max committee meetings to transcribe this run"),
):
    """
    Proactively transcribe PENDING committee-meeting recordings that have a ready
    HLS URL, newest-first within users' tracked / Policy-Interest committees.
    Uses Groq-hosted whisper-large-v3 (FREE tier) so the backlog drains at no cost.
    Self-heals rows stuck in TRANSCRIBING from a deploy-killed run. Throttled
    (default 3/run) and fired on otherwise-quiet hours so a run stays bounded.
    """
    _verify_cron_secret(authorization)
    result = await _run_script_async(
        "transcribe_pending",
        "scripts/transcribe_pending_committees.py",
        ["--all", "--max", str(limit), "--engine", "groq", "--reset-stuck"],
        timeout=1500,
    )
    logger.info(f"[CRON] transcribe-pending complete: {result}")
    return {"status": "success", "results": result}


@router.post("/sync/daily")
async def cron_sync_daily(
    authorization: str = Header(...),
):
    """
    Daily sync (04:00 UTC): consultations + delegated/implementing acts + TRIS + EU sanctions +
    transparency register + comitology + JRC + infringements + EESC + CoR (euagenda retired 15 Sep 2026).

    Cadence: once per day. Sources that move a few times per week.
    """
    _verify_cron_secret(authorization)
    results = _RecordedAsDone("daily", _TENDERATOR_CHAIN + _DAILY_TIER_RECORDED)

    results["consultations"] = await _run_script_async("consultations", "scripts/sync_consultations.py", [], timeout=900)
    # eu_laws.in_force follows Cellar's flag daily (16 Oct 2026: the export's snapshot of 11 Oct went stale in days);
    # the job is the column's only writer once set, and a change moves updated_at.
    results["eu_laws_in_force"] = await _run_script_async("eu_laws_in_force", "scripts/refresh_eu_laws_in_force.py", ["--apply"], timeout=1800)
    # eu_laws.oj_reference: the Official Journal citation from Cellar for a law without it (17 Oct 2026: a law imported
    # from a bulk export arrives without one; the importers no longer write the column). Keeps updated_at.
    results["eu_laws_oj_reference"] = await _run_script_async("eu_laws_oj_reference", "scripts/fill_eu_laws_oj_reference.py", ["--apply"], timeout=1800)
    # eu_laws.legal_basis: the Treaty articles and acts a law is adopted under, from Cellar, in one form, for the laws
    # never read (20 Oct 2026: four shapes from three writers; the importers no longer write it). Keeps updated_at.
    results["eu_laws_legal_basis"] = await _run_script_async("eu_laws_legal_basis", "scripts/fill_eu_laws_legal_basis.py", ["--apply"], timeout=1800)
    # Full Have Your Say sweep. The job above had only ever collected 362 of the
    # ~4,100 initiatives on the portal, so a user tracking a file could be told there
    # was no consultation on it when there was one (found 11 Aug 2026 looking for
    # initiative 16116, the ESPR delegated act on apparel textiles). This one pages
    # the whole portal and upserts on initiative_id, so the two are complementary:
    # this gives breadth, sync_consultations.py above enriches detail.
    results["have_your_say"] = await _run_script_async(
        "have_your_say", "scripts/sync_have_your_say.py", ["--apply"], timeout=1800)
    # After it, never before: the first publication date of each initiative stored that
    # night (15 Oct 2026). Its own column, published_date, which the sync never names: the
    # 2 Oct backfill wrote these dates into start_date and the sync's run of 3 Oct erased
    # 2,474 of them. Rows already dated are not asked again; upcoming initiatives with no
    # publication yet are, each night, until they have one.
    results["consultation_dates"] = await _run_script_async(
        "consultation_dates", "scripts/backfill_consultation_dates.py",
        ["--apply", "--limit", "600", "--pause", "0.2", "--max-seconds", "480"], timeout=600)
    # --max-seconds is what makes this resumable: the job stops on its own BUDGET and writes
    # its cursor, where a 900s timeout kills the process and the cursor is never written. It
    # walked from page 0 every run and died around page 120, so the same ~12,000 documents
    # were re-read three times a day while ~19,700 on later pages were never visited once.
    # 720s leaves headroom inside the 900s timeout for the committee pass and the final commit.
    results["comitology"] = await _run_script_async("comitology", "scripts/backfill_eu_comitology.py", ["--apply", "--limit", "100", "--max-seconds", "720"], timeout=900)
    # The Comitology register's committees (economy_items, /commission/comitology-committees): no
    # scheduler had ever run them; they stood at a manual run of 17 Aug 2026. Not the job above,
    # which reads comitology documents.
    results["commission_comitology_committee"] = await _run_script_async(
        "commission_comitology_committee", "scripts/sync_commission_registers.py",
        ["--register", "comitology", "--apply"],
        timeout=900)
    # The EU Sanctions Map's regimes (27 Dec 2026: their own writer, out of the economy batch).
    results["council_sanctions_regime"] = await _run_script_async(
        "council_sanctions_regime", "scripts/sync_council_sanctions.py", ["--apply"], timeout=300)
    # TRIS (25 Sep 2026): a time budget below the timeout, or a killed run records
    # nothing (it had NEVER written a Railway row). TRIS throttles hard and walks
    # a sparse id space, so a run may end early; it resumes from the frontier, and
    # the warm tier runs it twice more a day.
    results["tris"] = await _run_script_async(
        "tris", "scripts/sync_dg_grow.py",
        ["--source", "tris", "--days", "7", "--max-seconds", "480"], timeout=600)
    # TRIS titles (16 Oct 2026): a notification is shown in its own language until TRIS
    # publishes the English title, and the sync never read it again (129 titles), and 43
    # carried a section heading. Re-read a few a day; TRIS throttles.
    results["tris_titles"] = await _run_script_async(
        "tris_titles", "scripts/refresh_tris_titles.py",
        ["--apply", "--limit", "30", "--max-seconds", "240"], timeout=360)
    # WTO TBT notifications (23 Sep 2026): the sync worked but was never
    # scheduled, so the table sat at 14 May for four months. Found by the
    # Terraqui source ledger (backend/data/client_sources/).
    results["tbt"] = await _run_script_async("tbt", "scripts/sync_dg_grow.py", ["--source", "tbt"], timeout=300)
    # JRC Product Bureau (23 Sep 2026): ESPR methodology consultation calendar +
    # reports, textile preparatory study documents, into the DPP corpus that the
    # Brubru DPP connector and dpp_watch read.
    results["jrc_product_bureau"] = await _run_script_async(
        "jrc_product_bureau", "scripts/sync_jrc_product_bureau.py", [], timeout=300)
    # BOE + DOGC (8 Oct 2026): where a Spanish textile Royal Decree or a Catalan waste rule
    # first becomes binding. Before the ledger and the watch, which read what it stores. It
    # exits non-zero (and records `failed`) on a window it read nothing from.
    results["official_gazettes"] = await _run_script_async(
        "official_gazettes", "scripts/sync_official_gazettes.py", ["--apply"], timeout=300)
    # Client watches RETIRED 13 Oct 2026. They ran here from 23 Sep (the Terraqui / LIFE DPP-TEX
    # source ledger and the DPP watch, after the feeds they read). The engagement ended on
    # 12 Oct (the client cancelled) and nobody else reads either. The scripts stay
    # (scripts/client_source_ledger.py, scripts/dpp_watch.py), and so do the feeds above, which
    # also serve the Brubru DPP API. To bring a client watch back, restore the two
    # `_run_script_async` calls from git history (commit of 23 Sep 2026).
    results["sanctions"] = await _run_script_async("sanctions", "scripts/backfill_eu_sanctions.py", ["--apply", "--limit", "100"], timeout=600)
    # The Commission list lags the Official Journal (1 Oct 2026: nothing after 23 July while
    # 20 listing regulations had been published). Read the later acts' annexes into
    # eu_sanctions_oj_delta and record the gap as `sanctions_oj_delta` (degraded while it lasts).
    results["sanctions_oj_delta"] = await _run_script_async(
        "sanctions_oj_delta", "scripts/sync_sanctions_oj_delta.py", ["--apply", "--record"], timeout=600)
    results["transparency_register"] = await _run_script_async("transparency_register", "scripts/backfill_eu_transparency_register.py", ["--apply", "--limit", "1000"], timeout=900)
    results["jrc"] = await _run_script_async("jrc", "scripts/backfill_eu_jrc_datasets.py", ["--apply", "--max-pages", "5"], timeout=600)
    results["infringements"] = await _run_script_async("infringements", "scripts/backfill_infringement_summary.py", ["--apply", "--limit", "50"], timeout=600)
    # The Commission's register of infringement decisions (62,610 decisions, 25,658 cases on
    # 16 Sep 2026) behind /api/v2/commission/infringements. Reads the whole register in date
    # windows, reconciles against its total, and records a sync_runs row itself.
    results["infringement_register"] = await _run_script_async(
        "infringement_register", "scripts/sync_infringement_register.py", ["--apply"], timeout=1800)
    # EU officials (Who is Who, ~15,700). Loaded once on 5 June 2026 and never again until
    # 22 Sep, so the API served a June directory. Marks departures (capped at 10% a run)
    # and records its own sync_runs row.
    results["who_is_who"] = await _run_script_async("who_is_who", "scripts/sync_who_is_who.py", [], timeout=900)
    # Files attached to agency procurement procedures (terms of reference, forms, Q&A,
    # corrigenda, award notices) with their extracted text, behind
    # /api/v2/funding/{body}-*/{item_id}/documents (API audit, 30 Sep 2026). Live and
    # recent procedures only; a file already stored is not downloaded again. Each body
    # records its own sync_runs row (procurement_documents_<body>). Cedefop: its pages;
    # ECHA: its pages through the WAF browser; EEA and EFSA: their portal notices; EIGE:
    # its pages (paced) and the portal notices they link.
    for _body in ("cedefop", "echa", "ecdc", "eea", "efsa", "eige", "ema", "enisa"):
        results[f"procurement_documents_{_body}"] = await _run_script_async(
            f"procurement_documents_{_body}", "scripts/sync_procurement_documents.py",
            ["--body", _body, "--apply"], timeout=1200)
    # Brussels lobby news. The corpus was seeded by hand on 8 June 2026 and never
    # refreshed: the script had no schedule and wrote no run row, so 108 days of
    # ageing were invisible to /api/sync/health. 300 organisations a night rotates
    # through all 3,067 crawlable profiles in about ten days (measured: 1.75s each).
    results["brussels_lobbies"] = await _run_script_async(
        "brussels_lobbies", "scripts/sync_brussels_lobbies.py",
        ["--detect", "--recheck", "--limit", "300"], timeout=1800)
    # Change dates for the registers served live (MEPs, the College): partners syncing
    # daily filter on updated_from. Pure HTTP (no browser); the EP API rate-limits, so the
    # job runs two calls at a time and waits when told, ~5 min.
    results["live_register_snapshots"] = await _run_script_async(
        "live_register_snapshots", "scripts/snapshot_live_registers.py", ["--apply"], timeout=1800)
    results["eesc"] = await _run_script_async("eesc", "scripts/backfill_eu_eesc.py", ["--apply"], timeout=600)
    results["cor"] = await _run_script_async("cor", "scripts/backfill_eu_cor.py", ["--apply"], timeout=600)
    # euagenda RETIRED 15 Sep 2026 (Victor): the site sits behind a Cloudflare bot
    # challenge and its robots.txt reserves text-and-data-mining rights (DSM Art. 4),
    # so Brubru no longer scrapes it. Existing THIRD_PARTY rows stay as history.
    # TED (tenders). This is the INGEST -- it fetches notices published in the
    # last 2 days from api.ted.europa.eu and inserts the new ones. Until 10 Aug
    # 2026 the only job named "tenders" here was the description backfill below,
    # which is pure compute over XML already in the table: it can enrich rows but
    # can never add one. The result was 386 rows whose newest arrival was 3 Jan
    # 2026, so a Blue-tier user opened the Tenderator on a seven-month-old feed.
    # 2 days rather than 1 covers a missed run without re-reading a week.
    results["tenders_fetch"] = await _run_script_async(
        "tenders_fetch",
        "scripts/fetch_tenders.py",
        # NO --max-results. The cap of 400 (with the fetcher returning the
        # window oldest-day-first) stored exactly 400 of ~1,100-1,600 matching
        # notices a day from 8 to 11 Sep 2026. The script now scans each day in
        # full, verifies it against TED's totalNoticeCount and exits non-zero on
        # an incomplete day. Timeout sized for one new day of XML (~1,600 at
        # <= 8 req/s, plus 429 back-off measured at ~10 min under contention).
        ["--days", "2"], timeout=2700,
    )
    # TED publishes no status: the fetch stores every new notice as "open". This sets each one
    # from its notice type and deadline (services/tenders/status.py): until 23 Oct 2026 nothing
    # did, and 28,032 notices said "open" after their deadline.
    # A deadline the fetch dropped is read back from the notice's own stored XML first (28 Oct
    # 2026, O98: 163 notices held one, 97 of them passed and served as open).
    results["tender_deadline_repair"] = await _run_script_async(
        "tender_deadline_repair", "scripts/repair_tender_deadline.py", ["--apply"], timeout=300,
    )
    results["tender_status"] = await _run_script_async(
        "tender_status", "scripts/refresh_tender_status.py", ["--apply"], timeout=600,
    )
    # Enrichment pass over whatever is now in the table, including what the
    # fetch just added.
    # 3,000, not 200 (25 Sep 2026): the old cap took the same 200 oldest rows
    # every day and 99% of tenders had no description. The ingest's parser now
    # fills new rows itself; this mops up, ~0.15 s a row.
    results["tenders"] = await _run_script_async("tenders", "scripts/backfill_tenders_description.py", ["--apply", "--limit", "3000"], timeout=900)
    # Repair any country the ingest could not resolve from the search payload,
    # reading each row's own stored XML. Cheap and idempotent: rows with a valid
    # country are skipped without touching the network.
    results["tenders_country_repair"] = await _run_script_async(
        "tenders_country_repair",
        "scripts/repair_tender_country.py",
        ["--apply"], timeout=300,
    )
    # TED contract awards whose buyer is an EU institution, body or agency, with their winners
    # (/funding/tender-awards and /funding/partners, 26 Oct 2026). The last 14 days of notices;
    # only the ones not yet held are downloaded (~10 a day).
    results["ted_awards"] = await _run_script_async(
        "ted_awards", "scripts/sync_ted_awards.py", ["--apply"], timeout=1800,
    )
    # The ECB's euro reference rates (ecb_reference_rates, 29 Oct 2026): the funding lists give a
    # value in another currency in euros at the rate of the item's day (amount_eur). The last 10
    # days, two requests to the ECB Data Portal; a run that reads no rate fails.
    results["ecb_reference_rates"] = await _run_script_async(
        "ecb_reference_rates", "scripts/sync_ecb_reference_rates.py", ["--apply"], timeout=300,
    )
    # The F&T Portal's Partner Search, organisations only (/funding/partner-announcements and
    # /funding/partners, 27 Oct 2026): every profile, the announcements of the last 14 days and a
    # seventh of the older months in turn, so every announcement is read again each week.
    results["partner_search"] = await _run_script_async(
        "partner_search", "scripts/sync_ft_partner_search.py", ["--apply"], timeout=1800,
    )
    # Per-programme F&T grant calls (economy_items, item_type='grant') backing
    # /api/v2/funding/justice + /innovation-fund. Pulled from SEDIA by topic-id
    # prefix; idempotent upsert on (body_code, item_type, public_url).
    results["ft_programme_calls"] = await _run_script_async("ft_programme_calls", "scripts/ingest_ft_programme_calls.py", ["--all", "--apply"], timeout=900)
    # F&T Portal news + events (economy_items body 'ftportal') backing
    # /api/v2/funding/ft-news + /ft-events. SEDIA news/events indexes.
    results["ft_news_events"] = await _run_script_async("ft_news_events", "scripts/ingest_ft_news_events.py", ["--all", "--apply"], timeout=600)
    # F&T Portal calls: calls for proposals into ft_calls_for_proposals, and with --write-ft the
    # calls for tenders into ft_calls_for_tenders. Pulled from the SEDIA search API; idempotent
    # upsert on topic_id / tender_reference. The job key keeps its old name for the run history:
    # funding_opportunities, the table it also wrote until 23 Oct 2026, is retired (a stale
    # second copy of the same calls).
    results["ft_funding_opportunities"] = await _run_script_async(
        "ft_funding_opportunities",
        "scripts/ingest_funding_sedia.py",
        # 1800 s: since 15 Sep 2026 the job pages through EVERY open/forthcoming
        # call and tender (~30 SEDIA pages at ~10 s each) instead of a 500-row
        # budget that never reached tenders or the English records.
        ["--apply", "--limit", "500", "--write-ft"], timeout=1800,
    )

    # Calls for funding in cascade, issued by EU-funded projects: their own table since 23 Oct 2026
    # (until then folded into the topic that funds them). Every one is re-read, ~17 SEDIA pages.
    results["ft_cascade_calls"] = await _run_script_async(
        "ft_cascade_calls", "scripts/ingest_ft_cascade_calls.py", ["--apply"], timeout=900,
    )

    # Funded projects' status in one vocabulary, from the source word and the project's own dates
    # (services/funding/project_status.py, 23 Oct 2026): phases change daily as dates pass.
    results["project_status"] = await _run_script_async(
        "project_status", "scripts/refresh_project_status.py", ["--apply"], timeout=600,
    )

    # Budgets of calls for proposals, from the portal's topic file (budgetOverviewJSONItem).
    # The SEDIA ingest never writes one, and this was run once, for open LIFE calls:
    # on 15 Oct 2026 2,765 of 2,822 calls served no budget. Only empty budgets are read.
    results["ft_call_budgets"] = await _run_script_async(
        "ft_call_budgets",
        "scripts/backfill_call_budgets.py",
        ["--pattern", "%", "--status", "any", "--limit", "300", "--apply"], timeout=900,
    )

    # Bridge the EU institutions' own contract notices into `tenders`, the only
    # table the Tenderator matcher reads (29 Sep 2026: 211 open notices, Frontex's
    # EUR 12m DPS among them, had never reached a profile). Runs right after the
    # SEDIA ingest that refreshes ft_calls_for_tenders; exits 1 if it reads none.
    results["ft_tenders_bridge"] = await _run_script_async(
        "ft_tenders_bridge",
        "scripts/bridge_ft_tenders_to_tenders.py",
        ["--apply"], timeout=600,
    )

    # Tender matching, moved OUT of the web process (29 Sep 2026). It loads every
    # open tender and used to run as an in-app 05:00 UTC job, so the memory it
    # grew stayed with the always-on web container. As a subprocess it gives the
    # memory back on exit. After the bridge (institution notices included), before
    # the 07:30 UTC digest.
    results["tender_matching"] = await _run_script_async(
        "tender_matching",
        "scripts/run_tender_matching_daily.py",
        [], timeout=1500,
    )

    # Tenderator translations (MEUB-news pattern, migration 133): detect lang
    # on freshly-arrived TED + F&T rows and translate any foreign-language
    # titles into Brubru's 6 (en/es/ca/fr/it/nl). Idempotent — already-detected
    # rows are skipped. Capped per table per day so a single Railway cron run
    # stays inside the 30-min ceiling (M2M100 on CPU is ~1-3s per translation;
    # 6 langs × 2 fields per foreign row). Cheap (~seconds) when nothing new.
    results["tenderator_translations_ted"] = await _run_script_async(
        "tenderator_translations_ted",
        "scripts/backfill_tenderator_translations.py",
        ["--table", "tenders", "--limit", "100", "--batch", "20"], timeout=900,
    )
    results["tenderator_translations_ft_tenders"] = await _run_script_async(
        "tenderator_translations_ft_tenders",
        "scripts/backfill_tenderator_translations.py",
        ["--table", "ft_calls_for_tenders", "--limit", "50", "--batch", "20"], timeout=600,
    )
    results["tenderator_translations_ft_proposals"] = await _run_script_async(
        "tenderator_translations_ft_proposals",
        "scripts/backfill_tenderator_translations.py",
        ["--table", "ft_calls_for_proposals", "--limit", "50", "--batch", "20"], timeout=600,
    )
    results["tenderator_translations_ft_projects"] = await _run_script_async(
        "tenderator_translations_ft_projects",
        "scripts/backfill_tenderator_translations.py",
        ["--table", "ft_funded_projects", "--limit", "50", "--batch", "20"], timeout=600,
    )

    # Tell users when a legislative file they track has moved. Added 25 Aug
    # 2026, because until that day Brubru had NEVER sent one of these: 613
    # carriage tracks, `last_notified_at` set on zero of them ever, and the
    # notifications table untouched since 18 June. Tracking is a promise of
    # future notification and the promise had never once been kept.
    #
    # This runs AFTER the carriage/OEIL syncs above on purpose: it compares each
    # track's stored baseline against the status those syncs have just written,
    # so running it first would report yesterday's world.
    #
    # Safe to run before seeding: a track with no baseline is skipped, never
    # notified, so a fresh environment cannot fire hundreds of notifications on
    # its first night. Seed deliberately with --seed-baseline.
    results["carriage_status_notifications"] = await _run_script_async(
        "carriage_status_notifications",
        "scripts/notify_carriage_status.py",
        [], timeout=600,
    )

    logger.info(f"[CRON] daily tier sync complete: {results}")
    # What Brubru no longer keeps (services/retention.py): rows dated before 2019 that are no longer live.
    # The bulk went on 8 Dec 2026 with an export; this removes what a scraper reading its source's whole
    # history brought back. A table matching more than 5,000 rows is left alone and the run is degraded.
    results["retention_before_2019"] = await _run_script_async(
        "retention_before_2019", "scripts/purge_before_2019.py", ["--apply", "--max-rows", "5000"], timeout=600)

    # Durable run rows for the Tenderator chain (24 Sep 2026). These scripts do
    # not call record_run themselves, so the TED ingest had NO sync_runs row at
    # all: its verdicts lived only in tender_fetch_jobs, which neither
    # /api/sync/health nor the morning routine reads. A failed or incomplete
    # day would have been invisible. Recorded here from the runner's result,
    # whose failure detail now carries stdout and the return code.
    # Each row is written as its job ends (_RecordedAsDone); this takes any that were not.
    _record_tier_results("daily", results.unrecorded(), _TENDERATOR_CHAIN + _DAILY_TIER_RECORDED)

    # The jobs' verdict, every judged tier, mailed once a day when it is not healthy (17 Oct 2026).
    # /sync/health showed a job that stopped or stayed degraded, but nobody reads a page at night, and
    # the dispatcher only turns red on two failed runs in a row: a job that stops writes no run to judge.
    try:
        from api.sync_status import jobs_verdicts
        _db = SessionLocal()
        try:
            _send_jobs_alert(jobs_verdicts(_db))
        finally:
            _db.close()
    except Exception as e:  # noqa: BLE001 -- the alert must not fail the tier
        logger.error(f"[CRON] daily: jobs verdict not sent: {e}")

    return {"status": "success", "tier": "daily", "results": results}


# Economy folders (economy_items): the v2 institutional, agency and database
# endpoints (/api/v2/<body>/* + Funding & Tenders + Public Consultations). One
# sync_economy.py run per body backfills that body's news, events, publications,
# databases, tenders, grants, calls and consultations. ~45 bodies are split into
# three daily batches fired at 10:00 / 15:00 / 21:00 UTC (otherwise-quiet hours)
# so the scraper load is spread rather than hitting every EU site at once.
# `commission` is intentionally excluded: its sources (sanctions, comitology,
# GIs, trade defence, JRC, transparency register) are already on the daily and
# weekly tiers via their dedicated backfill scripts.
_ECONOMY_BATCHES: list[list[str]] = [
    # batch 0 (10:00 UTC) — financial-sector + early-alphabet bodies
    # Playwright-fed body for this window: cepol (one heavy Chromium body per
    # window so renders never overlap; see note below).
    ["dpp", "acer", "amla", "berec", "cedefop", "cpvo", "eba", "ecb", "ecb_ssm", "ecdc", "echa",
     "cinea", "easa", "ela", "cepol", "eismea", "cdt", "cjeu", "eesc", "edps", "euiss", "esdc", "hydrogen", "euratom", "chips", "sesar",
     "interoperable"],
    # batch 1 (15:00 UTC) — Playwright-fed bodies for this window: europol, rail.
    ["eea", "efca", "efsa", "eib", "eige", "eiopa", "eit", "ema", "enisa", "eppo", "era", "esm", "esma",
     "emsa", "europol", "eacea", "ercea", "epso", "eas", "eca", "cor", "edpb", "eda", "edctp3", "aviation", "cbe", "rail"],
    # batch 2 (21:00 UTC) — Playwright-fed body for this window: eeas.
    ["esrb", "etf", "eu_lisa", "eu_osha", "euaa", "euda", "eurofound", "euipo", "eurojust", "fra", "parliament", "srb",
     "euspa", "frontex", "eeas", "hadea", "rea", "cert_eu", "ombudsman", "eccc", "satcen", "eurohpc", "ihi", "f4e", "sns",
     "eugovtech"],
]
# Playwright note: cepol/europol/eeas, interoperable and eugovtech (and the
# echa-topics + eurofound resources already in the batches) render through
# headless Chromium inside the backend container. interoperable joins window 0
# and eugovtech window 2, which leaves two Chromium bodies per window rather
# than piling both into one. Both were in sync_economy's INGESTORS and in NO
# batch, so they were manually syncable and never auto-refreshed: last fetched
# 17 August 2026, six weeks stale, exactly the rail/sesar failure of June. The
# audit that catches this now runs as a test, not as a line in a memory file. They are spread one-per-window so at most one Chromium-heavy sync
# runs at 10:00 / 15:00 / 21:00 UTC. If the container OOMs on these, move the
# offending body to a local/manual refresh (drop it from this list).


# Each body's sync_economy.py run stops itself at this many seconds and keeps what it
# stored (14 Oct 2026). It was killed at 600 s instead, 17 times in the week to 13 Oct
# (ESMA 8, EIT 3, EU GovTech 2, EEAS 2, EMA 2), and recorded `failed` with no word on
# which page it was on. The longest clean run measured is 583 s (EBA), so the budget sits
# above it and the kill, kept as the backstop for a run that cannot stop, a minute later.
ECONOMY_BODY_SECONDS = 590


# Strong references to in-flight economy background tasks. Without this the
# event loop can garbage-collect a bare create_task() coroutine mid-run.
_economy_tasks: set = set()
_economy_running: set[int] = set()


async def _run_economy_batch_bg(batch: int, bodies: list[str]) -> None:
    """Run one economy batch in the background (fire-and-forget from the endpoint).

    Moved off the request path 10 Jul 2026: a batch runs ~26 heavy bodies
    sequentially (up to 600s each, several via headless Chromium), which on the
    single uvicorn worker routinely overran the dispatcher's 1800s `_fire`
    timeout and got cut off before rows committed -- economy news ingestion had
    silently frozen since ~25 June. Returning immediately lets the dispatcher's
    HTTP call finish fast; the work continues here and records its own run so
    `/api/sync/health` surfaces the tier (root cause: it never called
    record_run, so the stall was invisible).
    """
    from datetime import datetime, timezone
    from services.sync.freshness import record_run

    started = datetime.now(timezone.utc)
    results: dict = {}
    ok_count = 0
    failures: list[str] = []   # every non-success body, not just the first
    try:
        for body in bodies:
            body_started = datetime.now(timezone.utc)
            res = await _run_script_async(
                f"economy_{body}", "scripts/sync_economy.py",
                ["--body", body, "--type", "all", "--max-seconds", str(ECONOMY_BODY_SECONDS)],
                timeout=ECONOMY_BODY_SECONDS + 60,
            )
            status = res.get("status")
            results[body] = status
            detail = None
            if status == "success":
                ok_count += 1
            else:
                detail = str(res.get("stderr_tail") or res.get("error")
                             or res.get("reason") or f"rc={res.get('returncode')}")[:400]
                failures.append(f"{body}{' (degraded)' if status == 'degraded' else ''}: {detail}")

            # Record a run PER BODY, not only per batch.
            #
            # Why (found 8 September 2026). This loop is fail-soft by design -- one
            # body's scraper must never block the other 25 -- but the only run it
            # recorded was a single batch-level row, and its status was
            #     status=("success" if ok_count else "failed")
            # so the batch reported SUCCESS if any ONE of 26 bodies succeeded. 25
            # could fail silently and /api/sync/health showed green. That is the
            # `ok = count == 0 or cond` shape in
            # feedback_zero_denominator_is_not_a_pass: a check that can barely fail.
            # A per-body row makes an individual failing scraper visible on the same
            # dashboard, which is the only way the next one gets noticed.
            _db = SessionLocal()
            try:
                # `degraded` passes through: a body that stopped at its time budget
                # stored what it had, and was recorded `failed` here before 14 Oct 2026.
                record_run(
                    _db, source_key=f"economy_{body}", tier=f"economy_b{batch}",
                    status=(status if status in ("success", "degraded") else "failed"),
                    error=detail, started_at=body_started,
                    finished_at=datetime.now(timezone.utc),
                )
            finally:
                _db.close()

        # Tenderator translations for economy_items funding rows, AFTER all
        # bodies so freshly-arrived foreign agency rows get their 6-language
        # cache. Capped per batch to stay within budget.
        res_tr = await _run_script_async(
            "tenderator_translations_agency",
            "scripts/backfill_tenderator_translations.py",
            ["--table", "economy_items", "--funding-only", "--limit", "100", "--batch", "20"],
            timeout=900,
        )
        results["tenderator_translations_agency"] = res_tr.get("status")
        logger.info(f"[CRON] economy batch {batch} sync complete: {results}")

        db = SessionLocal()
        try:
            # Three states, not two. "success if ok_count" made a 1-of-26 batch
            # look identical to a 26-of-26 batch.
            if ok_count == len(bodies):
                batch_status = "success"
            elif ok_count:
                batch_status = "degraded"
            else:
                batch_status = "failed"
            record_run(
                db, source_key="cron_dispatch", tier=f"economy_b{batch}",
                status=batch_status,
                items_added=ok_count, started_at=started,
                finished_at=datetime.now(timezone.utc),
                error=(None if batch_status == "success"
                       else f"{ok_count}/{len(bodies)} bodies ok; failed: "
                            + "; ".join(failures)[:900]),
            )
        finally:
            db.close()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(f"[CRON] economy batch {batch} background run failed: {exc}")
        db = SessionLocal()
        try:
            record_run(
                db, source_key="cron_dispatch", tier=f"economy_b{batch}",
                status="failed", error=str(exc)[:500], started_at=started,
                finished_at=datetime.now(timezone.utc),
            )
        finally:
            db.close()
    finally:
        _economy_running.discard(batch)


@router.post("/sync/economy")
async def cron_sync_economy(
    batch: int = Query(0, ge=0, le=2, description="Economy body batch (0=10:00, 1=15:00, 2=21:00 UTC)."),
    authorization: str = Header(...),
):
    """
    Economy folders sync (daily, batched): refreshes the v2 institutional,
    agency and database endpoints backed by economy_items -- news, events,
    publications, databases, tenders/grants/calls and agency consultations --
    across ~45 EU bodies. Split into three batches (10:00 / 15:00 / 21:00 UTC)
    to spread scraper load. Fail-soft per body: one body's scraper failing
    never blocks the rest.

    Runs the batch as a BACKGROUND task and returns immediately so the
    dispatcher's HTTP call cannot time out and kill the run mid-flight. Records
    a freshness run at the end (visible in /api/sync/health). Cadence: once per
    day per body. `commission` is excluded here; its heavy bulk sub-datasets run
    on the dedicated `/sync/commission-heavy` weekly tier (Sunday 07:00 UTC).
    """
    _verify_cron_secret(authorization)
    import asyncio
    bodies = _ECONOMY_BATCHES[batch] if 0 <= batch < len(_ECONOMY_BATCHES) else []
    if not bodies:
        return {"status": "noop", "tier": f"economy_b{batch}", "bodies": 0}
    if batch in _economy_running:
        return {"status": "already_running", "tier": f"economy_b{batch}", "bodies": len(bodies)}
    _economy_running.add(batch)
    task = asyncio.create_task(_run_economy_batch_bg(batch, bodies))
    _economy_tasks.add(task)
    _track_background(task, f"/api/cron/sync/economy?batch={batch}")
    task.add_done_callback(_economy_tasks.discard)
    return {"status": "started", "tier": f"economy_b{batch}", "bodies": len(bodies)}


# ---- Commission heavy bulk datasets (weekly) -------------------------------
# The 5 large economy_items sub-types under body_code='commission' that NO other
# cron tier covers. Bulk reference universes (tens-to-hundreds of thousands of
# rows) that move slowly; without this tier they went stale ~2 months (frozen
# since June 2026 until the 17 Aug 2026 general DB update surfaced it). Each
# syncs one at a time via sync_economy --no-bodies (500-row batched commits +
# reconnect-on-drop), so a 100k-row upsert stays gentle on the pooled connection.
_COMMISSION_HEAVY_TYPES: list[str] = [
    "rasff_notification",  # RASFF food-safety alerts (~32k)
    "tariff_ruling",       # EBTI binding tariff rulings (~76k; slow EBTI export)
    "tariff_code",         # TARIC tariff codes (~13k)
    "funding_recipient",   # FTS funding recipients (~186k)
]
# DG COMP cases: state aid (weekly since June) and DMA, which had no scheduler (last read 17 Aug 2026).
_COMPETITION_CASE_TYPES: tuple = ("state_aid_case", "dma_case")
_commission_heavy_running: set = set()
_commission_heavy_tasks: set = set()


async def _run_commission_heavy_bg() -> None:
    """Run the heavy commission datasets one after another, each recorded on its own.

    One sync_runs row per type (commission_<type>), written as each finishes, so a push that kills
    the tier keeps what already ran and a failure is named. The dispatcher's own row is `degraded`
    when any type failed: it used to be `success` when one type of six worked (27 Dec 2026: state
    aid did not run and nothing said so).
    """
    from datetime import datetime, timezone
    from services.sync.freshness import record_run

    started = datetime.now(timezone.utc)
    jobs = [(f"commission_{t}", "scripts/sync_economy.py",
             ["--body", "commission", "--type", t, "--no-bodies", "--fail-on-error"])
            for t in _COMMISSION_HEAVY_TYPES]
    # RASFF against the only independent official list (27 Dec 2026); read-only.
    jobs.append(("commission_rasff_check", "scripts/check_rasff_irasff.py", []))
    # The expert groups register has its own writer (27 Dec 2026).
    jobs.append(("commission_expert_group", "scripts/sync_commission_registers.py",
                 ["--register", "expert_groups", "--apply"]))
    # DG COMP's cases come from its open-data files, with their own writer (27 Dec 2026).
    jobs += [(f"commission_{t}", "scripts/sync_competition_cases.py", ["--type", t, "--apply"])
             for t in _COMPETITION_CASE_TYPES]
    # The year before is re-saved too: 556 of its rows were never loaded (read 27 Dec 2026).
    jobs.append(("commission_funding_recipient_previous", "scripts/sync_economy.py",
                 ["--body", "commission", "--type", "funding_recipient", "--no-bodies", "--fail-on-error",
                  "--fts-previous-year"]))
    # The FTS file's own columns (migration 313) beside the rows just loaded (26 Oct 2026).
    jobs.append(("fts_commitments", "scripts/sync_fts_commitments.py", ["--apply"]))
    failed: list = []
    try:
        for key, script, args in jobs:
            res = await _run_script_async(key, script, args, timeout=1800)
            _record_tier_results("commission_heavy", {key: res}, (key,))
            if res.get("status") != "success":
                detail = (res.get("stderr_tail") or res.get("error")
                          or res.get("reason") or f"rc={res.get('returncode')}")
                failed.append(f"{key}: {str(detail)[:200]}")
        logger.info(f"[CRON] commission-heavy sync complete: {len(jobs) - len(failed)}/{len(jobs)} ok")
        db = SessionLocal()
        try:
            record_run(
                db, source_key="cron_dispatch", tier="commission_heavy",
                status=("success" if not failed else "degraded" if len(failed) < len(jobs) else "failed"),
                items_added=len(jobs) - len(failed), started_at=started,
                finished_at=datetime.now(timezone.utc),
                error=(f"{len(failed)}/{len(jobs)} jobs failed; " + "; ".join(failed))[:1000] if failed else None,
            )
        finally:
            db.close()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(f"[CRON] commission-heavy background run failed: {exc}")
        db = SessionLocal()
        try:
            record_run(
                db, source_key="cron_dispatch", tier="commission_heavy",
                status="failed", error=str(exc)[:500], started_at=started,
                finished_at=datetime.now(timezone.utc),
            )
        finally:
            db.close()
    finally:
        _commission_heavy_running.discard(0)


@router.post("/sync/commission-heavy")
async def cron_sync_commission_heavy(authorization: str = Header(...)):
    """
    Commission heavy bulk datasets (weekly, Sunday 07:00 UTC): the 5 large
    economy_items sub-types under body_code='commission' that no other cron tier
    covers -- RASFF food-safety alerts, DG COMP
    state-aid cases, EBTI tariff rulings, TARIC tariff codes, and FTS funding
    recipients. Bulk reference universes (tens-to-hundreds of thousands of rows)
    that move slowly; without this tier they were frozen ~2 months (stuck since
    June 2026 until the 17 Aug general DB update).

    Runs as a BACKGROUND task (returns immediately) so the dispatcher's HTTP call
    cannot time out. Each sub-type syncs one at a time via sync_economy
    --no-bodies (its own 500-row batched commits + reconnect-on-drop). Records a
    freshness run for /api/sync/health.
    """
    _verify_cron_secret(authorization)
    import asyncio
    if 0 in _commission_heavy_running:
        return {"status": "already_running", "tier": "commission_heavy"}
    _commission_heavy_running.add(0)
    task = asyncio.create_task(_run_commission_heavy_bg())
    _commission_heavy_tasks.add(task)
    _track_background(task, "/api/cron/sync/commission-heavy")
    task.add_done_callback(_commission_heavy_tasks.discard)
    return {"status": "started", "tier": "commission_heavy", "types": len(_COMMISSION_HEAVY_TYPES)}


# ---- Weekly Cellar reconciles --------------------------------------------
# Each sync reads its whole span again and inserts what a rolling window missed (the Cellar query
# answers short at random). One after the other, on Saturday night, away from the warm Cellar
# syncs and from each other; at worst 2 h 40. The --reconcile flags come with 71587d2e.
_CELLAR_RECONCILE_JOBS: tuple = (
    # (ledger key, script, arguments, seconds)
    ("cjeu_case_law_full_year", "scripts/sync_economy.py",
     ("--body", "cjeu", "--type", "case_law", "--full-year", "--fail-on-error"), 3600),
    ("reconcile_register_documents", "scripts/sync_register_documents_cellar.py", ("--apply", "--reconcile"), 2700),
    ("reconcile_register_bodies", "scripts/fetch_register_bodies_from_cellar.py", ("--apply", "--limit", "200"), 900),
    ("reconcile_secondary_acts", "scripts/sync_secondary_acts_cellar.py", ("--apply", "--reconcile"), 900),
    ("reconcile_general_publications", "scripts/sync_general_publications.py", ("--apply", "--reconcile"), 600),
    ("reconcile_general_publication_bodies", "scripts/fetch_general_publication_bodies.py",
     ("--apply", "--limit", "50", "--workers", "2"), 900),
)
_cellar_reconcile_running: set = set()
# The warm and fast tiers read Cellar too, and the pause between requests holds inside one process
# only: the reconcile waits for them, for at most this long.
_TIERS_READING_CELLAR = ("/api/cron/sync/tier/warm", "/api/cron/sync/tier/fast")
_RECONCILE_WAIT_MAX = 600
_RECONCILE_WAIT_STEP = 60


def _brussels_now():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Europe/Brussels"))


def _reconcile_deadline(start):
    """The next 01:55 Brussels time: the 02:00 hot tier needs the one worker."""
    from datetime import timedelta
    end = start.replace(hour=1, minute=55, second=0, microsecond=0)
    return end if end > start else end + timedelta(days=1)


async def _wait_for_the_cellar_tiers() -> None:
    """Wait while the warm or fast tier runs, up to the cap, and record how long."""
    import asyncio
    from datetime import datetime, timezone
    from services.sync.freshness import record_run

    started, waited, seen = datetime.now(timezone.utc), 0, set()
    while True:
        running = {key.split("#")[0] for key in _IN_FLIGHT if key.split("#")[0] in _TIERS_READING_CELLAR}
        if not running or waited >= _RECONCILE_WAIT_MAX:
            break
        seen |= running
        await asyncio.sleep(_RECONCILE_WAIT_STEP)
        waited += _RECONCILE_WAIT_STEP
    note = None
    if waited:
        note = f"waited {waited} s for {', '.join(sorted(seen))}"
        if running:
            note += "; still running at the cap, started anyway"
        logger.info(f"[CRON] cellar reconcile {note}")
    db = SessionLocal()
    try:
        record_run(db, source_key="cellar_reconcile_wait", tier="cellar_reconcile",
                   status="degraded" if running else "success", error=note,
                   started_at=started, finished_at=datetime.now(timezone.utc))
    finally:
        db.close()


async def _run_cellar_reconcile_bg() -> None:
    """One job at a time, each with its own run row; a failure never stops the next. A job whose
    time limit reaches past 01:55 is not started: next week reads the same span again."""
    from datetime import timedelta
    deadline = _reconcile_deadline(_brussels_now())
    try:
        try:
            await _wait_for_the_cellar_tiers()
        except Exception as exc:  # noqa: BLE001 - the wait is a courtesy; its failure never skips the jobs
            logger.warning(f"[CRON] cellar reconcile: wait not completed or recorded: {exc}")
        for key, script, args, timeout in _CELLAR_RECONCILE_JOBS:
            if _brussels_now() + timedelta(seconds=timeout) > deadline:
                why = f"skipped: its {timeout} s limit would run past 01:55 Brussels time"
                logger.warning(f"[CRON] cellar reconcile: {key} {why}")
                res = {"status": "degraded", "stderr_tail": why}
            else:
                res = await _run_script_async(key, script, list(args), timeout=timeout)
            _record_tier_results("cellar_reconcile", {key: res}, (key,))
    finally:
        _cellar_reconcile_running.discard(0)


@router.post("/sync/cellar-reconcile")
async def cron_sync_cellar_reconcile(authorization: str = Header(...)):
    """Weekly full reconcile of the Cellar syncs (Saturday 23:00 Brussels time), in the background."""
    _verify_cron_secret(authorization)
    import asyncio
    if 0 in _cellar_reconcile_running:
        return {"status": "already_running", "tier": "cellar_reconcile"}
    _cellar_reconcile_running.add(0)
    task = asyncio.create_task(_run_cellar_reconcile_bg())
    _commission_heavy_tasks.add(task)
    _track_background(task, "/api/cron/sync/cellar-reconcile")
    task.add_done_callback(_commission_heavy_tasks.discard)
    return {"status": "started", "tier": "cellar_reconcile", "jobs": len(_CELLAR_RECONCILE_JOBS)}


# ---- Scraper-health detector (nightly) -------------------------------------
# Runs scripts/scraper_health.py in confirm mode: a DB fetched_at scan narrows to
# stale/empty candidates, then a live ingest-run confirms broken vs cron-gap. Only
# ALERTS when a scraper is BROKEN/ERROR on >= 2 consecutive nightly runs -- a single
# run can trip a source rate-limit and false-positive -- tracked by the
# consecutive_fails counter in scraper_health_state.
# The concurrency guard is a LEASE (a start timestamp), not a boolean.
#
# It used to be `set()` with the release in `_run_scraper_health_bg`'s `finally`.
# On 22 Aug 2026 a run wedged inside the detector, so the `finally` never ran,
# the flag stayed set for the life of the process, and every subsequent nightly
# POST returned "already_running" and wrote nothing. The detector was silent for
# two nights and nothing anywhere said so. A `finally` that lives inside the
# thing that can hang is not a release mechanism.
#
# A lease expires on wall-clock instead, so a wedged run self-heals on the next
# nightly tick rather than needing a redeploy.
_SCRAPER_HEALTH_DEADLINE_S = 20 * 60   # a healthy confirm run takes ~2.5 min
# At most this many LIVE scraper runs a night, stalest first. Measured 24 Sep 2026:
# 6 live checks took 138s, so ~23s each; 30 is ~11.5 minutes against the 20-minute
# deadline. The whole set is covered in a few nights instead of never.
_SCRAPER_HEALTH_LIVE_BUDGET = 30
_SCRAPER_HEALTH_LEASE_S = 40 * 60      # 2x the deadline; the job runs once a day
_scraper_health_started_at: float | None = None
_scraper_health_tasks: set = set()


def _scraper_health_lease_held() -> bool:
    """True only while a run is genuinely in flight and inside its lease."""
    if _scraper_health_started_at is None:
        return False
    return (_time.monotonic() - _scraper_health_started_at) < _SCRAPER_HEALTH_LEASE_S

_SCRAPER_HEALTH_UPSERT = """
    INSERT INTO scraper_health_state
      (body_code, item_type, consecutive_fails, last_status, rows_count, last_parse, detail, last_checked)
    VALUES (:b, :t, :init_cf, :st, :rows, :parse, :detail, now())
    ON CONFLICT (body_code, item_type) DO UPDATE SET
      consecutive_fails = CASE WHEN :is_break
          THEN scraper_health_state.consecutive_fails + 1 ELSE 0 END,
      last_status = EXCLUDED.last_status, rows_count = EXCLUDED.rows_count,
      last_parse = EXCLUDED.last_parse, detail = EXCLUDED.detail, last_checked = now()
    RETURNING consecutive_fails
"""


async def _run_scraper_health_bg() -> None:
    """Run the detector, update consecutive-fail counters, log/record confirmed breaks."""
    global _scraper_health_started_at
    import asyncio as _asyncio
    from datetime import datetime, timezone
    from sqlalchemy import text as _text
    from services.sync.freshness import record_run

    started = datetime.now(timezone.utc)
    confirmed: list[str] = []
    try:
        import scripts.scraper_health as sh
        # confirm mode does blocking live scraper runs -> off the event loop, and
        # under a hard deadline. `to_thread` cannot be cancelled, so on timeout the
        # worker thread is abandoned; that is deliberate and safe. `sh.run` reads
        # DB state up front and closes the connection before the slow part, and
        # all the writing happens HERE, in the caller. An abandoned thread
        # therefore touches nothing -- it just finishes into the void.
        # A live-check budget, so the run FINISHES. Without it the detector spent
        # three nights in a row (21-23 Sep 2026) hitting the deadline below and
        # storing nothing at all, because the writes happen after this await.
        results = await _asyncio.wait_for(
            _asyncio.to_thread(sh.run, "confirm", None, _SCRAPER_HEALTH_LIVE_BUDGET),
            timeout=_SCRAPER_HEALTH_DEADLINE_S,
        )
        db = SessionLocal()
        try:
            for r in results:
                is_break = r["cls"] in ("BROKEN", "ERROR")
                cf = db.execute(_text(_SCRAPER_HEALTH_UPSERT), {
                    "b": r["body"], "t": r["type"],
                    "init_cf": 1 if is_break else 0, "is_break": is_break,
                    "st": r["cls"], "rows": r["rows"], "parse": r.get("parse"),
                    "detail": r["detail"],
                }).scalar()
                if is_break and cf and cf >= 2:
                    confirmed.append(f'{r["body"]}/{r["type"]} (x{cf}): {r["detail"]}')
            db.commit()
            record_run(
                db, source_key="cron_dispatch", tier="scraper_health",
                status="success", items_added=len(confirmed), started_at=started,
                finished_at=datetime.now(timezone.utc),
                error=(None if not confirmed else "CONFIRMED BREAKS: " + "; ".join(confirmed[:12])),
            )
        finally:
            db.close()
        if confirmed:
            logger.warning(f"[CRON] scraper-health {len(confirmed)} CONFIRMED break(s): {confirmed}")
        else:
            logger.info(f"[CRON] scraper-health OK ({len(results)} scrapers, no confirmed breaks)")
    except Exception as exc:  # noqa: BLE001 - every failure must leave a trace
        # A failure used to reach only logger.warning, so `sync_runs` had no row
        # and /api/sync/health showed nothing: the run was indistinguishable from
        # a run that never happened. Record it.
        kind = "TIMEOUT" if isinstance(exc, (_asyncio.TimeoutError, TimeoutError)) else type(exc).__name__
        detail = f"{kind}: {str(exc)[:200]}" if str(exc) else kind
        if kind == "TIMEOUT":
            detail = f"TIMEOUT: exceeded {_SCRAPER_HEALTH_DEADLINE_S}s (thread abandoned)"
        logger.warning(f"[CRON] scraper-health run failed: {detail}")
        try:
            db2 = SessionLocal()
            try:
                record_run(
                    db2, source_key="cron_dispatch", tier="scraper_health",
                    status="failed", items_added=0, started_at=started,
                    finished_at=datetime.now(timezone.utc), error=detail,
                )
            finally:
                db2.close()
        except Exception as rec_exc:  # noqa: BLE001
            logger.warning(f"[CRON] scraper-health could not record failure: {rec_exc}")
    finally:
        # Released HERE and, if this coroutine never gets here, by lease expiry
        # in the endpoint. Two independent releases, because one of them lives
        # inside the thing that can hang.
        _scraper_health_started_at = None


@router.post("/scraper-health")
async def cron_scraper_health(authorization: str = Header(...)):
    """
    Scraper-health detector (nightly, 23:00 UTC). Runs scripts/scraper_health.py in
    confirm mode: a fast fetched_at scan narrows to stale/empty candidates, a live
    ingest-run confirms broken vs cron-gap, and a retry filters transient blips.
    Persists a per-(body,item_type) consecutive-fail counter in scraper_health_state
    and logs/records CONFIRMED breaks (BROKEN/ERROR on >= 2 consecutive runs -- a
    single run can trip a source rate-limit). Fire-and-forget background task so the
    dispatcher's HTTP call cannot time out. The result IS now visible in
    /api/sync/health (`scrapers`) -- until 24 Aug 2026 this docstring claimed it
    was while that endpoint iterated a hardcoded ("fast", "warm") and could not
    show it.
    """
    _verify_cron_secret(authorization)
    import asyncio
    global _scraper_health_started_at
    if _scraper_health_lease_held():
        held_s = int(_time.monotonic() - (_scraper_health_started_at or 0))
        return {"status": "already_running", "tier": "scraper_health",
                "held_for_s": held_s}
    # Past the lease, a previous run is presumed wedged: take over rather than
    # decline for ever. Say so, so a recurring takeover is visible as a symptom.
    if _scraper_health_started_at is not None:
        logger.warning(
            "[CRON] scraper-health lease expired after "
            f"{int(_time.monotonic() - _scraper_health_started_at)}s -- previous run "
            "presumed wedged; taking over")
    _scraper_health_started_at = _time.monotonic()
    task = asyncio.create_task(_run_scraper_health_bg())
    _scraper_health_tasks.add(task)
    task.add_done_callback(_scraper_health_tasks.discard)
    return {"status": "started", "tier": "scraper_health"}


@router.post("/sync/weekly")
async def cron_sync_weekly(
    authorization: str = Header(...),
):
    """
    Weekly sync (Sunday 05:00 UTC): funded projects + FTAs + GIs + cohesion datasets + trade defence + commissioners.

    Cadence: once per week. Slow-moving universes.
    """
    _verify_cron_secret(authorization)
    results = _RecordedAsDone("weekly", _WEEKLY_TIER_RECORDED)

    # Council ART research papers. The corpus held four HAND-WRITTEN ART rows until
    # 24 Sep 2026 and none of them were real: the first URL checked answered "Page not
    # found" and no title appeared on the Council's listing. The listing itself renders
    # fine for our browser (no Scrape.do credits), so it is read here instead.
    results["council_art"] = await _run_script_async(
        "council_art", "scripts/sync_council_art.py", ["--apply"], timeout=600)

    # EU-funded projects (ft_funded_projects). Nothing ran either loader until 23 Oct 2026 (CORDIS
    # last read 6 May, the F&T Portal 15 Jun) though the endpoint said weekly. CORDIS serves Horizon
    # Europe, H2020 and FP7 as dumps it refreshes about monthly; a dump already read is skipped. The
    # F&T Portal serves every other programme, crawled in a browser. Then the status rule, so a new
    # project never serves the source's word, then ft_participants, which derives from these rows.
    results["cordis_projects"] = await _run_script_async(
        "cordis_projects", "scripts/ingest_cordis_projects.py", ["--programme", "all", "--apply"],
        timeout=2700)
    results["ft_projects_nonh2020"] = await _run_script_async(
        "ft_projects_nonh2020", "scripts/ingest_ft_projects_nonh2020.py", ["--apply"], timeout=3600)
    results["project_status_weekly"] = await _run_script_async(
        "project_status_weekly", "scripts/refresh_project_status.py", ["--apply"], timeout=600)
    # The VAT -> PIC pairing /funding/partners joins FTS beneficiaries with, from the consortia just read.
    results["org_identities"] = await _run_script_async(
        "org_identities", "scripts/refresh_org_identities.py", ["--apply"], timeout=600)

    # The EIC Fund's investees (Tenderator's EIC drawer). Unscheduled until 27 Dec 2026.
    results["eic_fund_portfolio"] = await _run_script_async(
        "eic_fund_portfolio", "scripts/scrape_eic_fund_portfolio.py", ["--apply"], timeout=600)

    # ft_participants, derived from the participant payload already stored on
    # ft_funded_projects. Weekly because its source (funded projects) moves
    # slowly, and the whole pass is a re-read of data we hold: no network.
    results["ft_participants"] = await _run_script_async(
        "ft_participants",
        "scripts/derive_ft_participants.py",
        ["--apply"], timeout=1800,
    )
    # --apply --limit 20 re-read all ~1,650 agreements until 20 Oct 2026 (--limit capped dry runs
    # only) and the timeout killed it. Now: the new ones plus the 20 refreshed longest ago, inside
    # a budget that leaves the listing phase and the final commit room in the timeout.
    results["fta"] = await _run_script_async(
        "fta", "scripts/backfill_eu_trade_agreements.py",
        ["--apply", "--limit", "20", "--max-seconds", "1500"], timeout=1800)
    # --days, not --limit: --limit only caps a DRY run, so "--apply --limit 20" re-walked
    # 1995-now and re-hydrated every known act oldest-first, timing out before 2026.
    # The table stopped at 12 May 2026 (15 Sep 2026 finding). A 21-day window covers a
    # missed weekly run; a full walk is a manual backfill (memory/specialised_backfill_queue.md).
    results["trade_defence"] = await _run_script_async("trade_defence", "scripts/backfill_eu_trade_defence.py", ["--apply", "--days", "21"], timeout=1800)
    # ...and that window is also why 977 of 1,528 measures held no body on 24 September
    # 2026: every act listed before this job existed falls outside any --days window, so
    # nothing was ever going to hydrate it, and the note above sent the job to a manual
    # backfill queue that no one runs. This drains it a bounded slice at a time, newest
    # first, and is resumable by construction: a measure leaves the queue once it has a
    # body, so a killed run costs only the slice it was on. Bounded by TIME, not by a
    # count: 25 recent measures took 354s (14.2s each) from Cellar XHTML, but the older
    # ones fall back to a PDF fetch plus text extraction and are slower, so a slice sized
    # from that rate would overrun on exactly the acts this backlog is made of. The count
    # is a generous cap; --max-seconds is the bound that matches the caller's timeout, and
    # it stops between measures so the run ends with a verdict instead of being killed.
    results["trade_defence_bodies"] = await _run_script_async(
        "trade_defence_bodies", "scripts/backfill_eu_trade_defence.py",
        ["--apply", "--fill-missing-bodies", "300", "--max-seconds", "1200"], timeout=1800)
    # MEPs, political groups and group memberships from HowTheyVote. Nothing ran this: the
    # tables had been empty since migration 014 created them, because the groups step died
    # on a 63-character label in a VARCHAR(20) and took the whole transaction with it
    # (migration 240 widened it). Weekly, because membership changes with a resignation or
    # a group switch, not daily. `--members-only` deliberately leaves out member_votes:
    # that file is ~16M rows and is a storage decision, not a sync.
    results["howtheyvote_members"] = await _run_script_async(
        "howtheyvote_members", "scripts/import_howtheyvote.py", ["--members-only"], timeout=1800)
    # Do the CELEX values we publish actually exist in EUR-Lex? A fabricated CELEX is
    # indistinguishable from a real one from the inside: it is well formed and builds a
    # plausible EUR-Lex URL that simply 404s for whoever follows it. 9.9% of ours were
    # wrong and we learned it from a customer (GovClipping, 25 Sep 2026). This samples the
    # newest rows, where a parser producing rubbish would show up first, and FAILS into
    # sync_runs above a threshold so the ledger tells us next time.
    results["celex_exists_audit"] = await _run_script_async(
        "celex_exists_audit", "scripts/audit_celex_exists.py",
        ["--sample", "600", "--record"], timeout=900)
    results["gi"] = await _run_script_async("gi", "scripts/backfill_eu_gi.py", ["--apply", "--limit", "50"], timeout=900)
    results["cohesion"] = await _run_script_async("cohesion", "scripts/backfill_eu_cohesion_datasets.py", ["--apply", "--limit", "50"], timeout=900)
    # Per-fund cohesion finance + outcome data backing /api/v2/funding/<fund>[/outcomes].
    results["cohesion_finances"] = await _run_script_async("cohesion_finances", "scripts/backfill_cohesion_finances.py", ["--all", "--apply"], timeout=900)
    results["cohesion_outcomes"] = await _run_script_async("cohesion_outcomes", "scripts/backfill_cohesion_outcomes.py", ["--all", "--apply"], timeout=1800)
    results["eusf"] = await _run_script_async("eusf", "scripts/backfill_eusf.py", ["--apply"], timeout=300)
    results["cap_payments"] = await _run_script_async("cap_payments", "scripts/backfill_cap_payments.py", ["--all", "--apply"], timeout=300)
    results["commissioner_agendas"] = await _run_script_async("commissioner_agendas", "scripts/backfill_commissioner_agenda_bodies.py", ["--apply", "--limit", "50"], timeout=600)

    logger.info(f"[CRON] weekly tier sync complete: {results}")
    _record_tier_results("weekly", results.unrecorded(), _WEEKLY_TIER_RECORDED)
    return {"status": "success", "tier": "weekly", "results": results}


@router.post("/sync/monthly")
async def cron_sync_monthly(
    authorization: str = Header(...),
):
    """
    Monthly sync (1st of month 02:00 UTC): officials whoiswho + EU Vocabularies releases check.

    Cadence: once per month. Corpora and release cycles.
    """
    _verify_cron_secret(authorization)
    results = {}

    results["officials"] = await _run_script_async("officials", "scripts/backfill_officials_country.py", ["--apply"], timeout=1800)
    results["euvoc_releases"] = await _run_script_async("euvoc_releases", "scripts/check_euvoc_releases.py", [], timeout=600)
    results["authority_labels_freshness"] = await _run_script_async("authority_labels_freshness", "scripts/check_authority_labels_freshness.py", [], timeout=300)

    logger.info(f"[CRON] monthly tier sync complete: {results}")
    _record_tier_results("monthly", results, _MONTHLY_TIER_RECORDED)
    return {"status": "success", "tier": "monthly", "results": results}


@router.post("/sync/ep-emeeting")
async def cron_sync_ep_emeeting(
    authorization: str = Header(...),
    reread_days: int = Query(0, ge=0, le=1000, description="Also re-read every agenda of the last N days (Sunday run)."),
):
    """
    EP eMeeting committee documents (daily 08:00 UTC).

    Refreshes `ep_emeeting_agendas` and `ep_emeeting_documents` from the open EP
    eMeeting JSON API. These feed SIX My EU Bubble surfaces -- Position Analysis,
    Votes (voting lists), Commission documents, In committee, My EU Calendar
    (agenda backfill) and Transcripts (minutes).

    WHY THIS EXISTS (26 August 2026): it did not. `sync_ep_emeeting.py` had no
    cron entry in either the dispatcher or this module, so it ran only when a
    human ran it. The last hand-run was mid-July, and by 26 August the store's
    newest meeting was 15 July while the EP had already published 17 agendas for
    August and September -- including a LIBE agenda three weeks old and the
    joint-committee agendas for the 1-2 September committee week. A 16,000-row
    dataset behind six product surfaces was frozen for six weeks and nothing
    said so. Committee documents land days BEFORE a meeting, which is precisely
    when the freeze costs the most.
    """
    _verify_cron_secret(authorization)
    # Sunday (16 Dec 2026, O282): the twice-daily run re-reads only each committee's 12 newest
    # agendas, while minutes and late language versions arrive weeks later (27 older agendas had
    # changed unseen). reread_days adds every agenda of that span, inside a 25-minute budget.
    args = ["--per-committee", "12"]
    if reread_days:
        args += ["--reread-days", str(reread_days), "--max-seconds", "1500"]
    result = await _run_script_async(
        "ep_emeeting", "scripts/sync_ep_emeeting.py", args,
        timeout=3000 if reread_days else 1800,
    )
    logger.info(f"[CRON] ep_emeeting sync complete: {result}")
    return {"status": "success", "tier": "ep_emeeting", "result": result}


def _send_staleness_email(stale: list[dict]) -> None:
    """Ping the operator when fast MEUB feeds miss their refresh window."""
    if not stale:
        return
    recipient = settings.ALERT_EMAIL or settings.SMTP_USER
    if not recipient:
        logger.warning("[CRON] Stale feeds but no ALERT_EMAIL/SMTP_USER configured")
        return
    try:
        from services.email_service import EmailService
        rows = "".join(
            f"<li><strong>{s['label']}</strong> — last success: "
            f"{s['last_success_at'] or 'never'}</li>"
            for s in stale
        )
        html = (
            "<p>Heads up — these MEUB feeds have not refreshed within their "
            "window and may be showing stale data:</p>"
            f"<ul>{rows}</ul>"
            "<p>Check the Railway cron logs and the source endpoints.</p>"
        )
        if EmailService().send(
            to=recipient,
            subject=f"[Brubru] {len(stale)} MEUB feed(s) went stale",
            html_body=html,
        ):
            logger.info("[CRON] Staleness email sent to %s (%d feeds)", recipient, len(stale))
        else:
            logger.error("[CRON] Staleness email could not be sent to %s (%d feeds)", recipient, len(stale))
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("[CRON] Staleness email failed: %s", exc)


def _jobs_alert(verdicts: dict) -> tuple[str, str] | None:
    """(subject, html) for the scheduled jobs that need a look, every judged tier, or None."""
    lines = {}  # one line per job, its first reason (a failed job can also be stale)
    for tier, verdict in verdicts.items():
        if verdict.get("error"):
            lines[(tier, "")] = f"<li><strong>{tier}</strong>: could not be judged ({html_escape(verdict['error'][:200])})</li>"
            continue
        by_job = {d["job"]: d for d in verdict.get("detail", [])}
        for job in verdict.get("failing", []):
            lines.setdefault((tier, job), f"<li><strong>{tier} / {job}</strong>: last run {by_job[job]['last_status']}"
                                          f" ({html_escape((by_job[job].get('error') or '')[:200])})</li>")
        for job in verdict.get("stale", []):
            lines.setdefault((tier, job), f"<li><strong>{tier} / {job}</strong>: no run since {by_job[job]['last_run']}"
                                          f" (limit {by_job[job]['stale_after_hours']} h)</li>")
        for job in verdict.get("degraded_too_long", []):
            lines.setdefault((tier, job), f"<li><strong>{tier} / {job}</strong>: degraded, "
                                          f"{by_job[job]['degraded_too_long']} (last success "
                                          f"{by_job[job]['last_success'] or 'never'})</li>")
    if not lines:
        return None
    html = ("<p>These scheduled jobs need a look (from /api/sync/health, jobs):</p>"
            f"<ul>{''.join(lines.values())}</ul>"
            "<p>Retired and accepted jobs are not listed; see the page for every job.</p>")
    return f"[Brubru] {len(lines)} scheduled job(s) need a look", html


def _send_jobs_alert(verdicts: dict) -> None:
    """Mail the operator the jobs' verdicts when one is not healthy, as the fast tier does for feeds."""
    alert = _jobs_alert(verdicts)
    if not alert:
        return
    recipient = settings.ALERT_EMAIL or settings.SMTP_USER
    if not recipient:
        logger.warning("[CRON] Scheduled jobs need a look but no ALERT_EMAIL/SMTP_USER configured")
        return
    from services.email_service import EmailService
    if EmailService().send(to=recipient, subject=alert[0], html_body=alert[1]):
        logger.info("[CRON] Scheduled jobs alert sent to %s", recipient)
    else:
        logger.error("[CRON] Scheduled jobs alert could not be sent to %s", recipient)


# A run that is a problem for the cron verdict: it failed, or it stopped itself at its
# time budget (freshness.BUDGET_STOP). `previous_problem` is the same source's run before
# it (skipped runs and laptop runs aside), `last_good_at` its latest run that delivered.
_PROBLEM = ("({t}.status NOT IN ('success', 'ok', 'skipped', 'degraded') "
            "OR ({t}.status = 'degraded' AND {t}.error LIKE (:budget || '%')))")
_RUNS_SINCE_SQL = f"""
    SELECT r.source_key, r.tier, r.status, r.started_at, r.finished_at,
           {_PROBLEM.format(t='r')} AS problem,
           p.problem AS previous_problem,
           g.last_good_at
      FROM sync_runs r
      LEFT JOIN LATERAL (
            SELECT {_PROBLEM.format(t='q')} AS problem
              FROM sync_runs q
             WHERE q.source_key = r.source_key AND q.runner IS DISTINCT FROM 'local'
               AND q.status <> 'skipped' AND q.started_at < r.started_at
             ORDER BY q.started_at DESC LIMIT 1) p ON true
      LEFT JOIN LATERAL (
            SELECT max(q.finished_at) AS last_good_at
              FROM sync_runs q
             WHERE q.source_key = r.source_key AND q.runner IS DISTINCT FROM 'local'
               AND q.status IN ('success', 'ok', 'degraded') AND q.finished_at <= r.finished_at) g ON true
     WHERE r.started_at > now() - (:m || ' minutes')::interval
       AND r.runner IS DISTINCT FROM 'local'
     ORDER BY r.started_at
"""


@router.get("/runs-since")
async def cron_runs_since(
    minutes: int = 120,
    authorization: str = Header(...),
):
    """What this container has recorded in the last `minutes`, for the dispatcher to judge by.

    Why (23 Sep 2026): the dispatcher fires a tier over the public URL and waits for the
    response, but Railway's edge closes the request at 300 seconds and every real tier runs
    far longer than that (fast 1,317s, warm 728s, daily 1,242s, economy 1,778s on 23 Sep).
    The dispatcher read that 502 as a failed tier and exited 1, so EVERY hour that fired a
    tier went red and mailed a crash, whatever the scrapers had done. The work itself is
    unaffected: the backend keeps running the tier after the caller goes away, which is
    exactly why the answer has to be read from `sync_runs` instead of from the response.

    Local rows (a developer's laptop writes to the same table) are excluded, as in the tier
    health verdict.

    Each row also says whether the same source's previous run was a problem and when it
    last delivered (14 Oct 2026): the dispatcher calls a source's first failure a first
    failure, not a red run.
    """
    _verify_cron_secret(authorization)
    from sqlalchemy import text
    from services.sync.freshness import BUDGET_STOP
    minutes = max(1, min(int(minutes), 720))
    db = SessionLocal()
    try:
        rows = db.execute(text(_RUNS_SINCE_SQL), {"m": minutes, "budget": BUDGET_STOP}).mappings().all()
        server_now = db.execute(text("SELECT now()")).scalar()
    finally:
        db.close()
    oldest: dict = {}
    for k, t0 in _IN_FLIGHT.items():
        p = k.split("#")[0]
        oldest[p] = max(oldest.get(p, 0.0), _time.time() - t0)
    return {
        "minutes": minutes,
        # The database's clock, which stamps the ledger: the dispatcher records its verdict
        # at THIS instant, so the next run judges exactly the rows that finished after it.
        "now": server_now.isoformat() if server_now else None,
        # How long each call has been working, so a tier that never ends can be called hung.
        "in_flight_seconds": {p: round(a, 1) for p, a in oldest.items()},
        # What is still working right now. An empty list is the only honest way for the
        # dispatcher to know a detached tier has ended.
        "in_flight": sorted(k.split("#")[0] for k in _IN_FLIGHT),
        # Background work still running (an economy batch): what a push would cut. The
        # dispatcher does not wait for it; the push guard does.
        "background": sorted(_BACKGROUND),
        "background_seconds": {p: round(_time.time() - t0, 1) for p, t0 in _BACKGROUND.items()},
        # ...and which calls reached their end IN THIS PROCESS, so "nothing in flight"
        # after a container replacement cannot pass as "the tier finished".
        "completed": {p: {"seconds_ago": round(_time.time() - v["at"], 1), "ok": v["ok"]}
                      for p, v in _COMPLETED.items()},
        "runs": [{"source_key": r["source_key"], "tier": r["tier"], "status": r["status"],
                  "started_at": r["started_at"].isoformat() if r["started_at"] else None,
                  "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
                  "problem": bool(r["problem"]),
                  "previous_problem": r["previous_problem"],
                  "last_good_at": r["last_good_at"].isoformat() if r["last_good_at"] else None}
                 for r in rows],
    }


@router.post("/heartbeat")
async def cron_heartbeat(authorization: str = Header(...), judged_at: Optional[str] = None):
    """Dispatcher liveness ping.

    `scripts/cron_dispatch.py` fires this every hour regardless of which tiers
    run, so `/api/sync/health` can tell whether the hourly Railway cron is
    actually alive (vs the app being up but the cron not scheduled).

    With `judged_at` (9 Oct 2026) it instead records where the dispatcher's verdict
    stopped: a `cron_judged` row stamped with that instant. The next run judges every
    source that finished after it, so a tier that outlives one dispatcher run is judged
    by the next one instead of being reported as a crash.
    """
    _verify_cron_secret(authorization)
    from datetime import datetime as _dt
    from services.sync.freshness import record_run
    db = SessionLocal()
    try:
        if judged_at:
            try:
                at = _dt.fromisoformat(judged_at)
            except ValueError:
                raise HTTPException(status_code=400, detail="judged_at must be an ISO timestamp")
            record_run(db, source_key="cron_judged", tier="heartbeat", status="ok", items_added=0,
                       started_at=at, finished_at=at)
        else:
            record_run(db, source_key="cron_dispatch", tier="heartbeat", status="ok", items_added=0)
    finally:
        db.close()
    return {"status": "ok"}


@router.post("/sync/tier/{tier}")
async def cron_sync_tier(
    tier: str,
    authorization: str = Header(...),
):
    """
    Run every MEUB feed registered for a cadence tier, recording freshness.

    Railway cron calls this: `fast` every ~3h (News, My OJ, Votes), `warm`
    every ~6h (Calendar, Transcripts, Lobby Meetings, Parliamentary Questions).
    Each source runs as a fail-soft subprocess; one failure never blocks the
    others. After the `fast` tier, any feed past its staleness window triggers
    an operator email.
    """
    _verify_cron_secret(authorization)

    from datetime import datetime, timezone
    from services.sync.source_registry import sources_for_tier
    from services.sync.freshness import record_run, find_stale

    if tier not in ("fast", "warm"):
        raise HTTPException(status_code=400, detail="tier must be 'fast' or 'warm'")

    at = _brussels_now()
    specs = [s for s in sources_for_tier(tier) if s.due(at)]
    results: dict = {}
    stale: list[dict] = []
    db = SessionLocal()
    try:
        for spec in specs:
            started = datetime.now(timezone.utc)
            res = await _run_script_async(spec.key, spec.script, list(spec.args), timeout=spec.timeout)
            status = res.get("status", "failed")
            err = res.get("stderr_tail") or res.get("error") or res.get("reason")
            # An AUDIT source exits non-zero to say "I found gaps", which is it
            # working. Only a genuine crash (no returncode -- a timeout or a
            # spawn failure) is a real failure for these. See SourceSpec.is_audit.
            if getattr(spec, "is_audit", False) and status == "failed" and res.get("returncode"):
                status = "degraded"
            record_run(
                db,
                source_key=spec.key,
                tier=tier,
                status=status,
                error=(err if status != "success" else None),
                started_at=started,
                finished_at=datetime.now(timezone.utc),
            )
            results[spec.key] = status

        if tier == "fast":
            stale = find_stale(db, tier="fast")
            if stale:
                _send_staleness_email(stale)
    finally:
        db.close()

    return {"tier": tier, "ran": results, "stale_fast": [s["key"] for s in stale]}


@router.post("/sync/authority-labels")
async def cron_sync_authority_labels(
    authorization: str = Header(...),
    nal: str = Query(default=None, description="Restrict to one NAL (e.g. corporate-body)"),
    lang: str = Query(default=None, description="Restrict to one language (en|fr|es|ca|it|nl)"),
    limit: int = Query(default=None, ge=1, le=100000, description="Cap concepts per NAL"),
):
    """
    Daily EU authority-label sync (Phase 1, EU Vocabularies arc).

    Runs scripts/sync_eu_authority_labels.py as a child process and records the run. Until
    27 Dec 2026 it ran inside the web process, where its row-by-row writes held the only event
    loop and a kill for memory took the web server, and the tier running in it, with it.
    """
    _verify_cron_secret(authorization)
    args: list[str] = []
    if nal:
        args += ["--nal", nal]
    if lang:
        args += ["--lang", lang]
    if limit:
        args += ["--limit", str(limit)]
    res = await _run_script_async("authority_labels", "scripts/sync_eu_authority_labels.py", args, timeout=1500)
    _record_tier_results("daily", {"authority_labels": res}, ("authority_labels",))
    return {"status": res.get("status", "failed"), "source": "eu_authority_labels"}


@router.post("/daily-brief")
def cron_daily_brief(
    authorization: str = Header(...),
):
    """
    Scrape EU news and save the day's top headlines to daily_briefs. Sends no email.

    Called by the dispatcher at 10:00 Brussels every day. The daily emails stopped in May
    (the Brubru Brief, reviewed and sent by hand, replaced them), but until 2 Nov 2026 this
    route still called send_daily_brief_batch: 107 people a day, stopped only because SMTP is
    closed on Railway's Hobby plan.
    """
    _verify_cron_secret(authorization)

    import asyncio
    import subprocess
    import sys
    import os

    results = {}

    # Scrape EU news and save to daily_briefs table
    try:
        logger.info("[CRON] Daily brief: scraping EU news portals")
        script_path = os.path.join(os.path.dirname(__file__), '..', 'scripts', 'scrape_eu_news.py')
        proc = subprocess.run(
            [sys.executable, script_path, '--save', '--hours', '24'],
            # 63 s on a quiet machine (6 Oct 2026); 180 s failed when other tiers ran.
            capture_output=True, text=True, timeout=420,
            cwd=os.path.dirname(script_path),
        )
        if proc.returncode == 0:
            results["scrape"] = {"status": "success", "output": proc.stderr[-500:] if proc.stderr else ""}
            logger.info("[CRON] Daily brief: news scrape complete")
        else:
            results["scrape"] = {"status": "failed",
                                 "error": _failure_detail(proc.stderr, proc.stdout, proc.returncode)[-300:]}
            logger.error(f"[CRON] Daily brief: scrape failed: {proc.stderr[-200:]}")
    except Exception as e:
        logger.error(f"[CRON] Daily brief: scrape error: {str(e)}")
        results["scrape"] = {"status": "failed", "error": str(e)}

    return {"status": "success", "results": results}
