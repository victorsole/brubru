#!/usr/bin/env python3.12
"""
Keep the links of the Commissioners' agenda entries (commission_calendar_urls).

The Commission's calendar pages carry no link per entry; its global RSS feed does,
for the latest items only, so an unread one is lost. The feed is read once a run
and each entry is stored under every Commissioner it names.
/api/v2/commission/commissioners/{name}/agenda reads the links from there.

Run:
    python3.12 backend/scripts/sync_commission_calendar_urls_all.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


async def main() -> int:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    from core.database import SessionLocal
    from services.api_clients import commissioner_agenda_client as agenda

    client = agenda.get_commissioner_agenda_client()
    feed = await client._get(agenda.RSS_FEED_URL)
    if not feed:
        print("[ERROR] the agenda feed did not answer; nothing stored")
        return 1
    db = SessionLocal()
    try:
        stored = client._persist_rss_to_db(feed, db)
    finally:
        db.close()
    if not stored:
        print("[ERROR] no agenda entry stored from the feed (unreadable, empty, or the write failed)")
        return 1
    print(f"[OK] agenda links: {stored} entries stored or seen again")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
