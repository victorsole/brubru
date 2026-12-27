"""
DG GROW Sync Service

Coordinates syncing data from all 4 DG GROW databases to PostgreSQL.
Orchestrates NANDO, TRIS, TBT, and EMI scrapers.

Usage:
    from services.scrapers.dg_grow.dg_grow_sync_service import DGGrowSyncService

    service = DGGrowSyncService(db)
    stats = await service.sync_all()
    stats = await service.sync_tris(days=7)
    stats = await service.sync_nando(country="BE")
"""

import logging
from typing import Dict, Any, Optional, List
from datetime import datetime

from sqlalchemy.orm import Session
from sqlalchemy import and_

from models.dg_grow import (
    NotifiedBody,
    TechnicalRegulation,
    TradeBarrierNotification,
    IndustrialEcosystemData,
)
# TRIS data is written into the canonical `tris_notifications` table that
# backs /api/v1/tris-notifications. The legacy `technical_regulations` table
# is retained only for `/api/dg_grow/*` reads + alert matching (cpv_mapping).
from models.w4_entities import TRISNotification
from services.scrapers.dg_grow.nando_scraper import NANDOScraper
from services.scrapers.dg_grow.tris_scraper import TRISScraper
from services.scrapers.dg_grow.tbt_scraper import TBTScraper
from services.scrapers.dg_grow.emi_scraper import EMIScraper, ECOSYSTEMS, INDICATORS

logger = logging.getLogger(__name__)


