#!/usr/bin/env python3.12
"""
Completeness check of the RASFF notifications against the Commission's iRASFF API (Read-only).

The RASFF Window stays the writer; iRASFF is the only independent official list (data.europa.eu,
dataset restored_rasff, CC BY 4.0). It answered HTTP 500 to every query on 27 Dec 2026, so when it
does not answer the run says "check not run" and is recorded as degraded: never as nothing missing.

  python3.12 scripts/check_rasff_irasff.py [--days 60]

Exit 1 when it answers and more than 1% of its notifications are not stored.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402

from services.sync import register_writer as rw  # noqa: E402

API = "https://api.datalake.sante.service.ec.europa.eu/rasff/irasff-general-info-view"
MAX_UNHELD = 0.01


def rows_of(payload) -> list:
    if isinstance(payload, dict):
        payload = next((v for v in payload.values() if isinstance(v, list)), [])
    return [r for r in payload or [] if isinstance(r, dict)]


def not_run(why: str) -> int:
    print(f"[SYNC_STATUS] degraded: check not run: {why}")
    return 0


def run(days: int = 60, today: date | None = None) -> int:
    today = today or date.today()
    params = {"format": "json", "api-version": "v1.1",
              "NOTIF_DATE_FROM": f"{today - timedelta(days=days)}T00:00:00Z",
              "NOTIF_DATE_TO": f"{today}T00:00:00Z"}
    try:
        r = requests.get(API, params=params, timeout=90)
        if r.status_code != 200:
            return not_run(f"iRASFF answered HTTP {r.status_code}")
        ids = {str(x["NOTIF_ID"]).split(".")[0] for x in rows_of(r.json()) if x.get("NOTIF_ID")}
    except (requests.RequestException, ValueError) as exc:
        return not_run(f"iRASFF could not be read ({type(exc).__name__})")
    if not ids:
        return not_run("iRASFF answered without a NOTIF_ID in any row")
    conn = rw.connect()
    with conn.cursor() as cur:
        cur.execute("SELECT guid FROM economy_items WHERE body_code = 'commission' "
                    "AND item_type = 'rasff_notification' AND guid = ANY(%s)", (sorted(ids),))
        held = {row[0] for row in cur.fetchall()}
    conn.rollback()
    missing = sorted(ids - held)
    print(f"[INFO] last {days} days: iRASFF {len(ids):,}, stored {len(held):,}, not stored {len(missing):,} "
          f"(sample {missing[:5]})")
    if len(missing) > MAX_UNHELD * len(ids):
        print(f"[ERROR] more than {MAX_UNHELD:.0%} of iRASFF's notifications are not stored")
        return 1
    print("[OK] nothing written")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--days", type=int, default=60)
    return run(p.parse_args().days)


if __name__ == "__main__":
    sys.exit(main())
