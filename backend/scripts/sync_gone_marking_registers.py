#!/usr/bin/env python3
"""Registers whose source lists every item and drops some: one writer each (A3, ODP reform round 3).

    python3 scripts/sync_gone_marking_registers.py --type ema_paediatric_plan           # dry run
    python3 scripts/sync_gone_marking_registers.py --type ema_paediatric_plan --apply
    ... --apply --confirm-removed 295     # mark that exact number, over the 5% limit (Victor's go)

EMA paediatric investigation plans and post-authorisation procedures (EMA's own register files) and
the EBA credit institution register. sync_economy only ever added and changed rows, so what a
source dropped stayed served as current. A dropped row is marked removed_at (migration 360), never
deleted. Over 5% of the stored rows nothing is marked unless the exact number is confirmed.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers import economy_eba, economy_ema  # noqa: E402
from services.scrapers.economy_common import SourceBlocked, brussels_day  # noqa: E402
from services.sync import register_writer as rw  # noqa: E402

# type -> (body, item_type, reader, floor under which nothing is written).
# Read on 28 Dec 2026: 3,457 plans, 166 procedures; 4,462 institutions on 22 Dec.
REGISTERS = {
    "ema_paediatric_plan": ("ema", "paediatric_plan",
                            economy_ema.EMA_DATASET_INGESTORS["paediatric_plan"], 3_000),
    "ema_post_authorisation": ("ema", "post_authorisation",
                               economy_ema.EMA_DATASET_INGESTORS["post_authorisation"], 120),
    "eba_credit_institution": ("eba", "credit_institution",
                               economy_eba.ingest_eba_credit_institutions, 3_800),
}


def run(name: str, apply: bool, confirm_removed: int | None = None) -> int:
    body, item_type, reader, floor = REGISTERS[name]
    try:
        items = reader()
    except SourceBlocked as exc:
        print(f"[SYNC_STATUS] degraded: {name} blocked by the site ({exc}); nothing written")
        return 0
    except Exception as exc:  # noqa: BLE001 - any unread list is the same verdict
        print(f"[ERROR] {name} could not be read ({type(exc).__name__}: {exc}); nothing written")
        return 1
    for it in items:
        it.document_date = brussels_day(it.document_date)
    conn = rw.connect()
    if not apply:
        conn.set_session(readonly=True)
    held, has_removed = rw.read_held(conn, body, item_type)
    result = rw.plan(items, held)
    live = sum(1 for r in held.values() if r["removed_at"] is None)
    stop, no_mark = rw.refusal(result, live, floor)
    rw.report(name, held, result)
    if stop:
        print(f"[ERROR] {name}: {stop}; nothing written")
        return 1
    missing = len(result["missing"])
    if no_mark and confirm_removed is not None:
        if confirm_removed != missing:
            print(f"[ERROR] {name}: {missing:,} rows are missing, not the {confirm_removed:,} confirmed; "
                  "nothing written")
            return 1
        no_mark = None
    if not apply:
        print(f"[OK] dry run: nothing written{'; ' + no_mark if no_mark else ''}")
        return 0
    if not has_removed:
        print("[ERROR] migration 360 (economy_items.removed_at) is not applied; nothing written")
        return 1
    if missing and not no_mark:
        rw.backup(result["missing"], name)
    rw.write(conn, body, item_type, result, mark=not no_mark)
    if no_mark:
        # Waiting for a named go is a state to show, not a failed job: the rows are read and written.
        print(f"[SYNC_STATUS] degraded: {name}: {no_mark}")
    print(f"[OK] {name}: written")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--type", required=True, choices=sorted(REGISTERS))
    p.add_argument("--confirm-removed", type=int, default=None)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    return run(a.type, a.apply, a.confirm_removed)


if __name__ == "__main__":
    sys.exit(main())
