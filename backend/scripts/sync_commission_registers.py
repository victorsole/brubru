#!/usr/bin/env python3.12
"""
The expert groups register and the comitology committees register.

The ONE writer of economy_items (commission, expert_group | comitology_committee) since 27 Dec 2026.

  python3.12 scripts/sync_commission_registers.py --register comitology             # dry run (default)
  python3.12 scripts/sync_commission_registers.py --register expert_groups --apply

Every run reads the whole list. Full records are read for a limited number a run: first the new items,
then those whose status changed, then those never read in full, then one slice of the rest in turn.
A stored item the list no longer holds is marked removed (migration 360) only when its own record
is gone too, and never more than 5% in a run. Closed and abolished items stay, with that status.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.commission_registers import REGISTERS  # noqa: E402
from services.scrapers.economy_common import Item, SourceBlocked  # noqa: E402
from services.sync import register_writer as rw  # noqa: E402

MAX_RECORD_FAILURES = 0.10


def queue(register, listing: dict, held: dict, today: date, budget: int) -> list:
    """The keys whose full record this run reads, most urgent first."""
    new, turned, unread, turn = [], [], [], []
    for key, row in sorted(listing.items()):
        stored = held.get(register.url(key))
        if stored is None:
            new.append(key)
            continue
        was = register.status_in(stored["summary"])
        if was and not (row.get("status") or "").startswith(was):
            turned.append(key)
        elif stored["source_kind"] != register.detail_kind:
            unread.append(key)
        elif int("".join(c for c in key if c.isdigit()) or 0) % register.rotation == register.slice_now(today):
            turn.append(key)
    return (new + turned + unread + turn)[:budget]


def build(register, listing: dict, held: dict, chosen: list) -> tuple[list, int]:
    """(one item per listed key, records that could not be read)."""
    chosen, failures, items = set(chosen), 0, []
    for key, row in listing.items():
        stored, record = held.get(register.url(key)), None
        if key in chosen:
            try:
                record = register.record(key)
                if record is None:
                    failures += 1
            except SourceBlocked:
                raise
            except Exception as exc:  # noqa: BLE001 - one record must not end the run
                failures += 1
                print(f"[WARN] record {key}: {type(exc).__name__}: {exc}", flush=True)
        if record is not None:
            items.append(register.from_record(key, row, record))
            continue
        was = register.status_in(stored["summary"]) if stored else None
        if was and not (row.get("status") or "").startswith(was):
            # Its status changed and its record was not read: leave the row as it is, or the
            # summary would contradict the body.
            items.append(Item(body_code="commission", item_type=register.item_type, title=stored["title"],
                              public_url=stored["public_url"], summary=stored["summary"], guid=key))
            continue
        items.append(register.from_list(key, row, is_new=stored is None))
    return items, failures


def confirm_gone(register, missing: list) -> tuple[list, list]:
    """(rows whose own record is gone, rows the source still serves)."""
    gone, served = [], []
    for row in missing:
        url = row["public_url"]
        key = url.split("groupID=")[-1] if "groupID=" in url else url.rstrip("/").split("/")[-2]
        (served if register.record(key) is not None else gone).append(row)
    return gone, served


def run(name: str, apply: bool, budget: int | None = None, mark: bool = True, today: date | None = None) -> int:
    register = REGISTERS[name]()
    listing = register.listing()
    conn = rw.connect()
    held, has_removed = rw.read_held(conn, "commission", register.item_type)
    chosen = queue(register, listing, held, today or date.today(), register.budget if budget is None else budget)
    conn.close()                                # reading records takes minutes: an idle session is dropped
    items, failures = build(register, listing, held, chosen)
    result = rw.plan(items, held)
    live = sum(1 for r in held.values() if r["removed_at"] is None)
    stop, no_mark = rw.refusal(result, live, register.floor)
    print(f"[INFO] {register.item_type}: {len(chosen):,} full records asked, {failures:,} not read")
    if not stop and chosen and failures > MAX_RECORD_FAILURES * len(chosen):
        stop = f"{failures:,} of {len(chosen):,} records could not be read"
    if not stop and not no_mark and result["missing"]:
        result["missing"], served = confirm_gone(register, result["missing"])
        if served:
            print(f"[WARN] {len(served):,} stored item(s) are not listed but their record still answers: "
                  f"left as they are: {[r['public_url'] for r in served][:5]}")
    rw.report(register.item_type, held, result)
    if stop:
        print(f"[ERROR] {register.item_type}: {stop}; nothing written")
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
        rw.backup(result["missing"], register.item_type)
    conn = rw.connect()
    rw.write(conn, "commission", register.item_type, result, mark=marking)
    print(f"[{'ERROR' if no_mark else 'OK'}] {register.item_type}: written{'; ' + no_mark if no_mark else ''}")
    return 1 if no_mark else 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--register", required=True, choices=sorted(REGISTERS))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    p.add_argument("--full", dest="records", type=int, help="full records to read this run (default: the register's own)")
    p.add_argument("--no-mark", dest="mark", action="store_false", help="write, but mark nothing removed")
    a = p.parse_args()
    return run(a.register, a.apply, a.records, a.mark)


if __name__ == "__main__":
    sys.exit(main())
