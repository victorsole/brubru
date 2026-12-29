#!/usr/bin/env python3.12
"""
Fail when the calendar files the sync needs are not filed (B213, 29 December 2026).

No ep_calendar_2027.json or council_meetings_2027.json existed, so eu_calendar_events had no
European Parliament sitting after 17 December 2026 and nothing said so. From 1 November the NEXT
year's two files must be there; before that, this year's. A Council file that covers only the first
half of its year (the Presidency's agenda comes half a year at a time) fails from 1 July.

Runs in the weekly tier (api/cron.py), where a non-zero exit is recorded as a failed job. It is
deliberately not a test that reads today's date: a red test run on main stops production deploys.

    python3.12 scripts/check_next_year_calendars.py [--today YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import sys
from typing import List

CALENDAR_DIR = pathlib.Path(__file__).resolve().parents[1] / "knowledge_base" / "calendars"


def problems(today: dt.date, calendar_dir: pathlib.Path = CALENDAR_DIR) -> List[str]:
    year = today.year + 1 if today.month >= 11 else today.year
    found: List[str] = []
    for name, key in ((f"ep_calendar_{year}.json", "months"), (f"council_meetings_{year}.json", "meetings")):
        path = calendar_dir / name
        if not path.exists():
            found.append(f"{name} is not filed")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            found.append(f"{name} is not readable JSON ({exc})")
            continue
        if not data.get(key):
            found.append(f"{name} has no {key}")
        covered = data.get("council_covered_to")
        if covered and year == today.year and today >= dt.date(year, 7, 1) and covered < f"{year}-07-01":
            found.append(f"{name} covers Council meetings only to {covered}")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--today", type=dt.date.fromisoformat, default=None)
    args = parser.parse_args()
    found = problems(args.today or dt.date.today())
    if found:
        print(f"[ERROR] Calendar files missing or incomplete: {'; '.join(found)}")
        return 1
    print("[OK] The calendar files needed now are filed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
