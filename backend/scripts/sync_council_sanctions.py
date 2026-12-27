#!/usr/bin/env python3.12
"""
EU sanctions regimes from the EU Sanctions Map.

The ONE writer of economy_items (council, sanctions_regime) since 27 Dec 2026.

  python3.12 scripts/sync_council_sanctions.py              # dry run (default)
  python3.12 scripts/sync_council_sanctions.py --apply

The Map's list is the whole set (55 on 27 Dec 2026): a stored regime it no longer lists is marked
removed (migration 360), at most 5% in a run; under 40 regimes nothing is written and the run fails.
Dates are the Brussels day; a stored date that means the same day is left as it is.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.council_sanctions import ingest_council_sanctions  # noqa: E402
from services.sync import register_writer as rw  # noqa: E402

FLOOR = 40


def run(apply: bool, mark: bool = True) -> int:
    try:
        items = ingest_council_sanctions()
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] the Sanctions Map could not be read: {type(exc).__name__}: {exc}")
        return 1
    conn = rw.connect()
    held, has_removed = rw.read_held(conn, "council", "sanctions_regime")
    result = rw.plan(items, held)
    live = sum(1 for r in held.values() if r["removed_at"] is None)
    stop, no_mark = rw.refusal(result, live, FLOOR)
    rw.report("sanctions_regime", held, result)
    if stop:
        print(f"[ERROR] sanctions_regime: {stop}; nothing written")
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
        rw.backup(result["missing"], "sanctions_regime")
    rw.write(conn, "council", "sanctions_regime", result, mark=marking)
    print(f"[{'ERROR' if no_mark else 'OK'}] sanctions_regime: written{'; ' + no_mark if no_mark else ''}")
    return 1 if no_mark else 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-mark", dest="mark", action="store_false", help="write, but mark nothing removed")
    a = p.parse_args()
    return run(a.apply, a.mark)


if __name__ == "__main__":
    sys.exit(main())
