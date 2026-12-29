"""
EU Calendar Sync Service.

Coordinates syncing calendar events from all sources into the database.
Follows the committee_work_sync_service.py pattern.

Sources:
- EP Calendar JSON (local files)
- Council meetings calendar (web scraper)
- Commission college meetings (generator)

Created: February 2026
"""

import json
import os
import tempfile
import logging
import re
import time
from datetime import datetime, date, timedelta
from typing import Dict, Any, List, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.orm import Session

from core.database import get_db, SessionLocal
from models.eu_calendar import (
    EUCalendarEvent,
    InstitutionEnum,
    EventTypeEnum,
    EventStatusEnum,
)
from knowledge_base.eu_calendar_institutions import COMMISSIONER_DG_2024, get_policy_areas_for_event
from services.scrapers.ep_calendar_loader import fetch_ep_sittings, load_ep_calendar
from services.scrapers.ec_college_scraper import generate_college_meetings
from services.scrapers.council_calendar_loader import load_council_meetings, load_ecb_meetings

logger = logging.getLogger(__name__)


def ep_calendar_years(today: Optional[date] = None) -> List[int]:
    """The EP calendar years a sync covers: last year, this year and next."""
    y = (today or date.today()).year
    return [y - 1, y, y + 1]


def _meeting_key(start: date, institution: Any, configuration: Optional[str],
                 event_type: Any = None, title: Optional[str] = None) -> tuple:
    """One Council meeting across sources: its first day, institution, configuration (the file's EDUC
    is the live calendar's EYCS; a European Council has none) and whether it is informal, so that an
    informal ministerial does not hide a formal Council of the same day."""
    informal = getattr(event_type, "value", event_type) == "informal_meeting" or "informal" in (title or "").lower()
    return (start, getattr(institution, "value", institution),
            {"EDUC": "EYCS"}.get(configuration, configuration) or None, informal)


