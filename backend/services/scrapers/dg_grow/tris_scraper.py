"""
TRIS - Technical Regulation Information System Scraper

Scrapes notifications of draft national technical regulations under
Directive (EU) 2015/1535 (the transparency procedure, ex 98/34/EC).

When an EU member state drafts a new technical regulation, it must
notify the Commission via TRIS. Other member states can comment,
and the Commission can issue detailed opinions or block adoption.

Source: https://technical-regulation-information-system.ec.europa.eu

Integration with Tenderator:
- Alerts users when new national regulations may affect their tender sectors
- Maps regulations to CPV codes for sector-based notifications
- Tracks standstill periods that may delay procurement timelines
"""

import asyncio
import json
import logging
import re
import sys
import time
from pathlib import Path
from typing import List, Dict, Any, Optional
from datetime import datetime, timedelta

from services.scrapers.base_scraper import BaseScraper

logger = logging.getLogger(__name__)

# Country code mapping for TRIS
TRIS_COUNTRY_MAP = {
    "Austria": "AT", "Belgium": "BE", "Bulgaria": "BG", "Croatia": "HR",
    "Cyprus": "CY", "Czech Republic": "CZ", "Czechia": "CZ",
    "Denmark": "DK", "Estonia": "EE", "Finland": "FI", "France": "FR",
    "Germany": "DE", "Greece": "GR", "Hungary": "HU", "Ireland": "IE",
    "Italy": "IT", "Latvia": "LV", "Lithuania": "LT", "Luxembourg": "LU",
    "Malta": "MT", "Netherlands": "NL", "Poland": "PL", "Portugal": "PT",
    "Romania": "RO", "Slovakia": "SK", "Slovenia": "SI", "Spain": "ES",
    "Sweden": "SE", "Norway": "NO", "Iceland": "IS", "Liechtenstein": "LI",
    "Switzerland": "CH", "Turkey": "TR",
}

# Sector-to-CPV mapping for technical regulations
SECTOR_CPV_MAP = {
    "construction": ["44", "45"],
    "building": ["44", "45"],
    "food": ["15"],
    "transport": ["34"],
    "vehicle": ["34"],
    "railway": ["34"],
    "automotive": ["34"],
    "electrical": ["31"],
    "electronic": ["32"],
    "telecom": ["32"],
    "medical": ["33"],
    "pharmaceutical": ["33"],
    "chemical": ["24"],
    "textile": ["19"],
    "machinery": ["42", "43"],
    "energy": ["09", "31"],
    "gas": ["09", "42"],
    "fire": ["35"],
    "safety": ["35"],
    "environmental": ["90"],
    "waste": ["90"],
    "water": ["41", "65"],
    "agricultural": ["03", "16"],
    "mining": ["43"],
    "packaging": ["44"],
    "cosmetic": ["33"],
    "tobacco": ["15"],
    "alcohol": ["15"],
    "weapon": ["35"],
    "explosive": ["35"],
    "lift": ["42", "45"],
    "elevator": ["42", "45"],
    "pressure": ["42"],
    "measuring": ["38"],
    "weighing": ["38"],
    "toy": ["37"],
    "pyrotechnic": ["35"],
    "marine": ["34"],
    "aeronautic": ["34"],
}


# Headings of the notification page's sections and footer: never a notification's title.
SECTION_HEADINGS = {"notification detail", "message", "disclosed messages", "stakeholders contributions",
                    "follow us", "internal market, industry, entrepreneurship and smes", "draft text"}


class TrisRateLimited(Exception):
    """TRIS answered 429. Never a missing notification."""


