"""
EP Calendar Loader.

Reads EP parliamentary calendar JSON files and converts them
into EUCalendarEvent-compatible dicts for the sync service.

Source: knowledge_base/calendars/ep_calendar_{year}.json

Created: February 2026
"""

import json
import os
import logging
from datetime import datetime, date, timedelta
from typing import List, Dict, Any, Optional

logger = logging.getLogger(__name__)

# Day name to weekday offset (Monday=0)
DAY_OFFSETS = {
    "Monday": 0,
    "Tuesday": 1,
    "Wednesday": 2,
    "Thursday": 3,
    "Friday": 4,
    "Saturday": 5,
    "Sunday": 6,
}

# Activity type to event_type mapping.
#
# external_activities used to be mapped onto group_week because the DB enum
# had no value for it. That told users the political groups were meeting in
# Brussels during what is actually a constituency week. Migration 203 added
# the enum value; the mapping is now 1:1 and must stay that way.
ACTIVITY_TYPE_MAP = {
    "plenary_session": "plenary_session",
    "committee_week": "committee_week",
    "group_week": "group_week",
    "recess": "recess",
    "external_activities": "external_activities",
}

# A day whose PDF cell is split between two colours carries both activities.
SPLIT_DAY_ACTIVITIES = {
    "committee_and_group": ("committee_week", "group_week"),
}

# Activity type to human-readable title.
#
# These titles are user-facing: they are read aloud in chat answers and are
# interpolated into proactive briefings. Each must be unambiguous on its own,
# because a reader only ever sees the title, never the activity_type key.
ACTIVITY_TITLES = {
    "plenary_session": "EP Plenary Session",
    "committee_week": "EP Committee Week",
    "group_week": "EP Political Group Week",
    "recess": "EP Recess",
    "external_activities": "EP Constituency Week (external parliamentary activities)",
}

# Activity type to description
ACTIVITY_DESCRIPTIONS = {
    "plenary_session": (
        "Plenary session of the European Parliament in Strasbourg. "
        "MEPs debate and vote on legislative proposals and resolutions."
    ),
    "committee_week": (
        "EP Committee Week: standing committees hold their regular meetings "
        "(AGRI, BUDG, ECON, EMPL, ENVI, IMCO, ITRE, JURI, LIBE, TRAN, etc.). "
        "Draft agendas and meeting documents are published on the EP committees "
        "latest documents page."
    ),
    "group_week": (
        "Political group week: EP political groups (EPP, S&D, Renew, "
        "Greens/EFA, ECR, The Left, PfE) hold internal meetings "
        "to prepare positions and coordinate strategy."
    ),
    "recess": None,
    "external_activities": (
        "EP constituency week (external parliamentary activities): neither the "
        "plenary nor the standing committees sit. MEPs work in their home "
        "countries and constituencies; delegations, fact-finding missions and "
        "inter-parliamentary meetings may take place. There is no committee "
        "agenda and no plenary agenda for this week."
    ),
}

# Source URL per activity type
ACTIVITY_SOURCE_URLS = {
    "plenary_session": "https://www.europarl.europa.eu/plenary/en/agendas.html",
    "committee_week": "https://www.europarl.europa.eu/committees/en/documents/latest-documents",
    "group_week": "https://www.europarl.europa.eu/politicalgroups/en",
    "recess": "https://www.europarl.europa.eu/plenary/en/agendas.html",
    "external_activities": "https://www.europarl.europa.eu/plenary/en/agendas.html",
}


# Plenary sitting days from the Parliament's own open data (16 Dec 2026, B029/O274). The hand-made
# calendar files put 32 of 2025's plenary days a week early (13-16 January instead of 20-23 January, and
# so on for eight sessions) and missed 33 sittings; 21 rows of 2026 sat a week early under an older id
# form, never removed once the file was corrected. The Parliament lists every sitting it has held or
# put on an agenda (data.europarl.europa.eu /meetings, PLENARY_SITTING, with its place), so for every
# day up to the last sitting it lists, the sittings decide which days are plenary days; the file only
# speaks for the weeks after that.
SITTINGS_URL = ("https://data.europarl.europa.eu/api/v2/meetings?year={year}"
                "&format=application%2Fld%2Bjson&offset=0&limit=500")
