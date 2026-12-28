#!/usr/bin/env python3.12
"""The EU consolidated financial sanctions list behind /commission/financial-sanctions.

The ONE writer of economy_items (commission, financial_sanction). Why (27 Dec 2026): the reader of
the official FSF XML had never been scheduled; the table stood at 17 Aug 2026, 1,806 listed persons
and entities were missing and 45 delisted ones were still served as current (O317).

Source: the FSF XML 1.1 full list (data.europa.eu dataset
`consolidated-list-of-persons-groups-and-entities-subject-to-eu-financial-sanctions`, COM reuse).
It is the COMPLETE list, so a stored entry it no longer holds is marked removed (migration 360), under
the owner rule written there: only after a full read at or above the floor, at most 5% in a run, with a
backup of the rows marked. A failed or cut download writes nothing and exits 1.

    python3.12 scripts/sync_financial_sanctions.py            # dry run (default)
    python3.12 scripts/sync_financial_sanctions.py --apply
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers import commission_sanctions  # noqa: E402
from services.sync import register_writer as rw, stable_order  # noqa: E402

ITEM_TYPE = "financial_sanction"
FLOOR = 6_000        # the list held 8,009 entries on 16 Dec 2026
# Lines of the body whose entries the file lists in no fixed order: label -> separator.
ORDERLESS = {"Aliases": "; ", "Date/place of birth": "; ", "Identification": "; ", "Address": "; ",
             "Citizenship": ", "}


def run(apply: bool, mark: bool = True) -> int:
    try:
        items = commission_sanctions.ingest_financial_sanctions()
    except Exception as exc:  # noqa: BLE001 - any unread list is the same verdict
        print(f"[ERROR] the FSF list could not be read ({type(exc).__name__}: {exc}); nothing written")
        return 1
    conn = rw.connect()           # opened after the download: an idle session is dropped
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
    conn = rw.connect()
    rw.write(conn, "commission", ITEM_TYPE, result, mark=marking)
    conn.close()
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