class TRISScraper(BaseScraper):
    """
    Scraper for TRIS technical regulation notifications.

    Scrapes the TRIS website for new and recent notifications.
    Each notification represents a draft national technical regulation
    that must undergo a 3-month EU standstill period.
    """

    BASE_URL = "https://technical-regulation-information-system.ec.europa.eu"

    def __init__(self):
        super().__init__(
            base_url=self.BASE_URL,
            name="TRIS",
            rate_limit_delay=3.0,  # Conservative - EC website
            cache_ttl=3600,  # 1h cache
        )
        self._reset_run_state()

    def _reset_run_state(self) -> None:
        self.throttled = False
        self.budget_hit = False
        self.blocked = False
        self.fetch_error: Optional[str] = None
        self.last_frontier: Optional[int] = None

    async def search(self, query: str, **kwargs) -> List[Dict[str, Any]]:
        """Search technical regulation notifications."""
        return await self.search_notifications(query=query, **kwargs)

    async def get_document(self, document_id: str) -> Dict[str, Any]:
        """Get a specific notification by number."""
        return await self.get_notification(int(document_id))

    async def get_latest_updates(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Get notifications from the last 7 days."""
        return await self.get_recent_notifications(days=7)

    async def get_recent_notifications(
        self,
        days: int = 7,
        frontier: Optional[int] = None,
        recheck: int = 20,
        max_new: int = 400,
        miss_limit: int = 60,
        on_item=None,
        deadline: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch new notifications, and re-read recent ones, by page id.

        TRIS has no usable list, so notifications are read one detail page at a time by their
        internal id (/en/notification/<id>): upwards from `frontier` (the highest id stored)
        until `miss_limit` ids in a row do not exist, at most `max_new`; then the `recheck` ids
        at and below it, because comments, detailed opinions and standstill extensions arrive
        weeks later. The crawl is Scrapy's (tris_scrapy.py).
        """
        base = frontier if frontier is not None else 27740
        results: List[Dict[str, Any]] = []

        def take(detail: Dict[str, Any]) -> None:
            results.append(detail)
            if on_item:
                on_item(detail)   # persisted by the caller as it arrives

        end = await self._crawl({"frontier": base, "recheck": recheck, "max_new": max_new,
                                 "miss_limit": miss_limit}, take, deadline)
        self.last_frontier = max(end.get("frontier") or base, base)
        logger.info(f"[OK] TRIS: {len(results)} read; frontier now {self.last_frontier}")
        return results

    async def get_notifications_by_id(self, ids: List[int], on_item=None,
                                      deadline: Optional[float] = None) -> List[Dict[str, Any]]:
        """Read exactly these page ids, in order, in one crawl."""
        results: List[Dict[str, Any]] = []

        def take(detail: Dict[str, Any]) -> None:
            results.append(detail)
            if on_item:
                on_item(detail)

        await self._crawl({"ids": [int(i) for i in ids]}, take, deadline)
        return results

    async def _crawl(self, plan: Dict[str, Any], take, deadline: Optional[float] = None) -> Dict[str, Any]:
        """Run one crawl in its own process and set the run state from how it ended."""
        self._reset_run_state()
        plan = dict(plan, base_url=self.BASE_URL)
        if deadline is not None:
            plan["max_seconds"] = max(deadline - time.monotonic(), 1)
        end: Dict[str, Any] = {}
        async for record in self._run_spider(plan):
            if record["type"] == "item":
                take(record["detail"])
            else:
                end = record
        if not end:
            raise RuntimeError("TRIS crawl ended without saying how (see its log)")
        self.throttled = bool(end.get("throttled"))
        self.budget_hit = bool(end.get("budget_hit"))
        self.blocked = bool(end.get("blocked"))
        self.fetch_error = end.get("error")
        if not (end.get("finished") or self.throttled or self.budget_hit or self.blocked or self.fetch_error):
            self.fetch_error = "crawl stopped early (robots.txt or a Scrapy error)"
        return end

    async def _run_spider(self, plan: Dict[str, Any]):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "services.scrapers.dg_grow.tris_scrapy",
            cwd=str(Path(__file__).resolve().parents[3]),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=2 ** 25)
        try:
            process.stdin.write(json.dumps(plan).encode())
            await process.stdin.drain()
            process.stdin.close()
            async for line in process.stdout:
                yield json.loads(line)
            if await process.wait() != 0:
                raise RuntimeError(f"TRIS crawl exited with code {process.returncode}")
        finally:
            if process.returncode is None:
                process.kill()

    async def search_notifications(
        self,
        query: Optional[str] = None,
        year: Optional[int] = None,
        country: Optional[str] = None,
        number: Optional[int] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """
        Search TRIS notifications by year, country, or number.

        Args:
            query: Free-text search (searches title)
            year: Notification year (2001-2026)
            country: Country code (ISO alpha-2) or full name
            number: Specific notification number
            limit: Max results

        Returns:
            List of notification records
        """
        params = {}
        if year:
            params["year"] = str(year)
        if country:
            # TRIS uses full country names
            if len(country) == 2:
                for name, code in TRIS_COUNTRY_MAP.items():
                    if code == country.upper():
                        params["country"] = name
                        break
            else:
                params["country"] = country

        url = f"{self.BASE_URL}/en/search"
        try:
            content = await self._fetch(url, params=params)
            soup = self._parse_html(content)
            results = self._parse_notification_list(soup)

            # Filter by query if provided
            if query:
                query_lower = query.lower()
                results = [r for r in results if query_lower in r.get("title", "").lower()]

            return results[:limit]
        except Exception as e:
            logger.error(f"Failed to search TRIS notifications: {e}")
            return []

    async def get_notification(self, notification_number: int) -> Dict[str, Any]:
        """
        Get detailed information for a specific notification.

        Args:
            notification_number: TRIS page id (e.g., 27736)

        Returns:
            Detailed notification record, or {} when there is none
        """
        found = await self.get_notifications_by_id([notification_number])
        if self.throttled or self.blocked:
            raise TrisRateLimited(f"TRIS refused id {notification_number}")
        return found[0] if found else {}

    def _parse_notification_list(self, soup) -> List[Dict[str, Any]]:
        """Parse a list of notifications from TRIS HTML."""
        results = []

        # TRIS lists notifications in tables or card layouts
        rows = soup.select("table tbody tr, .notification-item, .tris-notification")

        for row in rows:
            try:
                notification = self._extract_notification_from_row(row)
                if notification:
                    results.append(notification)
            except Exception as e:
                logger.debug(f"Failed to parse TRIS row: {e}")
                continue

        # Also try to find notifications in links
        if not results:
            links = soup.find_all("a", href=re.compile(r"/notification/\d+"))
            for link in links:
                try:
                    href = link.get("href", "")
                    number_match = re.search(r"/notification/(\d+)", href)
                    if number_match:
                        number = int(number_match.group(1))
                        # Get surrounding text for title
                        parent = link.find_parent(["tr", "div", "li", "article"])
                        title = ""
                        if parent:
                            title = parent.get_text(separator=" ", strip=True)
                        else:
                            title = link.get_text(strip=True)

                        # Try to extract country and date
                        country = ""
                        date_str = ""
                        if parent:
                            text = parent.get_text(separator="|", strip=True)
                            parts = text.split("|")
                            for part in parts:
                                part = part.strip()
                                # Check if it's a country
                                if part in TRIS_COUNTRY_MAP:
                                    country = part
                                # Check if it's a date
                                date_match = re.match(r"\d{2}/\d{2}/\d{4}", part)
                                if date_match:
                                    date_str = date_match.group()

                        country_code = TRIS_COUNTRY_MAP.get(country, "")
                        notification_date = None
                        if date_str:
                            try:
                                notification_date = datetime.strptime(date_str, "%d/%m/%Y")
                            except ValueError:
                                pass

                        # Map to CPV
                        cpv_codes = self._map_title_to_cpv(title)

                        results.append({
                            "notification_number": number,
                            "reference": f"{datetime.now().year}/{number}/{country_code}" if country_code else str(number),
                            "title": title,
                            "country": country_code,
                            "country_name": country,
                            "notification_date": notification_date.isoformat() if notification_date else None,
                            "standstill_end_date": (notification_date + timedelta(days=90)).isoformat() if notification_date else None,
                            "status": "notified",
                            "cpv_mapping": cpv_codes,
                            "source_url": f"{self.BASE_URL}/en/notification/{number}",
                        })
                except Exception as e:
                    logger.debug(f"Failed to parse TRIS link: {e}")

        logger.info(f"[OK] TRIS: parsed {len(results)} notifications")
        return results

    def _extract_notification_from_row(self, row) -> Optional[Dict[str, Any]]:
        """Extract a notification from a table row or card element."""
        cols = row.find_all("td") if row.name == "tr" else []

        if len(cols) >= 3:
            number_text = cols[0].get_text(strip=True)
            number_match = re.search(r"(\d+)", number_text)
            if not number_match:
                return None

            number = int(number_match.group(1))
            country_text = cols[1].get_text(strip=True) if len(cols) > 1 else ""
            title = cols[2].get_text(strip=True) if len(cols) > 2 else ""
            date_text = cols[3].get_text(strip=True) if len(cols) > 3 else ""

            country_code = TRIS_COUNTRY_MAP.get(country_text, country_text[:2] if len(country_text) >= 2 else "")

            notification_date = None
            if date_text:
                try:
                    notification_date = datetime.strptime(date_text, "%d/%m/%Y")
                except ValueError:
                    pass

            cpv_codes = self._map_title_to_cpv(title)

            return {
                "notification_number": number,
                "reference": f"{datetime.now().year}/{number}/{country_code}",
                "title": title,
                "country": country_code,
                "country_name": country_text,
                "notification_date": notification_date.isoformat() if notification_date else None,
                "standstill_end_date": (notification_date + timedelta(days=90)).isoformat() if notification_date else None,
                "status": "notified",
                "cpv_mapping": cpv_codes,
                "source_url": f"{self.BASE_URL}/en/notification/{number}",
            }

        return None

    def _parse_notification_detail(self, soup, notification_number: int) -> Dict[str, Any]:
        """
        Parse a notification detail page.

        TRIS uses the Europa Component Library (ECL) grid layout:
        labels in ecl-col-3 divs, values in sibling ecl-col-9 divs.
        """
        result = {
            "notification_number": notification_number,
            "source_url": f"{self.BASE_URL}/en/notification/{notification_number}",
        }

        # ECL grid pattern: label in ecl-col-3, value in next sibling ecl-col
        for label_div in soup.find_all("div", class_=re.compile(r"ecl-col-3")):
            label = label_div.get_text(strip=True).rstrip(":").lower()
            value_div = label_div.find_next_sibling("div", class_=re.compile(r"ecl-col"))
            if not value_div:
                continue
            value = value_div.get_text(separator=", ", strip=True)
            if not value:
                continue

            if "notification number" in label:
                result["reference"] = value
                # Parse "2026/0111/DK (Denmark)" -> country code + name
                ref_match = re.match(r"(\d{4}/\d+)/(\w{2})\s*\(([^)]+)\)", value)
                if ref_match:
                    result["reference"] = f"{ref_match.group(1)}/{ref_match.group(2)}"
                    result["country"] = ref_match.group(2)
                    result["country_name"] = ref_match.group(3)
            elif "date received" in label:
                try:
                    result["notification_date"] = datetime.strptime(value, "%d/%m/%Y").isoformat()
                except ValueError:
                    result["notification_date"] = value
            elif "standstill" in label:
                # "28/08/2026 (28/09/2026)": the bracketed date is the standstill
                # as EXTENDED by a detailed opinion. The effective end is the
                # latest date shown; the original is kept for the record.
                dates = []
                for d in re.findall(r"\d{2}/\d{2}/\d{4}", value):
                    try:
                        dates.append(datetime.strptime(d, "%d/%m/%Y"))
                    except ValueError:
                        pass
                if dates:
                    result["standstill_end_date"] = max(dates).isoformat()
                    result["standstill_original_end_date"] = dates[0].isoformat()
                    result["standstill_extended"] = len(dates) > 1 and max(dates) > dates[0]
            elif "confidential" in label:
                result["confidential"] = value.strip().lower().startswith("yes")
            elif "title" in label or "subject" in label:
                result["title"] = value
            elif "sector" in label or "product" in label:
                result["product_sector"] = value
            elif "description" in label or "content" in label:
                result["description"] = value
            elif "legislation" in label or "directive" in label:
                result.setdefault("related_eu_legislation", []).append(value)
            elif "opinion" in label:
                # The value names the issuers ("European Commission, Germany"),
                # it is never "yes"; the old test read every one as False.
                issuers = [v.strip() for v in value.split(",") if v.strip()]
                result["detailed_opinions"] = issuers
                result["has_detailed_opinion"] = bool(issuers)
            elif "comment" in label:
                issuers = [v.strip() for v in value.split(",") if v.strip()]
                result["comments_by"] = issuers
                result["has_comments"] = bool(issuers)

        # The page's own title: the h2 under "Notification Detail" (ecl-u-type-color-primary),
        # in English once TRIS has translated it. The old fallback took the first h1/h2 it
        # could, and 43 notifications were titled "Stakeholders Contributions", a section
        # heading (16 Oct 2026). A section heading is never a title.
        own = soup.find("h2", class_=re.compile(r"ecl-u-type-color-primary"))
        own_text = own.get_text(" ", strip=True) if own else ""
        if own_text and own_text.lower() not in SECTION_HEADINGS:
            result["title"] = own_text
        if "title" not in result:
            for heading in soup.find_all(["h1", "h2"]):
                text = heading.get_text(strip=True)
                if (text and "notification" not in text.lower() and "tris" not in text.lower()
                        and len(text) > 10 and text.lower() not in SECTION_HEADINGS
                        and "footer" not in " ".join(heading.get("class") or [])):
                    result["title"] = text
                    break

        # If still no title, use the reference as a fallback. A confidential notification
        # (emergency procedure) is published with an empty title: say so rather than
        # leave a heading or a bare reference that reads like a parsing gap.
        if "title" not in result and "reference" in result:
            result["title"] = (f"TRIS notification {result['reference']}: confidential, no title published"
                               if result.get("confidential") else f"TRIS Notification {result['reference']}")

        # The notification message's numbered fields: 6 products, 8 main
        # content, 9 grounds. The DPP watch matches on these, not on the title.
        text = soup.get_text("\n", strip=True)
        msg = text.find("MSG 001")
        if msg >= 0:
            body = text[msg:msg + 20000]
            for num, key, nxt in (("6", "product_description", "7"), ("8", "main_content", "9"),
                                  ("9", "grounds", "10")):
                m = re.search(rf"(?:^|\n){num}\.\s(.+?)(?=\n{nxt}\.\s|\Z)", body, re.S)
                if m:
                    result[key] = re.sub(r"\s+", " ", m.group(1)).strip()[:6000]

        # Status from the effective standstill. A passed standstill means the
        # Member State MAY adopt, not that it did: never "adopted".
        if result.get("standstill_end_date"):
            try:
                standstill_end = datetime.fromisoformat(result["standstill_end_date"])
                if standstill_end > datetime.utcnow():
                    result["status"] = "standstill"
                else:
                    result["status"] = "standstill_ended"
            except (ValueError, TypeError):
                result["status"] = "notified"
        else:
            result["status"] = "notified"

        # Map to CPV
        text_for_cpv = " ".join([
            result.get("title", ""),
            result.get("description", ""),
            result.get("product_sector", ""),
        ])
        result["cpv_mapping"] = self._map_title_to_cpv(text_for_cpv)

        return result

    def _map_title_to_cpv(self, text: str) -> List[str]:
        """Map notification title/description to CPV codes."""
        if not text:
            return []

        text_lower = text.lower()
        cpv_codes = set()

        for keyword, codes in SECTOR_CPV_MAP.items():
            if keyword in text_lower:
                cpv_codes.update(codes)

        return list(cpv_codes)

    async def get_notifications_for_country(self, country_code: str, year: Optional[int] = None) -> List[Dict[str, Any]]:
        """Get all notifications for a specific country."""
        return await self.search_notifications(country=country_code, year=year or datetime.now().year)

    async def get_notifications_affecting_sector(self, cpv_code: str, days: int = 30) -> List[Dict[str, Any]]:
        """
        Find recent technical regulation notifications that affect a CPV sector.
        Used by Tenderator to alert users about regulatory changes.

        Args:
            cpv_code: CPV code (first 2 digits used for matching)
            days: Look back period in days

        Returns:
            List of relevant notifications
        """
        recent = await self.get_recent_notifications(days=days)
        cpv_category = cpv_code[:2]

        relevant = [
            n for n in recent
            if cpv_category in (n.get("cpv_mapping") or [])
        ]

        logger.info(f"[OK] TRIS: {len(relevant)} notifications affecting CPV {cpv_category} "
                     f"out of {len(recent)} recent notifications")
        return relevant