class DGGrowSyncService:
    """
    Sync coordinator for all DG GROW database scrapers.
    """

    def __init__(self, db: Session):
        self.db = db
        self.nando = NANDOScraper()
        self.tris = TRISScraper()
        self.tbt = TBTScraper()
        self.emi = EMIScraper()

    async def sync_all(self) -> Dict[str, Any]:
        """
        Sync all DG GROW databases.

        Returns:
            Stats dict with counts per source
        """
        stats = {
            "started_at": datetime.utcnow().isoformat(),
            "nando": {"synced": 0, "errors": 0},
            "tris": {"synced": 0, "errors": 0},
            "tbt": {"synced": 0, "errors": 0},
            "emi": {"synced": 0, "errors": 0},
        }

        # Sync each source, continue on errors
        try:
            nando_stats = await self.sync_nando()
            stats["nando"] = nando_stats
        except Exception as e:
            logger.error(f"NANDO sync failed: {e}")
            stats["nando"]["errors"] = 1

        try:
            tris_stats = await self.sync_tris()
            stats["tris"] = tris_stats
        except Exception as e:
            logger.error(f"TRIS sync failed: {e}")
            stats["tris"]["errors"] = 1

        try:
            tbt_stats = await self.sync_tbt()
            stats["tbt"] = tbt_stats
        except Exception as e:
            logger.error(f"TBT sync failed: {e}")
            stats["tbt"]["errors"] = 1

        try:
            emi_stats = await self.sync_emi()
            stats["emi"] = emi_stats
        except Exception as e:
            logger.error(f"EMI sync failed: {e}")
            stats["emi"]["errors"] = 1

        stats["completed_at"] = datetime.utcnow().isoformat()

        total = sum(s.get("synced", 0) for s in stats.values() if isinstance(s, dict))
        logger.info(f"[OK] DG GROW sync complete: {total} records synced")
        return stats

    async def sync_nando(self, country: Optional[str] = None) -> Dict[str, int]:
        """
        Sync notified bodies from NANDO/SMCS.

        Args:
            country: Optional country filter (ISO alpha-2)

        Returns:
            Stats dict
        """
        logger.info(f"[START] NANDO sync (country={country})")
        stats = {"synced": 0, "new": 0, "updated": 0, "errors": 0}

        bodies = await self.nando.search_notified_bodies(country=country, limit=200)

        for body_data in bodies:
            try:
                nando_id = body_data.get("nando_id")
                if not nando_id:
                    continue

                existing = self.db.query(NotifiedBody).filter(
                    NotifiedBody.nando_id == nando_id
                ).first()

                if existing:
                    # Update
                    for key, value in body_data.items():
                        if key != "raw_data" and hasattr(existing, key) and value:
                            setattr(existing, key, value)
                    existing.raw_data = body_data.get("raw_data")
                    stats["updated"] += 1
                else:
                    # Insert
                    new_body = NotifiedBody(
                        nando_id=nando_id,
                        body_name=body_data.get("body_name", ""),
                        body_number=body_data.get("body_number"),
                        country=body_data.get("country", ""),
                        address=body_data.get("address"),
                        city=body_data.get("city"),
                        postal_code=body_data.get("postal_code"),
                        phone=body_data.get("phone"),
                        email=body_data.get("email"),
                        website=body_data.get("website"),
                        directives=body_data.get("directives"),
                        directive_names=body_data.get("directive_names"),
                        product_areas=body_data.get("product_areas"),
                        cpv_mapping=body_data.get("cpv_mapping"),
                        status=body_data.get("status", "active"),
                        source_url=body_data.get("source_url"),
                        raw_data=body_data.get("raw_data"),
                    )
                    self.db.add(new_body)
                    stats["new"] += 1

                stats["synced"] += 1

            except Exception as e:
                logger.error(f"Failed to sync notified body {body_data.get('nando_id')}: {e}")
                stats["errors"] += 1

        self.db.commit()
        logger.info(f"[OK] NANDO sync: {stats['new']} new, {stats['updated']} updated, {stats['errors']} errors")
        return stats

    async def sync_tris(self, days: int = 7, country: Optional[str] = None,
                        from_id: Optional[int] = None, max_new: int = 400,
                        max_seconds: Optional[int] = None,
                        dry_run: bool = False) -> Dict[str, int]:
        """
        Sync TRIS technical regulation notifications.

        Writes into the canonical `tris_notifications` table that backs
        /api/v1/tris-notifications. Also mirrors into `technical_regulations`
        so the legacy /api/dg_grow/* surface + CPV alert matching keep working.

        Args:
            days: Look back period (default: 7)
            country: Optional country filter
            dry_run: read TRIS and the table, say what would be written, write nothing

        Returns:
            Stats dict
        """
        logger.info(f"[START] TRIS sync (days={days}, country={country})")
        stats = {"synced": 0, "new": 0, "updated": 0, "errors": 0}

        if country and not dry_run:
            notifications = await self.tris.search_notifications(country=country)
            for notif in notifications:
                self._write_tris(self.db, notif, stats)
            self.db.commit()
            return stats

        # Frontier = the highest TRIS page id already stored, read from the
        # source URL (/en/notification/<id>). See get_recent_notifications.
        from sqlalchemy import text as _text
        from core.database import SessionLocal
        frontier = self.db.execute(_text(
            "SELECT max(substring(source_url from '/notification/([0-9]+)')::int) "
            "FROM tris_notifications")).scalar()
        if from_id is not None:
            # An explicit backfill range: count up from here instead.
            frontier = from_id - 1
        # Release the connection before the long fetch: pool_pre_ping only
        # fires on checkout, so a session held across it dies. On 23 Sep 2026
        # two runs of one to two hours each lost every row, once at the write
        # and once inside close() itself.
        try:
            self.db.close()
        except Exception:  # noqa: BLE001
            self.db.invalidate()

        # Write as we go, in batches of 10, each in a fresh short session: a
        # dead connection costs at most one batch, and a crash keeps the rest.
        batch: List[Dict[str, Any]] = []

        def flush() -> None:
            if not batch:
                return
            if dry_run:
                self._count_tris(batch, stats)
                batch.clear()
                return
            wdb = SessionLocal()
            try:
                for n in batch:
                    self._write_tris(wdb, n, stats)
                wdb.commit()
            except Exception as exc:  # noqa: BLE001
                logger.error(f"TRIS batch write failed ({len(batch)} rows): {exc}")
                stats["errors"] += len(batch)
                try:
                    wdb.rollback()
                except Exception:  # noqa: BLE001
                    pass
            finally:
                try:
                    wdb.close()
                except Exception:  # noqa: BLE001
                    pass
            batch.clear()

        def on_item(notif: Dict[str, Any]) -> None:
            batch.append(notif)
            if len(batch) >= 10:
                flush()

        import time as _time
        deadline = (_time.monotonic() + max_seconds) if max_seconds else None
        await self.tris.get_recent_notifications(days=days, frontier=frontier, on_item=on_item,
                                                 max_new=max_new,
                                                 recheck=0 if from_id is not None else 20,
                                                 deadline=deadline)
        flush()
        stats["frontier_before"] = frontier
        stats["frontier_after"] = getattr(self.tris, "last_frontier", frontier)
        stats["throttled"] = bool(getattr(self.tris, "throttled", False))
        stats["budget_hit"] = bool(getattr(self.tris, "budget_hit", False))
        stats["blocked"] = bool(getattr(self.tris, "blocked", False))
        stats["fetch_error"] = getattr(self.tris, "fetch_error", None)
        logger.info(f"[OK] TRIS sync: {stats['new']} new, {stats['updated']} updated, {stats['errors']} errors")
        return stats

    def _count_tris(self, notifications: List[Dict[str, Any]], stats: Dict[str, Any]) -> None:
        """Dry run: which of these the table holds, by the key _write_tris uses."""
        from core.database import SessionLocal
        numbers = [str(n.get("reference") or n.get("notification_number")) for n in notifications]
        db = SessionLocal()
        try:
            held = {r[0] for r in db.query(TRISNotification.notification_number).filter(
                TRISNotification.notification_number.in_(numbers)).all()}
        finally:
            db.close()
        new = [x for x in numbers if x not in held]
        stats["synced"] += len(numbers)
        stats["new"] += len(new)
        stats["updated"] += len(numbers) - len(new)
        stats.setdefault("sample_new", []).extend(new[:5 - len(stats.get("sample_new", []))])

    def _write_tris(self, db, notif: Dict[str, Any], stats: Dict[str, Any]) -> None:
        """Upsert one TRIS notification (tris_notifications + the legacy mirror)."""
        try:
            # The TRIS scraper emits TWO identifiers:
            #   - `reference`           — human-readable, e.g. "2026/0115/CZ"
            #   - `notification_number` — upstream's internal integer id
            # The canonical key is the reference (matches what citizens see
            # on the TRIS portal and what `/api/v1/tris-notifications`
            # exposes as `notification_number` in the response).
            number = notif.get("reference") or notif.get("notification_number")
            if not number:
                return
            number = str(number)  # tris_notifications.notification_number is varchar

            # Parse dates
            notification_date = None
            standstill_end = None
            date_str = notif.get("notification_date")
            if date_str:
                try:
                    notification_date = datetime.fromisoformat(date_str) if isinstance(date_str, str) else date_str
                except (ValueError, TypeError):
                    pass
            standstill_str = notif.get("standstill_end_date")
            if standstill_str:
                try:
                    standstill_end = datetime.fromisoformat(standstill_str) if isinstance(standstill_str, str) else standstill_str
                except (ValueError, TypeError):
                    pass

            country_alpha2 = notif.get("country") or notif.get("notifying_country") or "??"
            title_value = notif.get("title") or number

            # 1) Canonical write into tris_notifications (the v1 API table).
            existing_tris = db.query(TRISNotification).filter(
                TRISNotification.notification_number == number
            ).first()
            now = datetime.utcnow()
            if existing_tris:
                existing_tris.notifying_country = country_alpha2
                existing_tris.title = title_value
                existing_tris.short_summary = notif.get("description") or existing_tris.short_summary
                if notification_date:
                    existing_tris.notification_date = notification_date.date() if hasattr(notification_date, "date") else notification_date
                if standstill_end:
                    existing_tris.standstill_until = standstill_end.date() if hasattr(standstill_end, "date") else standstill_end
                existing_tris.sector = notif.get("product_sector") or existing_tris.sector
                existing_tris.products_or_services = notif.get("product_description") or existing_tris.products_or_services
                existing_tris.source_url = notif.get("source_url") or existing_tris.source_url
                existing_tris.main_content = notif.get("main_content") or existing_tris.main_content
                existing_tris.full_text_summary = notif.get("grounds") or existing_tris.full_text_summary
                if "comments_by" in notif:
                    existing_tris.member_state_observations = notif["comments_by"]
                if "detailed_opinions" in notif:
                    existing_tris.detailed_opinions = notif["detailed_opinions"]
                existing_tris.pdf_url = notif.get("document_url") or existing_tris.pdf_url
                related = notif.get("related_eu_legislation")
                if related is not None:
                    existing_tris.related_celex = related if isinstance(related, list) else [related]
                existing_tris.last_updated = now
                stats["updated"] += 1
            else:
                db.add(TRISNotification(
                    notification_number=number,
                    notifying_country=country_alpha2,
                    title=title_value,
                    short_summary=notif.get("description"),
                    notification_date=(
                        notification_date.date()
                        if hasattr(notification_date, "date")
                        else (notification_date or now.date())
                    ),
                    standstill_until=(
                        standstill_end.date() if hasattr(standstill_end, "date") else standstill_end
                    ),
                    sector=notif.get("product_sector"),
                    products_or_services=notif.get("product_description"),
                    main_content=notif.get("main_content"),
                    full_text_summary=notif.get("grounds"),
                    # Issuers of comments (Commission and/or Member States)
                    # and of detailed opinions, as TRIS lists them.
                    member_state_observations=notif.get("comments_by") or [],
                    detailed_opinions=notif.get("detailed_opinions") or [],
                    source_url=notif.get("source_url") or (
                        "https://technical-regulation-information-system.ec.europa.eu/"
                        + number.replace("/", "-")
                    ),
                    pdf_url=notif.get("document_url"),
                    related_celex=(
                        notif.get("related_eu_legislation")
                        if isinstance(notif.get("related_eu_legislation"), list)
                        else ([notif["related_eu_legislation"]] if notif.get("related_eu_legislation") else [])
                    ),
                    scraped_at=now,
                    first_seen=now,
                    last_updated=now,
                ))
                stats["new"] += 1

            # 2) Mirror into technical_regulations so the legacy
            # /api/dg_grow/* read path + CPV alert matching keep working.
            existing_tr = db.query(TechnicalRegulation).filter(
                TechnicalRegulation.reference == number
            ).first()
            if existing_tr:
                existing_tr.title = title_value
                existing_tr.country = country_alpha2
                existing_tr.country_name = notif.get("country_name", existing_tr.country_name)
                if notification_date:
                    existing_tr.notification_date = notification_date
                if standstill_end:
                    existing_tr.standstill_end_date = standstill_end
                existing_tr.cpv_mapping = notif.get("cpv_mapping", existing_tr.cpv_mapping)
                existing_tr.status = notif.get("status", existing_tr.status)
                if "has_comments" in notif:
                    existing_tr.has_comments = notif["has_comments"]
                if "has_detailed_opinion" in notif:
                    existing_tr.has_detailed_opinion = notif["has_detailed_opinion"]
            else:
                # technical_regulations.notification_number is an INTEGER
                # NOT NULL upstream id (legacy schema). Reuse the raw
                # numeric id when the scraper provides one; otherwise
                # synth a hash from the reference so the mirror still
                # inserts (alert matching still works via cpv_mapping).
                legacy_id = notif.get("notification_number")
                if not isinstance(legacy_id, int):
                    try:
                        legacy_id = int(legacy_id) if legacy_id is not None else abs(hash(number)) % 2_000_000_000
                    except (TypeError, ValueError):
                        legacy_id = abs(hash(number)) % 2_000_000_000
                db.add(TechnicalRegulation(
                    notification_number=legacy_id,
                    reference=number,
                    title=title_value,
                    description=notif.get("description"),
                    product_sector=notif.get("product_sector"),
                    country=country_alpha2,
                    country_name=notif.get("country_name"),
                    notification_date=notification_date or now,
                    standstill_end_date=standstill_end,
                    status=notif.get("status", "notified"),
                    has_detailed_opinion=notif.get("has_detailed_opinion", False),
                    has_comments=notif.get("has_comments", False),
                    related_eu_legislation=notif.get("related_eu_legislation"),
                    cpv_mapping=notif.get("cpv_mapping"),
                    source_url=notif.get("source_url"),
                    raw_data=notif.get("raw_data"),
                ))

            stats["synced"] += 1

        except Exception as e:
            logger.error(f"Failed to sync TRIS notification {notif.get('notification_number')}: {e}")
            stats["errors"] += 1



    async def sync_tbt(self, eu_only: bool = True) -> Dict[str, int]:
        """
        Sync TBT trade barrier notifications.

        Args:
            eu_only: Only sync EU-originated notifications (default: True)

        Returns:
            Stats dict
        """
        logger.info(f"[START] TBT sync (eu_only={eu_only})")
        stats = {"synced": 0, "new": 0, "updated": 0, "errors": 0}

        notifications = await self.tbt.get_latest_eu_notifications(limit=50)
        if self.tbt.refused:
            stats["refused"] = self.tbt.refused

        for notif in notifications:
            try:
                notif_id = notif.get("notification_id")
                if not notif_id:
                    continue

                existing = self.db.query(TradeBarrierNotification).filter(
                    TradeBarrierNotification.notification_id == notif_id
                ).first()

                notification_date = None
                date_str = notif.get("notification_date")
                if date_str:
                    try:
                        notification_date = datetime.fromisoformat(date_str) if isinstance(date_str, str) else date_str
                    except (ValueError, TypeError):
                        pass

                if existing:
                    existing.title = notif.get("title", existing.title)
                    existing.country = notif.get("country", existing.country)
                    existing.cpv_mapping = notif.get("cpv_mapping", existing.cpv_mapping)
                    existing.product_area = notif.get("product_area", existing.product_area)
                    stats["updated"] += 1
                else:
                    new_tbt = TradeBarrierNotification(
                        notification_id=notif_id,
                        symbol=notif.get("symbol"),
                        title=notif.get("title", ""),
                        description=notif.get("description"),
                        product_description=notif.get("product_description"),
                        objective=notif.get("objective"),
                        country=notif.get("country", ""),
                        country_code=notif.get("country_code"),
                        hs_codes=notif.get("hs_codes"),
                        ics_codes=notif.get("ics_codes"),
                        product_area=notif.get("product_area"),
                        notification_date=notification_date or datetime.utcnow(),
                        comment_deadline=None,
                        status=notif.get("status", "notified"),
                        is_eu_notification=notif.get("is_eu_notification", False),
                        cpv_mapping=notif.get("cpv_mapping"),
                        source_url=notif.get("source_url"),
                        raw_data=notif.get("raw_data"),
                    )
                    self.db.add(new_tbt)
                    stats["new"] += 1

                stats["synced"] += 1

            except Exception as e:
                logger.error(f"Failed to sync TBT notification {notif.get('notification_id')}: {e}")
                stats["errors"] += 1

        self.db.commit()
        logger.info(f"[OK] TBT sync: {stats['new']} new, {stats['updated']} updated, {stats['errors']} errors")
        return stats

    async def sync_emi(self) -> Dict[str, int]:
        """
        Sync EMI industrial ecosystem reference data.

        Since EMI doesn't have a public data API, this populates
        the reference data from our structured mappings and
        attempts to scrape available reports.

        Returns:
            Stats dict
        """
        logger.info("[START] EMI sync (reference data)")
        stats = {"synced": 0, "new": 0, "updated": 0, "errors": 0}

        # Populate reference data from structured mappings
        for ecosystem_name, ecosystem_data in ECOSYSTEMS.items():
            for indicator_key in ecosystem_data["indicators"]:
                indicator = INDICATORS.get(indicator_key, {})

                try:
                    existing = self.db.query(IndustrialEcosystemData).filter(
                        and_(
                            IndustrialEcosystemData.ecosystem == ecosystem_name,
                            IndustrialEcosystemData.indicator == indicator.get("name", indicator_key),
                            IndustrialEcosystemData.period == "reference",
                        )
                    ).first()

                    if not existing:
                        new_data = IndustrialEcosystemData(
                            ecosystem=ecosystem_name,
                            indicator=indicator.get("name", indicator_key),
                            period="reference",
                            unit=indicator.get("unit", ""),
                            dimension=indicator.get("dimension", ""),
                            sub_dimension=indicator.get("sub_dimension", ""),
                            cpv_categories=ecosystem_data["cpv"],
                            source_url=f"{self.emi.BASE_URL}/ecosystems",
                        )
                        self.db.add(new_data)
                        stats["new"] += 1

                    stats["synced"] += 1

                except Exception as e:
                    logger.error(f"Failed to sync EMI data for {ecosystem_name}/{indicator_key}: {e}")
                    stats["errors"] += 1

        self.db.commit()
        logger.info(f"[OK] EMI sync: {stats['new']} new reference records, {stats['errors']} errors")
        return stats

    def get_stats(self) -> Dict[str, Any]:
        """Get database counts for each DG GROW table."""
        return {
            "notified_bodies": self.db.query(NotifiedBody).count(),
            "technical_regulations": self.db.query(TechnicalRegulation).count(),
            "trade_barrier_notifications": self.db.query(TradeBarrierNotification).count(),
            "industrial_ecosystem_data": self.db.query(IndustrialEcosystemData).count(),
        }

    def get_notified_bodies_for_tender(self, cpv_code: str, country: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Get notified bodies relevant to a tender's CPV code and country.
        Used by Tenderator Bid Checklist.

        Args:
            cpv_code: Tender's main CPV code
            country: Buyer country (optional, filters bodies in that country)

        Returns:
            List of relevant notified bodies
        """
        cpv_category = cpv_code[:2]

        query = self.db.query(NotifiedBody).filter(
            NotifiedBody.status == "active",
            NotifiedBody.cpv_mapping.any(cpv_category),
        )

        if country:
            query = query.filter(NotifiedBody.country == country)

        bodies = query.order_by(NotifiedBody.body_name).limit(20).all()
        return [b.to_summary_dict() for b in bodies]

    def get_regulatory_risks_for_tender(
        self,
        cpv_code: str,
        country: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Get regulatory risk signals for a tender.
        Combines TRIS (national regulations) and TBT (trade barriers).
        Used by Tenderator for risk assessment.

        Args:
            cpv_code: Tender's main CPV code
            country: Buyer country

        Returns:
            Risk assessment dict
        """
        cpv_category = cpv_code[:2]
        risks = {
            "technical_regulations": [],
            "trade_barriers": [],
            "risk_level": "low",
        }

        # TRIS: national regulations affecting this sector
        tris_query = self.db.query(TechnicalRegulation).filter(
            TechnicalRegulation.cpv_mapping.any(cpv_category),
            TechnicalRegulation.status.in_(["notified", "standstill"]),
        )
        if country:
            tris_query = tris_query.filter(TechnicalRegulation.country == country)
        tris_results = tris_query.order_by(TechnicalRegulation.notification_date.desc()).limit(5).all()
        risks["technical_regulations"] = [r.to_dict() for r in tris_results]

        # TBT: trade barriers
        tbt_query = self.db.query(TradeBarrierNotification).filter(
            TradeBarrierNotification.cpv_mapping.any(cpv_category),
            TradeBarrierNotification.status == "notified",
        )
        tbt_results = tbt_query.order_by(TradeBarrierNotification.notification_date.desc()).limit(5).all()
        risks["trade_barriers"] = [r.to_dict() for r in tbt_results]

        # Assess risk level
        total_risks = len(risks["technical_regulations"]) + len(risks["trade_barriers"])
        if total_risks >= 5:
            risks["risk_level"] = "high"
        elif total_risks >= 2:
            risks["risk_level"] = "medium"

        return risks

    def get_ecosystem_context_for_tender(self, cpv_code: str) -> List[Dict[str, Any]]:
        """
        Get industrial ecosystem context for a tender's sector.
        Used by chatbot to provide sector intelligence.

        Args:
            cpv_code: Tender's CPV code

        Returns:
            List of ecosystem data points
        """
        return self.emi.get_ecosystems_for_cpv(cpv_code)