SITTINGS_PAGE = "https://www.europarl.europa.eu/plenary/en/agendas.html"
_PLACES = {"FRA_SXB": "Strasbourg", "BEL_BRU": "Brussels"}
_USER_AGENT = "Mozilla/5.0 (compatible; Brubru/1.0; +https://brubru.beresol.eu)"


def fetch_ep_sittings(year: int, timeout: int = 90) -> Optional[List[Dict[str, Any]]]:
    """The year's plenary sittings as the Parliament lists them: [{"date", "place"}], oldest first.

    [] when the Parliament serves none for the year yet (HTTP 204: its first agenda is not out).
    None when the list could not be read: the caller then changes nothing, rather than fall back on
    the hand-made file that put a year's plenary days on the wrong weeks."""
    import requests

    try:
        r = requests.get(SITTINGS_URL.format(year=year), timeout=timeout,
                         headers={"User-Agent": _USER_AGENT, "Accept": "application/ld+json"})
    except Exception as e:  # noqa: BLE001 - reported to the caller as None
        logger.error(f"[ERROR] EP sittings {year}: {type(e).__name__}: {e}")
        return None
    if r.status_code == 204:
        return []
    if r.status_code != 200:
        logger.error(f"[ERROR] EP sittings {year}: HTTP {r.status_code}")
        return None
    try:
        items = r.json()["data"]
    except Exception as e:  # noqa: BLE001
        logger.error(f"[ERROR] EP sittings {year}: not the expected JSON ({type(e).__name__})")
        return None
    return parse_ep_sittings(items, year)


def parse_ep_sittings(items: list, year: int) -> Optional[List[Dict[str, Any]]]:
    """The plenary sittings among /meetings items; None if a sitting's date cannot be read."""
    by_day: Dict[date, Optional[str]] = {}
    for item in items:
        if not str(item.get("had_activity_type", "")).endswith("/PLENARY_SITTING"):
            continue
        try:
            day = date.fromisoformat(str(item.get("activity_date", ""))[:10])
        except ValueError:
            logger.error(f"[ERROR] EP sittings {year}: unreadable date {item.get('activity_date')!r}")
            return None
        if day.year == year:
            by_day[day] = _PLACES.get(str(item.get("hasLocality", "")).rsplit("/", 1)[-1])
    return [{"date": d, "place": by_day[d]} for d in sorted(by_day)]


def _sitting_description(place: Optional[str]) -> str:
    where = {"Strasbourg": " in Strasbourg", "Brussels": " in Brussels (a short session)"}.get(place, "")
    return (f"Plenary sitting of the European Parliament{where}, as the Parliament lists it in its open data. "
            "MEPs debate and vote on legislative proposals and resolutions.")


