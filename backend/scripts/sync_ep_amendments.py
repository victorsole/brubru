#!/usr/bin/env python3.12
"""The daily EP amendment sync as its own process (started by services/schedulers/amendment_sync_scheduler).

The work and its sync_runs row are `_daily_amendment_sync`'s; this only gives it a process.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.schedulers.amendment_sync_scheduler import _daily_amendment_sync  # noqa: E402


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    asyncio.run(_daily_amendment_sync())
    return 0


if __name__ == "__main__":
    sys.exit(main())