def _back_up_calendar_rows(rows: List[Dict[str, Any]]) -> str:
    """The rows about to be deleted, whole, to a file and to the log (the log outlives a
    container's disk). Raises if the file cannot be written."""
    lines = json.dumps(rows, default=str, ensure_ascii=False)
    fd, path = tempfile.mkstemp(prefix="removed_council_calendar_rows_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(lines)
    logger.warning(f"[INFO] backup of {len(rows)} calendar rows to be deleted ({path}): {lines}")
    return path


class EUCalendarSyncService:
    """Syncs EU calendar events from all sources."""

    def __init__(self, db: Optional[Session] = None):
        self._db = db

    def _get_db(self) -> Session:
        if self._db:
            return self._db
        return SessionLocal()

    def _should_close_db(self) -> bool:
        return self._db is None

    def sync_all(self) -> Dict[str, Any]:
        """Sync from all sources."""
        results = []

        # EP Calendar: last year, this year and next (16 Dec 2026: was a fixed 2025 + 2026, so no 2027
        # plenary day could ever be written).
        for year in ep_calendar_years():
            result = self.sync_ep_calendar(year)
            results.append(result)

        # Commission college meetings
        result = self.sync_ec_college(months_ahead=6)
        results.append(result)

        # LIVE Council + European Council scrape from consilium, first: the file below skips
        # the meetings it holds. sync_council_meetings is synchronous (headless-Chromium WAF
        # fetcher), so call it directly: no asyncio, no event loop.
        try:
            results.append(self.sync_council_meetings(months_ahead=6))
        except Exception as e:
            logger.warning(f"[WARN] Council live sync skipped in sync_all: {e}")

        # Council dates from the files (the Council register), for what the live calendar does
        # not hold. Every year a file may exist for (B213: this was a fixed 2026).
        for year in ep_calendar_years():
            results.append(self.sync_council_json(year))

        # ECB Governing Council meetings
        for year in ep_calendar_years():
            results.append(self.sync_ecb_meetings(year))

        # TRIS standstill deadlines (24 Sep 2026)
        try:
            results.append(self.sync_tris_standstills())
        except Exception as e:
            logger.warning(f"[WARN] TRIS standstill sync skipped in sync_all: {e}")

        # JRC Product Bureau consultation workshops (28 Sep 2026)
        try:
            results.append(self.sync_jrc_product_bureau_workshops())
        except Exception as e:
            logger.warning(f"[WARN] JRC Product Bureau workshop sync skipped in sync_all: {e}")

        # Commission DG + executive-agency events (the ~50 DG event-page URLs)
        try:
            results.append(self.sync_dg_events())
        except Exception as e:
            logger.warning(f"[WARN] DG events sync skipped in sync_all: {e}")

        # Individual Commissioner agendas (their scheduled meetings)
        try:
            results.append(self.sync_commissioner_agendas())
        except Exception as e:
            logger.warning(f"[WARN] Commissioner agenda sync skipped in sync_all: {e}")

        # College tentative-agenda enrichment (what the College will adopt)
        import asyncio as _asyncio
        try:
            results.append(_asyncio.run(self.sync_college_agendas()))
        except RuntimeError:
            pass  # already inside a running loop (handled by the committee block below)
        except Exception as e:
            logger.warning(f"[WARN] College agenda sync skipped in sync_all: {e}")

        # EP Committee agendas (async)
        import asyncio
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # Already in async context, schedule as task
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor() as pool:
                    agenda_result = loop.run_in_executor(
                        pool,
                        lambda: asyncio.run(self.sync_committee_agendas())
                    )
            else:
                agenda_result = loop.run_until_complete(self.sync_committee_agendas())
                results.append(agenda_result)
        except RuntimeError:
            # No event loop, create one
            agenda_result = asyncio.run(self.sync_committee_agendas())
            results.append(agenda_result)
        except Exception as e:
            logger.warning(f"[WARN] Committee agenda sync skipped in sync_all: {e}")

        total_added = sum(r["added"] for r in results)
        total_updated = sum(r["updated"] for r in results)
        total_errors = sum(r["errors"] for r in results)

        logger.info(
            f"[OK] Calendar sync complete: "
            f"{total_added} added, {total_updated} updated, {total_errors} errors"
        )

        return {
            "results": results,
            "total_added": total_added,
            "total_updated": total_updated,
            "total_errors": total_errors,
        }

    def sync_ep_calendar(self, year: int, sittings: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Sync EP calendar events for a specific year.

        Plenary days come from the Parliament's own list of sittings for every day it covers (16 Dec
        2026, B029): the hand-made file put 32 of 2025's plenary days a week early. When that list
        cannot be read nothing is written, rather than the file's days. Plenary rows of this source
        that the sittings do not confirm are then removed (see _prune_ep_plenary)."""
        start_time = time.time()
        result = {"source": f"ep_calendar_{year}", "added": 0, "updated": 0, "skipped": 0, "errors": 0, "removed": 0}

        try:
            if sittings is None:
                sittings = fetch_ep_sittings(year)
            if sittings is None:
                logger.error(f"[ERROR] EP {year}: the Parliament's list of sittings could not be read; nothing written")
                result["errors"] += 1
                return result
            events_data = load_ep_calendar(year, sittings)
            if not events_data:
                logger.warning(f"[WARN] No EP calendar data for {year}")
                return result

            db = self._get_db()
            try:
                for event_data in events_data:
                    try:
                        self._upsert_event(db, event_data, result)
                    except Exception as e:
                        logger.warning(f"[WARN] Failed to upsert EP event: {e}")
                        result["errors"] += 1

                if sittings and not result["errors"]:
                    self._prune_ep_plenary(db, year, sittings, events_data, result)
                db.commit()
            finally:
                if self._should_close_db():
                    db.close()

        except Exception as e:
            logger.error(f"[ERROR] EP calendar sync failed for {year}: {e}")
            result["errors"] += 1

        result["duration_seconds"] = round(time.time() - start_time, 2)
        logger.info(
            f"[OK] EP {year}: {result['added']} added, "
            f"{result['updated']} updated, {result['skipped']} skipped"
        )
        return result

    def _prune_ep_plenary(self, db: Session, year: int, sittings: List[Dict[str, Any]],
                          events_data: List[Dict[str, Any]], result: Dict[str, Any]) -> None:
        """Remove this source's plenary rows the Parliament's sittings do not confirm, from 1 January to
        the last sitting listed: rows from an older id form or an older file (53 on 16 Dec 2026). Rows
        another source wrote (agenda items, votes) are not touched, nor a row a user subscribed to or
        archived (counted and logged instead). A sittings list much shorter than the file's plenary days
        over the same span is read as cut short: nothing is removed."""
        until = max(s["date"] for s in sittings)
        file_days = [e for e in load_ep_calendar(year)
                     if e["event_type"] == "plenary_session" and e["start_date"] <= until]
        if len(sittings) < 0.8 * len(file_days):
            logger.error(f"[ERROR] EP {year}: {len(sittings)} sittings listed to {until} against {len(file_days)} "
                         "plenary days in the calendar file; read as a list cut short, nothing removed")
            result["errors"] += 1
            return
        keep = sorted(e["external_id"] for e in events_data if e["event_type"] == "plenary_session")
        params = {"y0": date(year, 1, 1), "until": until, "keep": keep}
        stale = (
            "FROM eu_calendar_events e WHERE e.source = 'ep_calendar_json' AND e.institution = 'EP' "
            "AND e.event_type = 'plenary_session' AND e.start_date >= :y0 AND e.start_date <= :until "
            "AND NOT (e.external_id = ANY(:keep))"
        )
        referenced = (
            "(EXISTS (SELECT 1 FROM user_calendar_subscriptions s WHERE s.event_id = e.id) "
            "OR EXISTS (SELECT 1 FROM user_calendar_event_archives a WHERE a.event_id = e.id))"
        )
        kept = db.execute(text(f"SELECT count(*) {stale} AND {referenced}"), params).scalar() or 0
        if kept:
            logger.warning(f"[WARN] EP {year}: {kept} unconfirmed plenary rows kept: a user subscribed to or archived them")
        removed = db.execute(text(f"DELETE {stale} AND NOT {referenced} RETURNING e.external_id"), params).fetchall()
        result["removed"] = len(removed)
        if removed:
            logger.info(f"[OK] EP {year}: {len(removed)} plenary rows on days the Parliament did not sit removed")

    def sync_ec_college(self, months_ahead: int = 6) -> Dict[str, Any]:
        """Sync Commission college meeting events."""
        start_time = time.time()
        result = {"source": "ec_college", "added": 0, "updated": 0, "skipped": 0, "errors": 0}

        try:
            db = self._get_db()
            try:
                # Strasbourg sitting days move that week's College to Tuesday. A Brussels sitting
                # does not (the Parliament's sittings carry their place since 16 Dec 2026; a Tuesday
                # Brussels sitting, 27 Jan and 24 Feb 2026, counted as Strasbourg until then).
                plenary_dates = [
                    r[0] for r in db.execute(text(
                        "SELECT DISTINCT start_date FROM eu_calendar_events "
                        "WHERE institution = 'EP' AND event_type = 'plenary_session' "
                        "AND start_date >= CURRENT_DATE - 90 AND coalesce(venue, '') <> 'Brussels'"
                    )).fetchall()
                ]
                events_data = generate_college_meetings(months_ahead, plenary_dates)
                generated_ids = {e["external_id"] for e in events_data}
                today = date.today()
                for event_data in events_data:
                    # Held meetings: the College OJ sync owns the description.
                    if event_data["start_date"] < today:
                        event_data = {**event_data, "keep_existing_description": True}
                    try:
                        self._upsert_event(db, event_data, result)
                    except Exception as e:
                        logger.warning(f"[WARN] Failed to upsert EC college event: {e}")
                        result["errors"] += 1

                # A generated Wednesday that has moved to Tuesday leaves its old row
                # behind; mark it cancelled (never delete: audit trail).
                stale = db.execute(text(
                    "UPDATE eu_calendar_events SET status = 'cancelled', last_updated = now() "
                    "WHERE source = 'ec_college' AND start_date >= CURRENT_DATE "
                    "AND start_date <= :horizon "
                    "AND status <> 'cancelled' AND NOT (external_id = ANY(:ids))"
                ), {"ids": list(generated_ids),
                    "horizon": max((e["start_date"] for e in events_data), default=date.today())})
                result["cancelled"] = stale.rowcount or 0
                db.commit()
            finally:
                if self._should_close_db():
                    db.close()

        except Exception as e:
            logger.error(f"[ERROR] EC college sync failed: {e}")
            result["errors"] += 1

        result["duration_seconds"] = round(time.time() - start_time, 2)
        logger.info(
            f"[OK] EC College: {result['added']} added, "
            f"{result['updated']} updated, {result['skipped']} skipped"
        )
        return result

    def sync_council_json(self, year: int) -> Dict[str, Any]:
        """Sync Council/European Council meetings from static JSON."""
        start_time = time.time()
        result = {"source": f"council_json_{year}", "added": 0, "updated": 0, "skipped": 0, "errors": 0}

        try:
            events_data = load_council_meetings(year)
            if not events_data:
                logger.warning(f"[WARN] No Council meeting data for {year}")
                return result

            db = self._get_db()
            try:
                events_data, held = self._without_meetings_already_held_live(db, year, events_data)
                result["skipped"] += len(held)
                result["removed"] = self._remove_file_rows_the_live_calendar_replaces(db, held)
                for event_data in events_data:
                    try:
                        self._upsert_event(db, event_data, result)
                    except Exception as e:
                        logger.warning(f"[WARN] Failed to upsert Council event: {e}")
                        result["errors"] += 1

                db.commit()
            finally:
                if self._should_close_db():
                    db.close()

        except Exception as e:
            logger.error(f"[ERROR] Council JSON sync failed for {year}: {e}")
            result["errors"] += 1

        result["duration_seconds"] = round(time.time() - start_time, 2)
        logger.info(
            f"[OK] Council {year}: {result['added']} added, "
            f"{result['updated']} updated, {result['skipped']} skipped"
        )
        return result

    def _without_meetings_already_held_live(
        self, db: Session, year: int, events_data: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """(the file's meetings the live Council calendar does not hold, those it does). B213: the
        live calendar (source council_calendar) already held most of the first half of 2027 under
        its own ids, so loading the file would have shown each of those meetings twice."""
        live = {
            _meeting_key(r.start_date, r.institution, r.council_configuration, r.event_type, r.title)
            for r in db.query(EUCalendarEvent.start_date, EUCalendarEvent.institution,
                              EUCalendarEvent.council_configuration, EUCalendarEvent.event_type,
                              EUCalendarEvent.title)
            .filter(EUCalendarEvent.source == "council_calendar",
                    EUCalendarEvent.status != EventStatusEnum.CANCELLED,
                    EUCalendarEvent.start_date >= date(year, 1, 1),
                    EUCalendarEvent.start_date <= date(year, 12, 31))
        }
        missing, held = [], []
        for e in events_data:
            key = _meeting_key(e["start_date"], e["institution"], e.get("council_configuration"),
                               e.get("event_type"), e.get("title"))
            (held if key in live else missing).append(e)
        return missing, held

    def _remove_file_rows_the_live_calendar_replaces(self, db: Session, held: List[Dict[str, Any]]) -> int:
        """Delete the file's own earlier rows for meetings the live calendar now holds, today's and
        later ones only. Each row is written out whole first; if that fails, nothing is deleted. A row
        a user subscribed to or archived stays."""
        ids = sorted(e["external_id"] for e in held if e["start_date"] >= date.today())
        if not ids:
            return 0
        # Both statements carry the user checks. Deleting an event removes its subscriptions and
        # archives with it (ON DELETE CASCADE), so the DELETE must not rely on what was read before.
        untouched = (
            "NOT EXISTS (SELECT 1 FROM user_calendar_subscriptions s WHERE s.event_id = e.id) "
            "AND NOT EXISTS (SELECT 1 FROM user_calendar_event_archives a WHERE a.event_id = e.id)"
        )
        # FOR UPDATE: nobody can subscribe to one of these rows between this read and the commit.
        rows = [dict(r._mapping) for r in db.execute(text(
            "SELECT e.* FROM eu_calendar_events e WHERE e.source = 'council_calendar_json' "
            f"AND e.external_id = ANY(:ids) AND {untouched} FOR UPDATE"), {"ids": ids}).fetchall()]
        if not rows:
            return 0
        try:
            _back_up_calendar_rows(rows)
        except Exception as e:  # noqa: BLE001
            logger.error(f"[ERROR] Council file rows not removed: their backup was not written ({e})")
            return 0
        return len(db.execute(text(
            f"DELETE FROM eu_calendar_events e WHERE e.id = ANY(CAST(:pks AS uuid[])) AND {untouched} "
            "RETURNING e.id"), {"pks": [str(r["id"]) for r in rows]}).fetchall())

    def sync_ecb_meetings(self, year: int) -> Dict[str, Any]:
        """Sync ECB Governing Council meetings from static JSON."""
        start_time = time.time()
        result = {"source": f"ecb_calendar_{year}", "added": 0, "updated": 0, "skipped": 0, "errors": 0}

        try:
            events_data = load_ecb_meetings(year)
            if not events_data:
                logger.warning(f"[WARN] No ECB meeting data for {year}")
                return result

            db = self._get_db()
            try:
                for event_data in events_data:
                    try:
                        self._upsert_event(db, event_data, result)
                    except Exception as e:
                        logger.warning(f"[WARN] Failed to upsert ECB event: {e}")
                        result["errors"] += 1

                db.commit()
            finally:
                if self._should_close_db():
                    db.close()

        except Exception as e:
            logger.error(f"[ERROR] ECB calendar sync failed for {year}: {e}")
            result["errors"] += 1

        result["duration_seconds"] = round(time.time() - start_time, 2)
        logger.info(
            f"[OK] ECB {year}: {result['added']} added, "
            f"{result['updated']} updated, {result['skipped']} skipped"
        )
        return result

    async def sync_committee_agendas(
        self,
        committee_codes: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Sync EP committee draft agendas into calendar events."""
        from services.scrapers.committee_agenda_sync_service import (
            CommitteeAgendaSyncService,
        )
        service = CommitteeAgendaSyncService(db=self._db)
        return await service.sync_committee_agendas(committee_codes)

    async def sync_college_agendas(
        self,
        days_back: int = 90,
        year: int = 2026,
    ) -> Dict[str, Any]:
        """Sync published Commission College agendas (OJ documents)."""
        from services.scrapers.college_oj_sync_service import (
            CollegeOJSyncService,
        )
        service = CollegeOJSyncService(db=self._db)
        return await service.sync_college_agendas(days_back=days_back, year=year)

    async def sync_euagenda(
        self,
        max_events: int = 200,
        include_details: bool = True,
    ) -> Dict[str, Any]:
        """Sync third-party events from euagenda.eu (think tanks, conferences,
        webinars, training). Institution=THIRD_PARTY, source='euagenda'.
        """
        start_time = time.time()
        result = {"source": "euagenda", "added": 0, "updated": 0, "skipped": 0, "errors": 0,
                  "fetched": 0, "listing_cards": 0, "listing_via": None, "fetch_error": None}
        try:
            from services.scrapers.euagenda_scraper import EuAgendaScraper

            scraper = EuAgendaScraper()
            events = await scraper.scrape_upcoming(
                max_events=max_events, include_details=include_details
            )
            # What was actually FETCHED, so a blocked source cannot report as a
            # quiet one (0 added / 0 updated / 0 errors was a 403 on 15 Sep 2026).
            result["fetched"] = len(events)
            result["listing_cards"] = scraper.listing_cards
            result["listing_via"] = scraper.listing_via
            result["fetch_error"] = scraper.listing_error

            db = self._get_db()
            try:
                for ev in events:
                    # Filter out events without a parseable start_date (we only
                    # want actionable calendar entries)
                    if not ev.start_date:
                        result["skipped"] += 1
                        continue
                    event_data = {
                        "institution": "THIRD_PARTY",
                        "event_type": ev.event_type,
                        "title": ev.title,
                        "description": ev.description or ev.subtitle,
                        "start_date": ev.start_date,
                        "end_date": ev.end_date,
                        "start_time": ev.start_time,
                        "end_time": ev.end_time,
                        "all_day": ev.all_day,
                        "status": "scheduled",
                        "source_url": ev.source_url,
                        "source": "euagenda",
                        "external_id": ev.external_id,
                        "organiser": ev.organiser,
                        "venue": ev.venue,
                        "policy_areas": ev.policy_areas or [],
                    }
                    try:
                        self._upsert_event(db, event_data, result)
                    except Exception as e:
                        logger.warning(f"[WARN] Failed to upsert euagenda event: {e}")
                        result["errors"] += 1
                db.commit()
            finally:
                if self._should_close_db():
                    db.close()
        except Exception as e:
            logger.exception("[euagenda] sync failed: %s", e)
            result["errors"] += 1

        elapsed = time.time() - start_time
        result["elapsed_seconds"] = round(elapsed, 1)
        return result

    def sync_dg_events(self) -> Dict[str, Any]:
        """Sync European Commission DG + executive-agency events into the calendar.

        Iterates the DG_EVENT_SOURCES registry (the ~50 DG/agency event-page URLs),
        scrapes each (ECL 'What's on' markup; SPA fallback), and upserts events
        tagged institution=COMMISSION + commission_dg=<code> so they are filterable
        by department and by the user's Policy Interests. source='dg_events:<DG>'.
        """
        start_time = time.time()
        from services.scrapers.dg_events_sources import DG_EVENT_SOURCES
        from services.scrapers.dg_events_scraper import scrape_source

        result = {"source": "dg_events", "added": 0, "updated": 0, "skipped": 0,
                  "errors": 0, "sources": 0, "sources_empty": 0, "merged_renamed": 0}
        db = self._get_db()
        listed: Dict[str, List[Dict[str, Any]]] = {}
        try:
            for src in DG_EVENT_SOURCES:
                try:
                    events = scrape_source(src)
                except Exception as e:
                    logger.warning(f"[dg_events] source failed {src['url']}: {e}")
                    result["errors"] += 1
                    continue
                result["sources"] += 1
                if not events:
                    result["sources_empty"] += 1
                for ev in events:
                    listed.setdefault(ev.get("source") or "", []).append(ev)
                    try:
                        self._upsert_event(db, ev, result)
                    except Exception as e:
                        logger.warning(f"[dg_events] upsert failed: {e}")
                        result["errors"] += 1
                db.commit()
            for source_key, evs in listed.items():
                if source_key:
                    try:
                        self._merge_renamed_dg_events(db, source_key, evs, result)
                        db.commit()
                    except Exception as e:
                        db.rollback()
                        logger.warning(f"[dg_events] merge of renamed events failed for {source_key}: {e}")
                        result["errors"] += 1
        finally:
            if self._should_close_db():
                db.close()

        result["elapsed_seconds"] = round(time.time() - start_time, 1)
        return result

    def _merge_renamed_dg_events(
        self, db: Session, source_key: str, listed: List[Dict[str, Any]], result: Dict[str, int]
    ) -> None:
        """Merge a future event row whose page was RENAMED into the row for its new URL.

        DG event pages are keyed on their URL slug. When a DG renames the page, the
        next run inserts a second row and the old one lingers: on 29 Sep 2026 one
        GROW webinar sat in the calendar three times. A row is merged only on proof:
        it is missing from this run's listing, falls on the date of a listed event,
        and its OWN URL now redirects to that listed event's URL. Users'
        subscriptions and archives are moved to the surviving row first, because
        both reference the event with ON DELETE CASCADE.
        """
        import requests
        from sqlalchemy import text as sql_text

        by_url = {(ev.get("source_url") or "").rstrip("/"): ev for ev in listed if ev.get("source_url")}
        listed_ids = {ev.get("external_id") for ev in listed}
        dates = {ev.get("start_date") for ev in listed if ev.get("start_date")}
        if not by_url or not dates:
            return
        stale = (
            db.query(EUCalendarEvent)
            .filter(
                EUCalendarEvent.source == source_key,
                EUCalendarEvent.start_date >= date.today(),
                EUCalendarEvent.start_date.in_(dates),
                ~EUCalendarEvent.external_id.in_(listed_ids),
            )
            .all()
        )
        for row in stale:
            if not row.source_url:
                continue
            try:
                r = requests.get(row.source_url, allow_redirects=True, timeout=20,
                                 headers={"User-Agent": "Mozilla/5.0 (compatible; BrubruBot/1.0)"})
            except requests.RequestException:
                continue
            final = (r.url or "").rstrip("/")
            if r.status_code != 200 or final == row.source_url.rstrip("/") or final not in by_url:
                continue
            target = by_url[final]
            survivor = (
                db.query(EUCalendarEvent)
                .filter(EUCalendarEvent.source == source_key,
                        EUCalendarEvent.external_id == target.get("external_id"))
                .first()
            )
            if survivor is None or survivor.id == row.id or survivor.start_date != row.start_date:
                continue
            params = {"old": row.id, "new": survivor.id}
            db.execute(sql_text(
                "UPDATE user_calendar_subscriptions s SET event_id = :new WHERE s.event_id = :old "
                "AND NOT EXISTS (SELECT 1 FROM user_calendar_subscriptions t "
                "WHERE t.event_id = :new AND t.user_id = s.user_id)"), params)
            db.execute(sql_text(
                "UPDATE user_calendar_event_archives a SET event_id = :new WHERE a.event_id = :old "
                "AND NOT EXISTS (SELECT 1 FROM user_calendar_event_archives b "
                "WHERE b.event_id = :new AND b.user_id = a.user_id)"), params)
            logger.info(f"[dg_events] merged renamed event {row.external_id} -> {survivor.external_id}")
            db.delete(row)
            result["merged_renamed"] += 1

    # Commissioner slug -> their Commission DG, von der Leyen College 2024-2029: one map, kept in
    # knowledge_base.eu_calendar_institutions since 16 Dec 2026 (the Commission meetings job reads it too).
    COMMISSIONER_DG = COMMISSIONER_DG_2024

    def sync_commissioner_agendas(self, days_ahead: int = 45, days_back: int = 14) -> Dict[str, Any]:
        """Sync individual Commissioners' published agenda items into the calendar
        (institution=COMMISSION, event_type=commissioner_meeting, commission_dg from
        COMMISSIONER_DG). Forward + recent window. Source='commissioner_agenda'."""
        import asyncio
        result = {"source": "commissioner_agenda", "added": 0, "updated": 0,
                  "skipped": 0, "errors": 0, "commissioners": 0}
        db = self._get_db()
        df, dt = date.today() - timedelta(days=days_back), date.today() + timedelta(days=days_ahead)

        import hashlib

        async def _run():
            from services.api_clients.commissioner_agenda_client import (
                get_commissioner_agenda_client, load_commissioner_profiles,
            )
            cli = get_commissioner_agenda_client()
            for p in load_commissioner_profiles():
                try:
                    _prof, items = await cli.fetch_agenda(p.slug, date_from=df, date_to=dt, db=db)
                except Exception as e:
                    logger.warning(f"[commissioner-agenda] {p.slug} failed: {e}")
                    result["errors"] += 1
                    continue
                result["commissioners"] += 1
                dg = self.COMMISSIONER_DG.get(p.slug)
                seen = set()  # dedupe within this commissioner (HTML + RSS overlap)
                others = [q.slug for q in load_commissioner_profiles() if q.slug != p.slug]
                for it in items:
                    if not it.date:
                        continue
                    if names_another_commissioner(it.title, p.slug, others):
                        # On 5-6 Jun 2026 every Commissioner's page served the whole
                        # College's agenda: 504 events were stored once per Commissioner,
                        # each with that Commissioner's page and DG ("Commissioner
                        # Dombrovskis ..." filed under Tzitzikostas, DG MOVE).
                        result["skipped"] += 1
                        continue
                    # STABLE id (hashlib, not Python hash()) so re-syncs update, not duplicate.
                    tkey = hashlib.md5((it.title or "").encode("utf-8")).hexdigest()[:10]
                    ext = f"commissioner:{p.slug}:{it.date.isoformat()}:{tkey}"
                    if ext in seen:
                        continue
                    seen.add(ext)
                    ev = {
                        "institution": "COMMISSION",
                        "event_type": "commissioner_meeting",
                        "title": it.title,
                        "start_date": it.date,
                        "all_day": True,
                        "commission_dg": dg,
                        "venue": it.location or None,
                        "organiser": p.name,
                        "source": "commissioner_agenda",
                        "external_id": ext,
                        "source_url": it.detail_url or p.bio_url,
                    }
                    try:
                        self._upsert_event(db, ev, result)
                    except Exception as e:
                        logger.warning(f"[commissioner-agenda] upsert failed: {e}")
                        result["errors"] += 1
                # commit per commissioner so one bad row never loses the whole run
                try:
                    db.commit()
                except Exception as e:
                    logger.warning(f"[commissioner-agenda] commit failed for %s: %s", p.slug, e)
                    db.rollback()

        try:
            asyncio.run(_run())
        finally:
            if self._should_close_db():
                db.close()
        return result

    def sync_bespoke_events(self) -> Dict[str, Any]:
        """Sync the all-EU bodies' event pages (non-ECL, non-RSS) into the calendar.

        Council comes from the future-meetings page (config+date parsed from URL) and
        is deduped cross-source against the existing council_calendar rows. The other
        bodies use a per-source link_re + nearest-date pairing. Upcoming only. NO LLM.
        source='bespoke_events:<BODY>' / 'council_future_meetings'.
        """
        start_time = time.time()
        from services.scrapers.bespoke_events_scraper import (
            BESPOKE_EVENT_SOURCES, scrape_event_source,
        )
        from services.scrapers.waf_browser_fetcher import WafBrowserFetcher

        result = {"source": "bespoke_events", "added": 0, "updated": 0, "skipped": 0,
                  "errors": 0, "sources": 0, "sources_empty": 0}
        db = self._get_db()
        try:
            with WafBrowserFetcher(settle_ms=8000, networkidle_ms=20000) as fetcher:
                for src in BESPOKE_EVENT_SOURCES:
                    try:
                        events = scrape_event_source(src, fetcher)
                    except Exception as e:
                        logger.warning(f"[bespoke_events] source failed {src['url']}: {e}")
                        result["errors"] += 1
                        continue
                    result["sources"] += 1
                    if not events:
                        result["sources_empty"] += 1
                    for ev in events:
                        try:
                            dedup = ev.pop("_dedup", None)
                            if dedup and self._event_exists(db, ev, dedup):
                                result["skipped"] += 1
                                continue
                            self._upsert_event(db, ev, result)
                        except Exception as e:
                            logger.warning(f"[bespoke_events] upsert failed: {e}")
                            result["errors"] += 1
                    try:
                        db.commit()
                    except Exception as e:
                        db.rollback()
                        logger.warning(f"[bespoke_events] commit failed {src['institution']}: {e}")
                        result["errors"] += 1
        finally:
            if self._should_close_db():
                db.close()

        result["elapsed_seconds"] = round(time.time() - start_time, 1)
        return result

    def _event_exists(self, db: Session, ev: Dict[str, Any], fields) -> bool:
        """Cross-source existence check (any source) on the given fields + institution.

        Used so the bespoke Council source does not duplicate meetings the existing
        council_calendar source already has.
        """
        filters = [EUCalendarEvent.institution == InstitutionEnum(ev["institution"])]
        for f in fields:
            val = ev.get(f)
            if f == "event_type":
                val = EventTypeEnum(val)
            filters.append(getattr(EUCalendarEvent, f) == val)
        return db.query(EUCalendarEvent.id).filter(*filters).first() is not None

    def sync_tris_standstills(self, days_back: int = 30, days_ahead: int = 365) -> Dict[str, Any]:
        """TRIS standstill deadlines as calendar events (24 Sep 2026, Victor).

        A Member State that notifies a draft technical rule under Directive (EU)
        2015/1535 may not adopt it before the standstill period ends; a detailed
        opinion by the Commission or another Member State extends it. One event
        per notification, keyed on its number, so an extended standstill MOVES
        the event instead of adding a second one. Reads tris_notifications,
        which the daily TRIS sync keeps current.
        """
        from datetime import date as _date, datetime as _dt, timedelta as _td, timezone as _tz

        from sqlalchemy import text as _text

        start_time = time.time()
        result = {"source": "tris", "added": 0, "updated": 0, "skipped": 0, "errors": 0}
        today = _date.today()
        db = self._get_db()
        try:
            rows = db.execute(_text("""
                SELECT notification_number, notifying_country, title, products_or_services,
                       standstill_until, source_url, policy_areas,
                       COALESCE(jsonb_array_length(detailed_opinions), 0) AS opinions,
                       COALESCE(jsonb_array_length(member_state_observations), 0) AS comments
                  FROM tris_notifications
                 WHERE standstill_until BETWEEN :lo AND :hi
            """), {"lo": today - _td(days=days_back), "hi": today + _td(days=days_ahead)}).mappings().all()
            result["scraped"] = len(rows)
            for r in rows:
                try:
                    self._upsert_event(db, tris_event(r, today), result)
                except Exception as e:  # noqa: BLE001 -- one row must not stop the rest
                    logger.warning(f"[WARN] TRIS event {r['notification_number']} failed: {e}")
                    result["errors"] += 1
            db.commit()
        except Exception as e:
            logger.error(f"[ERROR] TRIS calendar sync failed: {e}")
            result["errors"] += 1
        finally:
            if self._should_close_db():
                db.close()

        result["duration_seconds"] = round(time.time() - start_time, 2)
        try:
            from services.sync.freshness import record_run
            if result.get("scraped", 0) == 0:
                # TRIS always has open standstills; none means the source is empty.
                status, err = "failed", "no TRIS standstills in the window (tris_notifications empty or stale)"
            elif result["errors"]:
                status, err = "degraded", f"{result['errors']} event(s) failed to write"
            else:
                status, err = "success", None
            _db = self._get_db()
            try:
                record_run(_db, source_key="tris_calendar", tier="calendar", status=status,
                           items_added=result["added"], error=err,
                           started_at=_dt.now(_tz.utc) - _td(seconds=result["duration_seconds"]))
            finally:
                if self._should_close_db():
                    _db.close()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WARN] could not record tris_calendar run: {e}")
        logger.info(f"[OK] TRIS standstills: {result['added']} added, {result['updated']} updated")
        return result

    def sync_jrc_product_bureau_workshops(self) -> Dict[str, Any]:
        """JRC Product Bureau ESPR consultation workshops as calendar events (28 Sep 2026).

        The DPP ingest stores the Product Bureau's project plan in economy_items
        (body_code 'dpp', guid 'jrc-pb-*', item_type 'event'), and the DPP watch
        flags a workshop 30 days out as urgent, but no calendar sync read those
        rows: the 23 and 26 October 2026 workshops were missing from My EU
        Calendar. Only workshops with a FIXED day are mirrored; a row saying
        "day not yet fixed" carries an indicative month, and a first-of-month
        date on a calendar would read as a real one.
        """
        from datetime import date as _date, datetime as _dt, timedelta as _td, timezone as _tz

        from sqlalchemy import text as _text

        start_time = time.time()
        result = {"source": "jrc_product_bureau", "added": 0, "updated": 0, "skipped": 0, "errors": 0}
        today = _date.today()
        db = self._get_db()
        try:
            from core.live_rows import live_sql
            rows = db.execute(_text(f"""
                SELECT title, document_date::date AS d, public_url, summary
                  FROM economy_items
                 WHERE body_code = 'dpp' AND guid LIKE 'jrc-pb-%' AND item_type = 'event'
                   AND document_date IS NOT NULL
                   AND title !~* 'day not yet fixed'
                   AND document_date::date >= :lo{live_sql(db)}
            """), {"lo": today - _td(days=30)}).mappings().all()
            result["scraped"] = len(rows)
            for r in rows:
                try:
                    self._upsert_event(db, jrc_workshop_event(r, today), result)
                except Exception as e:  # noqa: BLE001 -- one row must not stop the rest
                    logger.warning(f"[WARN] JRC workshop event {r['public_url']} failed: {e}")
                    result["errors"] += 1
            db.commit()
        except Exception as e:
            logger.error(f"[ERROR] JRC Product Bureau calendar sync failed: {e}")
            result["errors"] += 1
        finally:
            if self._should_close_db():
                db.close()

        result["duration_seconds"] = round(time.time() - start_time, 2)
        try:
            from services.sync.freshness import record_run
            # Zero dated workshops is a normal state between consultation rounds,
            # so an empty read is success, not failure; a write error is not.
            status = "degraded" if result["errors"] else "success"
            err = f"{result['errors']} event(s) failed to write" if result["errors"] else None
            _db = self._get_db()
            try:
                record_run(_db, source_key="jrc_product_bureau_calendar", tier="calendar", status=status,
                           items_added=result["added"], error=err,
                           started_at=_dt.now(_tz.utc) - _td(seconds=result["duration_seconds"]))
            finally:
                if self._should_close_db():
                    _db.close()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WARN] could not record jrc_product_bureau_calendar run: {e}")
        logger.info(f"[OK] JRC Product Bureau workshops: {result['added']} added, {result['updated']} updated")
        return result

    def sync_council_meetings(self, months_ahead: int = 6) -> Dict[str, Any]:
        """Sync Council + European Council meetings from the live consilium
        calendar. SYNCHRONOUS: the scraper renders the WAF-protected page with
        sync Playwright, which must not run inside an asyncio loop."""
        start_time = time.time()
        result = {"source": "council_calendar", "added": 0, "updated": 0, "skipped": 0, "errors": 0}

        try:
            from services.scrapers.council_calendar_scraper import CouncilCalendarScraper

            scraper = CouncilCalendarScraper()
            events_data = scraper.scrape_meetings(months_ahead)
            result["scraped"] = len(events_data)
            result["fetch_tier"] = getattr(scraper, "last_fetch_tier", None)

            db = self._get_db()
            try:
                for event_data in events_data:
                    try:
                        self._upsert_event(db, event_data, result)
                    except Exception as e:
                        logger.warning(f"[WARN] Failed to upsert Council event: {e}")
                        result["errors"] += 1

                db.commit()
            finally:
                if self._should_close_db():
                    db.close()

        except Exception as e:
            logger.error(f"[ERROR] Council calendar sync failed: {e}")
            result["errors"] += 1

        result["duration_seconds"] = round(time.time() - start_time, 2)
        # One sync_runs row per run (23 Sep 2026). This job failed silently in
        # production for two months: a blocked fetch returned an empty list and
        # an empty list read as "no new meetings". consilium always lists
        # upcoming meetings, so zero scraped is a failure.
        try:
            from datetime import datetime as _dt, timezone as _tz, timedelta as _td
            from services.sync.freshness import record_run
            scraped = result.get("scraped", 0)
            if scraped == 0:
                status, err = "failed", "no Council meetings scraped (fetch blocked or page changed)"
            elif result["errors"]:
                status, err = "degraded", f"{result['errors']} meeting(s) failed to write"
            else:
                status, err = "success", None
            _db = self._get_db()
            try:
                record_run(_db, source_key="council_calendar", tier="calendar", status=status,
                           items_added=result["added"], error=err,
                           started_at=_dt.now(_tz.utc) - _td(seconds=result["duration_seconds"]))
            finally:
                if self._should_close_db():
                    _db.close()
        except Exception as e:  # noqa: BLE001 -- bookkeeping never breaks the sync
            logger.warning(f"[WARN] could not record council_calendar run: {e}")
        logger.info(
            f"[OK] Council: {result['added']} added, "
            f"{result['updated']} updated, {result['skipped']} skipped"
        )
        return result

    def _upsert_event(
        self, db: Session, event_data: Dict[str, Any], result: Dict[str, int]
    ) -> None:
        """Insert or update a single event. Deduplicates by (source, external_id)."""
        source = event_data.get("source")
        external_id = event_data.get("external_id")

        if not source or not external_id:
            result["skipped"] += 1
            return

        # Compute policy areas
        policy_areas = get_policy_areas_for_event(
            ep_committee_code=event_data.get("ep_committee_code"),
            council_configuration=event_data.get("council_configuration"),
            explicit_areas=event_data.get("policy_areas"),
        )

        # Check for existing
        existing = (
            db.query(EUCalendarEvent)
            .filter(
                EUCalendarEvent.source == source,
                EUCalendarEvent.external_id == external_id,
            )
            .first()
        )

        if existing:
            # Update if title or date changed
            changed = False
            if existing.title != event_data.get("title"):
                existing.title = event_data.get("title")
                changed = True
            if existing.start_date != event_data.get("start_date"):
                existing.start_date = event_data.get("start_date")
                changed = True
            if event_data.get("end_date") and existing.end_date != event_data.get("end_date"):
                existing.end_date = event_data.get("end_date")
                changed = True
            # A generator can mark its description as a placeholder for rows another
            # sync owns (College meetings already held carry the description built
            # from the published order of the day). Without this the two syncs
            # overwrote each other on every run (found 16 September 2026).
            if (
                event_data.get("description")
                and not event_data.get("keep_existing_description")
                and existing.description != event_data.get("description")
            ):
                existing.description = event_data.get("description")
                changed = True
            if event_data.get("source_url") and existing.source_url != event_data.get("source_url"):
                existing.source_url = event_data.get("source_url")
                changed = True
            if event_data.get("agenda_url") and existing.agenda_url != event_data.get("agenda_url"):
                existing.agenda_url = event_data.get("agenda_url")
                changed = True
            if policy_areas and existing.policy_areas != policy_areas:
                existing.policy_areas = policy_areas
                changed = True
            # Third-party event fields
            if event_data.get("organiser") and existing.organiser != event_data.get("organiser"):
                existing.organiser = event_data.get("organiser")
                changed = True
            if event_data.get("venue") and existing.venue != event_data.get("venue"):
                existing.venue = event_data.get("venue")
                changed = True
            # A source that produces a row again has un-cancelled it (25 Sep 2026).
            # Cancellation used to be one-way: when stray plenary rows briefly moved
            # the weeks of 2 Nov and 7 Dec 2026 to a Strasbourg Tuesday, the College
            # Wednesdays were cancelled, and once the plenary rows were corrected the
            # generator produced those Wednesdays again but they stayed cancelled, so
            # the calendar showed NO College meeting in either week. Future rows only:
            # a held meeting's status belongs to the sync that reads its minutes.
            existing_status = getattr(existing.status, "value", existing.status)
            if (
                existing_status == "cancelled"
                and event_data.get("status", "scheduled") != "cancelled"
                and existing.start_date is not None
                and existing.start_date >= date.today()
            ):
                existing.status = EventStatusEnum(event_data.get("status", "scheduled"))
                changed = True

            # A date the source marked as possible and now states without the mark is confirmed,
            # and the note saying it was only possible goes with it (B213).
            if existing_status == "tentative" and event_data.get("status") == "confirmed":
                existing.status = EventStatusEnum.CONFIRMED
                existing.description = event_data.get("description")
                changed = True

            if changed:
                existing.last_updated = datetime.now()
                result["updated"] += 1
            else:
                result["skipped"] += 1
            return

        # Create new event
        event = EUCalendarEvent(
            institution=InstitutionEnum(event_data["institution"]),
            event_type=EventTypeEnum(event_data["event_type"]),
            title=event_data["title"],
            description=event_data.get("description"),
            start_date=event_data["start_date"],
            end_date=event_data.get("end_date"),
            start_time=event_data.get("start_time"),
            end_time=event_data.get("end_time"),
            all_day=event_data.get("all_day", True),
            council_configuration=event_data.get("council_configuration"),
            ep_activity_type=event_data.get("ep_activity_type"),
            ep_committee_code=event_data.get("ep_committee_code"),
            commission_dg=event_data.get("commission_dg"),
            policy_areas=policy_areas,
            status=EventStatusEnum(event_data.get("status", "scheduled")),
            source_url=event_data.get("source_url"),
            agenda_url=event_data.get("agenda_url"),
            procedure_refs=event_data.get("procedure_refs", []),
            related_documents=event_data.get("related_documents", {}),
            source=source,
            external_id=external_id,
            organiser=event_data.get("organiser"),
            venue=event_data.get("venue"),
        )
        db.add(event)
        result["added"] += 1


