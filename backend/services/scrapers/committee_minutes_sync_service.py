"""
Committee Minutes Sync Service

Syncs EP Committee meeting minutes to the Brubru database.

Usage:
    from services.scrapers.committee_minutes_sync_service import CommitteeMinutesSyncService

    sync = CommitteeMinutesSyncService()
    result = await sync.sync_all()
    print(f"Added: {result['added']}, Updated: {result['updated']}")

Created: April 2026
"""

import logging
import re
from datetime import datetime
from typing import Dict, Any, Optional

from sqlalchemy.orm import Session

from core.database import SessionLocal
from models.committee_minutes import CommitteeMinutes
from services.scrapers.committee_minutes_scraper import (
    CommitteeMinutesScraper,
    ScrapedMinutesItem,
)

logger = logging.getLogger(__name__)

PROCEDURE_REF_PATTERN = re.compile(r'\b(\d{4}/\d{3,4}\([A-Z]{3,4}\))\b')


class CommitteeMinutesSyncService:
    """Syncs EP Committee minutes to PostgreSQL."""

    def __init__(self, db: Optional[Session] = None, enable_pdf_extraction: bool = False):
        self.scraper = CommitteeMinutesScraper()
        self._db = db
        self._owns_db = db is None
        self.enable_pdf_extraction = enable_pdf_extraction
        self.pdfs_tried = 0
        self.extractor_error = None
        self.walled = None

    @property
    def db(self) -> Session:
        if self._db is None:
            self._db = SessionLocal()
            self._owns_db = True
        return self._db

    def close(self):
        if self._owns_db and self._db is not None:
            self._db.close()
            self._db = None

    async def sync_all(self, max_pages: int = 5, skip_existing: bool = True) -> Dict[str, Any]:
        """Sync minutes from the general listing page (all committees)."""
        stats = {'added': 0, 'updated': 0, 'skipped': 0, 'errors': 0, 'pdf_extracted': 0}

        try:
            items = await self.scraper.scrape_all_minutes(max_pages=max_pages)
            logger.info(f"[INFO] Scraped {len(items)} minutes entries")

            for item in items:
                try:
                    result = self._upsert_minutes(item, skip_existing)
                    stats[result] += 1
                    self.db.flush()
                except Exception as e:
                    logger.warning(f"[WARN] Skipping {item.committee_code} {item.meeting_date}: {e}")
                    stats['errors'] += 1
                    self.db.rollback()

            try:
                self.db.commit()
            except Exception as e:
                logger.error(f"[ERROR] Final commit failed: {e}")
                self.db.rollback()

            # PDF extraction backfill — runs after upsert so newly-added rows
            # always reach the API with agenda_items / attendees populated.
            if self.enable_pdf_extraction:
                stats['pdf_extracted'] = self._extract_pending_pdfs()

        except Exception as e:
            logger.error(f"[ERROR] Sync failed: {e}")
            stats['errors'] += 1
        finally:
            self.close()

        logger.info(
            f"[OK] Committee minutes sync: "
            f"{stats['added']} added, {stats['updated']} updated, "
            f"{stats['skipped']} skipped, {stats['errors']} errors"
        )
        return stats

    def _upsert_minutes(self, item: ScrapedMinutesItem, skip_existing: bool) -> str:
        """Update the held row for this listing. Returns 'updated' or 'skipped'.

        This page listing no longer creates rows (27 Dec 2026): it stopped in July and
        scripts/sync_committee_minutes_emeeting.py is the one writer of new minutes. A day
        can hold two sets (migration 340), so the row is the one with the same PE number.
        """
        def number(ref):
            return re.sub(r"V\d.*$", "", (ref or "").strip().upper())

        rows = (
            self.db.query(CommitteeMinutes)
            .filter(
                CommitteeMinutes.committee_code == item.committee_code,
                CommitteeMinutes.meeting_date == item.meeting_date,
            )
            .all()
        )
        same = [r for r in rows if number(r.pe_reference) == number(item.pe_reference)]
        if not same and len(rows) == 1 and not (rows[0].pe_reference and item.pe_reference):
            same = rows
        existing = same[0] if same else None

        if existing:
            if skip_existing and existing.pdf_url:
                return 'skipped'

            existing.title = item.title
            existing.pe_reference = item.pe_reference or existing.pe_reference
            existing.document_reference = item.document_reference or existing.document_reference
            existing.pdf_url = item.pdf_url or existing.pdf_url
            existing.doc_url = item.doc_url or existing.doc_url
            existing.publication_date = item.publication_date or existing.publication_date
            existing.meeting_date_end = item.meeting_date_end or existing.meeting_date_end
            existing.last_updated = datetime.utcnow()
            return 'updated'
        return 'skipped'

    def _extract_pending_pdfs(self, limit: int = 40) -> int:
        """Backfill agenda_items / attendees / decisions for any minutes rows
        that have a pdf_url but has_full_text is still false. Mirrors the
        standalone backfill script but runs inline at end of sync_all().
        """
        try:
            from services.scrapers.parliament_browser import Walled
            from scripts.extract_committee_minutes_pdfs import (
                fetch_pdf,
                parse_minutes_pdf,
            )
        except Exception as exc:
            logger.warning(f"[WARN] PDF extractor unavailable: {exc}")
            self.extractor_error = str(exc)
            return 0

        pending = (
            self.db.query(CommitteeMinutes)
            .filter(CommitteeMinutes.pdf_url.isnot(None))
            .filter((CommitteeMinutes.has_full_text.is_(False)) | (CommitteeMinutes.has_full_text.is_(None)))
            .order_by(CommitteeMinutes.meeting_date.desc())
            .limit(limit)
            .all()
        )
        if not pending:
            return 0

        self.pdfs_tried = len(pending)
        ok = 0
        # Plain addresses, and no transaction open while each PDF is fetched.
        jobs = [(row, row.pdf_url) for row in pending]
        self.db.rollback()
        for row, pdf_url in jobs:
            try:
                pdf_bytes = fetch_pdf(pdf_url)
                parsed = parse_minutes_pdf(pdf_bytes)
                row.full_text = parsed['full_text']
                row.word_count = parsed['word_count']
                row.page_count = parsed['page_count']
                row.has_full_text = True
                row.extraction_quality = parsed['extraction_quality']
                row.agenda_items = parsed['agenda_items']
                row.votes = parsed['votes']
                row.decisions = parsed['decisions']
                row.attendees_count = parsed['attendees_count']
                row.last_updated = datetime.utcnow()
                # One commit a file: a browser read takes seconds, and a run cut at its
                # time limit must keep what it read.
                self.db.commit()
                ok += 1
            except Walled as exc:
                # Parliament's check: stop reading the source for this run, never retry it.
                logger.warning(f"[WARN] minutes PDFs walled: {exc}")
                self.walled = str(exc)
                self.db.rollback()
                break
            except Exception as exc:
                logger.warning(f"[WARN] PDF extract failed {row.committee_code} {row.meeting_date}: {exc}")
                self.db.rollback()

        try:
            self.db.commit()
        except Exception as exc:
            logger.error(f"[ERROR] commit after PDF extract failed: {exc}")
            self.db.rollback()
            return 0

        logger.info(f"[OK] PDF-extracted {ok}/{len(pending)} minutes")
        return ok