def sitting_events(sittings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One plenary row per sitting day, numbered within its week (a Brussels session is Day 1 and 2)."""
    weeks: Dict[tuple, list] = {}
    for s in sittings:
        weeks.setdefault(s["date"].isocalendar()[:2], []).append(s)
    events = []
    for week in weeks.values():
        for n, s in enumerate(sorted(week, key=lambda x: x["date"]), 1):
            d = s["date"]
            events.append({
                "institution": "EP",
                "event_type": "plenary_session",
                "title": f"{ACTIVITY_TITLES['plenary_session']} (Day {n})",
                "description": _sitting_description(s["place"]),
                "start_date": d,
                "all_day": True,
                "status": "confirmed",
                "ep_activity_type": "plenary_session",
                "source": "ep_calendar_json",
                "external_id": f"ep_{d.year}_plenary_{d.isoformat()}",
                "source_url": SITTINGS_PAGE,
                "venue": s["place"],
            })
    return sorted(events, key=lambda e: e["start_date"])


def _parse_date_range(dates_str: str) -> tuple:
    """Parse 'YYYY-MM-DD to YYYY-MM-DD' into (start_date, end_date)."""
    parts = dates_str.split(" to ")
    start = datetime.strptime(parts[0].strip(), "%Y-%m-%d").date()
    end = datetime.strptime(parts[1].strip(), "%Y-%m-%d").date()
    return start, end


def _get_weekday_date(week_start: date, day_name: str) -> Optional[date]:
    """Get date for a specific day name within the week."""
    offset = DAY_OFFSETS.get(day_name)
    if offset is None:
        return None
    # week_start is Monday
    return week_start + timedelta(days=offset)


def load_ep_calendar(year: int, sittings: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """
    Load EP calendar for a given year and expand into individual events.

    For plenary sessions with session_days, creates individual day events.
    For other activity types, creates a single multi-day event per week.

    `sittings` (from fetch_ep_sittings): up to the last day they list, plenary days come from them
    and the file's plenary days are dropped; after it, the file's plenary weeks stand.

    Returns list of dicts ready for the sync service.
    """
    calendar_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        "knowledge_base", "calendars",
    )
    filepath = os.path.join(calendar_dir, f"ep_calendar_{year}.json")

    confirmed_until = max(s["date"] for s in sittings) if sittings else None

    def listed_span(d: date) -> bool:
        return confirmed_until is not None and d <= confirmed_until

    events = sitting_events(sittings) if sittings else []
    seen_external_ids = {e["external_id"] for e in events}

    if not os.path.exists(filepath):
        logger.warning(f"[WARN] EP calendar file not found: {filepath}")
        return events

    with open(filepath, "r") as f:
        data = json.load(f)

    def add_days(week_start: date, daily: Dict[str, str]) -> None:
        """One event per day and activity."""
        for day_name, day_value in daily.items():
            day_date = _get_weekday_date(week_start, day_name)
            if day_date is None:
                continue
            # A split day (the PDF cell is half committee pink, half group
            # blue) has BOTH committee and political group meetings: emit
            # one event for each (25 Sep 2026; Thursday 1 Oct 2026 was
            # labelled a group day while six committees met).
            for day_activity in SPLIT_DAY_ACTIVITIES.get(day_value, (day_value,)):
                if day_activity == "plenary_session" and listed_span(day_date):
                    continue
                # Identity is the date: the source JSON's week number is not stable.
                ext_id = f"ep_{day_date.year}_{day_date.isoformat()}_{day_activity}"
                if ext_id in seen_external_ids:
                    continue
                seen_external_ids.add(ext_id)
                events.append({
                    "institution": "EP",
                    "event_type": ACTIVITY_TYPE_MAP.get(day_activity, day_activity),
                    "title": ACTIVITY_TITLES.get(day_activity, f"EP {day_activity.replace('_', ' ').title()}"),
                    "description": ACTIVITY_DESCRIPTIONS.get(day_activity),
                    "start_date": day_date,
                    "all_day": True,
                    "status": "confirmed",
                    "ep_activity_type": day_activity,
                    "source": "ep_calendar_json",
                    "external_id": ext_id,
                    "source_url": ACTIVITY_SOURCE_URLS.get(
                        day_activity, "https://www.europarl.europa.eu/plenary/en/agendas.html"),
                })

    # Process special dates
    for key, special in data.get("special_dates", {}).items():
        ext_id = f"ep_{year}_special_{key}"
        if ext_id in seen_external_ids:
            continue
        seen_external_ids.add(ext_id)
        events.append({
            "institution": "EP",
            "event_type": "special_date",
            "title": special.get("description", key.replace("_", " ").title()),
            "start_date": datetime.strptime(special["date"], "%Y-%m-%d").date(),
            "all_day": True,
            "status": "confirmed",
            "source": "ep_calendar_json",
            "external_id": ext_id,
            "source_url": "https://www.europarl.europa.eu/plenary/en/home",
        })

    # Process months and weeks
    for month_name, month_data in data.get("months", {}).items():
        for week in month_data.get("weeks", []):
            week_num = week.get("week_number")
            activity = week.get("activity_type", "")
            dates_str = week.get("dates", "")

            if not dates_str or not activity:
                continue

            start_date, end_date = _parse_date_range(dates_str)
            event_type = ACTIVITY_TYPE_MAP.get(activity, activity)
            title = ACTIVITY_TITLES.get(activity, f"EP {activity.replace('_', ' ').title()}")

            # For plenary sessions with session_days, create per-day events
            session_days = week.get("session_days", [])
            if activity == "plenary_session" and session_days:
                for day_name in session_days:
                    day_date = _get_weekday_date(start_date, day_name)
                    if day_date is None or listed_span(day_date):
                        continue

                    # Identity is the DATE, not the upstream week label
                    # (calendar audit, 3 Sep 2026). This used to be
                    # f"ep_{year}_w{week_num}_plenary_{day_name.lower()}", and
                    # `week_num` comes from the source JSON rather than from the
                    # date. When the EP relabelled the September plenary week
                    # 37 -> 38 between the 21 July and 24 August runs, every day
                    # of that session got a NEW external_id, the
                    # uq_calendar_source_external_id index saw an unseen key,
                    # and My EU Calendar showed the plenary twice. 28 rows.
                    # A date is stable; a week label upstream is not.
                    ext_id = f"ep_{day_date.year}_plenary_{day_date.isoformat()}"
                    if ext_id in seen_external_ids:
                        continue
                    seen_external_ids.add(ext_id)

                    day_index = session_days.index(day_name) + 1
                    source_url = ACTIVITY_SOURCE_URLS.get(
                        activity, "https://www.europarl.europa.eu/plenary/en/agendas.html"
                    )
                    description = ACTIVITY_DESCRIPTIONS.get(activity)
                    events.append({
                        "institution": "EP",
                        "event_type": event_type,
                        "title": f"{title} (Day {day_index})",
                        "description": description,
                        "start_date": day_date,
                        "all_day": True,
                        "status": "confirmed",
                        "ep_activity_type": activity,
                        "source": "ep_calendar_json",
                        "external_id": ext_id,
                        "source_url": source_url,
                    })
                # The other days of a sitting week are committee or group days (29 December
                # 2026: they were dropped, so 25 and 26 January 2027 held nothing).
                add_days(start_date, {day: value for day, value in week.get("daily", {}).items()
                                      if value != "plenary_session" and day not in session_days})
            elif week.get("daily") and set(week["daily"].values()) != {activity}:
                # Mixed week: the days are not all the same activity (e.g.
                # 7-11 Sep 2026 is committee / group / group / committee).
                # Emit one event per day so anything answering "what is on
                # TODAY" gets the right answer instead of the week label.
                add_days(start_date, week["daily"])
            else:
                # Single multi-day event for the week
                # Date-derived: a whole-week event is identified by the week's
                # START DATE, never by the upstream week label.
                # The year of the DATE, not of the calendar file: the week of 29 Dec 2025 is in
                # both the 2025 and the 2026 calendars and was stored twice (16 Oct 2026).
                ext_id = f"ep_{start_date.year}_{start_date.isoformat()}_{activity}"
                if ext_id in seen_external_ids or (activity == "plenary_session" and listed_span(start_date)):
                    continue
                seen_external_ids.add(ext_id)

                # Skip weekends for non-recess: Mon-Fri only
                actual_end = end_date
                if activity != "recess":
                    actual_end = start_date + timedelta(days=4)  # Friday
                    if actual_end > end_date:
                        actual_end = end_date

                source_url = ACTIVITY_SOURCE_URLS.get(
                    activity, "https://www.europarl.europa.eu/plenary/en/agendas.html"
                )
                description = ACTIVITY_DESCRIPTIONS.get(activity)
                events.append({
                    "institution": "EP",
                    "event_type": event_type,
                    "title": title,
                    "description": description,
                    "start_date": start_date,
                    "end_date": actual_end,
                    "all_day": True,
                    "status": "confirmed",
                    "ep_activity_type": activity,
                    "source": "ep_calendar_json",
                    "external_id": ext_id,
                    "source_url": source_url,
                })

    logger.info(f"[OK] Loaded {len(events)} EP calendar events for {year}")
    return events