# ----------------------------------------------------------------------------
# TRIS standstill events (24 Sep 2026)
# ----------------------------------------------------------------------------

TRIS_COUNTRY_NAMES = {
    "AT": "Austria", "BE": "Belgium", "BG": "Bulgaria", "HR": "Croatia", "CY": "Cyprus",
    "CZ": "Czechia", "DK": "Denmark", "EE": "Estonia", "FI": "Finland", "FR": "France",
    "DE": "Germany", "EL": "Greece", "GR": "Greece", "HU": "Hungary", "IE": "Ireland",
    "IT": "Italy", "LV": "Latvia", "LT": "Lithuania", "LU": "Luxembourg", "MT": "Malta",
    "NL": "Netherlands", "PL": "Poland", "PT": "Portugal", "RO": "Romania", "SK": "Slovakia",
    "SI": "Slovenia", "ES": "Spain", "SE": "Sweden", "NO": "Norway", "IS": "Iceland",
    "LI": "Liechtenstein", "CH": "Switzerland", "TR": "Türkiye", "UK": "United Kingdom",
    "GB": "United Kingdom", "XI": "United Kingdom (Northern Ireland)",
}


_ROLE_NAME = re.compile(
    r"^\s*(?:commissioner|executive vice-president|high representative(?:/vice-president)?"
    r"|hr/vp|president)\s+([a-z][a-z'-]+)")


