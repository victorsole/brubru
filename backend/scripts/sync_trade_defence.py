#!/usr/bin/env python3.12
"""The trade defence cases behind /commission/trade-defence, from DG TRADE's TRON system.

The ONE writer of economy_items (commission, trade_defence_case). Why (27 Dec 2026): the reader of
TRON's case list was never scheduled; the table stood at 24 Sep 2026 with 357 cases against 369 at
the source, and every measure status was frozen.

TRON returns the COMPLETE case list, so a stored case it no longer holds is marked removed
(migration 360) under the owner rule written there. A failed read writes nothing and exits 1.

    python3.12 scripts/sync_trade_defence.py            # dry run (default)
    python3.12 scripts/sync_trade_defence.py --apply
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers import commission_trade_defence  # noqa: E402
from services.sync import register_writer as rw, stable_order  # noqa: E402

ITEM_TYPE = "trade_defence_case"
FLOOR = 300          # TRON held 369 cases on 27 Dec 2026
ORDERLESS = {"Case reference": ", ", "Countries concerned": ", "}


def run(apply: bool, mark: bool = True) -> int:
    try:
        items = commission_trade_defence.ingest_trade_defence()
    except Exception as exc:  # noqa: BLE001 - any unread list is the same verdict
        print(f"[ERROR] TRON could not be read ({type(exc).__name__}: {exc}); nothing written")
        return 1
    conn = rw.connect()
    held, has_removed = rw.read_held(conn, "commission", ITEM_TYPE)
    stable_order.keep_stored_order(items, conn, "commission", ITEM_TYPE, ORDERLESS)
    result = rw.plan(items, held)
    live = sum(1 for r in held.values() if r["removed_at"] is None)
    stop, no_mark = rw.refusal(result, live, FLOOR)
    rw.report(ITEM_TYPE, held, result)
    if stop:
        print(f"[ERROR] {ITEM_TYPE}: {stop}; nothing written")
        return 1
    if not apply:
        print(f"[OK] dry run: nothing written{'' if has_removed else ' (migration 360 is not applied)'}"
              f"{'; ' + no_mark if no_mark else ''}")
        return 0
    if not has_removed:
        print("[ERROR] migration 360 (economy_items.removed_at) is not applied; nothing written")
        return 1
    marking = mark and not no_mark
    if result["missing"] and marking:
        rw.backup(result["missing"], ITEM_TYPE)
    rw.write(conn, "commission", ITEM_TYPE, result, mark=marking)
    print(f"[{'ERROR' if no_mark else 'OK'}] {ITEM_TYPE}: written{'; ' + no_mark if no_mark else ''}")
    return 1 if no_mark else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-mark", dest="mark", action="store_false", help="write, but mark nothing removed")
    a = p.parse_args(argv)
    return run(a.apply, a.mark)


if __name__ == "__main__":
    sys.exit(main())