def _fold(s: str) -> str:
    import unicodedata
    s = (s or "").replace("ø", "o").replace("Ø", "O")
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()


def names_another_commissioner(title: str, own_slug: str, other_slugs: List[str]) -> bool:
    """True when the agenda item opens with ANOTHER College member's role and name.

    "Commissioner Dombrovskis meets ..." on Tzitzikostas's agenda is not his event. Only
    the opening "<role> <name>" is read: an event naming a second member later ("together
    with President von der Leyen") stays with its host."""
    m = _ROLE_NAME.match(_fold(title))
    if not m:
        return False
    name = m.group(1)
    if name == "von":  # "President von der Leyen": her profile slug is 'president'
        return own_slug != "president" and "leyen" not in own_slug
    if name in own_slug.split("-"):
        return False
    return any(name in o.split("-")[1:] for o in other_slugs)


def jrc_workshop_event(row, today) -> Dict[str, Any]:
    """One JRC Product Bureau workshop as a calendar event dict for _upsert_event."""
    import hashlib

    title = " ".join((row["title"] or "").split())
    # "JRC ESPR methodology consultation workshop, 23 October 2026, 9:00-13:00 CET: <topic>"
    topic = title.split(": ", 1)[1] if ": " in title else title
    short = topic if len(topic) <= 140 else topic[:137].rsplit(" ", 1)[0] + "..."
    time_m = re.search(r"(\d{1,2}:\d{2})-(\d{1,2}:\d{2})", title)
    day = row["d"]
    return {
        "institution": "COMMISSION",
        "event_type": "workshop",
        "title": f"JRC ESPR methodology workshop: {short}",
        "description": f"{title}. {' '.join((row['summary'] or '').split())}".strip(),
        "start_date": day,
        "end_date": None,
        "start_time": datetime.strptime(time_m.group(1), "%H:%M").time() if time_m else None,
        "end_time": datetime.strptime(time_m.group(2), "%H:%M").time() if time_m else None,
        "all_day": not time_m,
        "status": "completed" if day < today else "scheduled",
        "commission_dg": "JRC",
        "policy_areas": ["Environment", "Single Market"],
        "source": "jrc_product_bureau",
        "external_id": "jrc_pb_" + hashlib.sha1((row["public_url"] or title).encode()).hexdigest()[:16],
        "source_url": row["public_url"],
        "venue": "Online",
    }


def tris_event(row, today) -> Dict[str, Any]:
    """One TRIS notification as a calendar event dict for _upsert_event."""
    number = row["notification_number"]
    code = (row["notifying_country"] or "").upper()
    country = TRIS_COUNTRY_NAMES.get(code, code or "a Member State")
    draft = " ".join((row["title"] or "").split()).rstrip(".")
    short = draft if len(draft) <= 140 else draft[:137].rsplit(" ", 1)[0] + "..."
    ends = row["standstill_until"]
    opinions, comments = int(row["opinions"] or 0), int(row["comments"] or 0)
    parts = [
        f"TRIS notification {number} ({country}). Standstill period ends on {ends:%d %B %Y}: "
        f"under Directive (EU) 2015/1535 {country} may not adopt this draft technical rule "
        "before that date.",
        f"Draft: {draft}.",
    ]
    products = " ".join((row["products_or_services"] or "").split())[:400].rstrip(".")
    if products:
        parts.append(f"Products or services: {products}.")
    if opinions:
        parts.append(f"Detailed opinion(s) received: {opinions} (a detailed opinion extends the standstill).")
    if comments:
        parts.append(f"Comments received: {comments}.")
    areas = [a for a in (row["policy_areas"] or []) if a] or ["Single Market"]
    return {
        "institution": "COMMISSION",
        "event_type": "tris_standstill",
        "title": f"TRIS standstill ends: {country}, {short}",
        "description": " ".join(parts),
        "start_date": ends,
        "end_date": None,
        "all_day": True,
        "status": "completed" if ends < today else "scheduled",
        "commission_dg": "GROW",
        "policy_areas": areas,
        "source": "tris",
        "external_id": f"tris_{number}",
        "source_url": row["source_url"],
    }

