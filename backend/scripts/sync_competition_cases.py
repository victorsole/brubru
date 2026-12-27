#!/usr/bin/env python3.12
"""
State aid and Digital Markets Act cases from DG COMP's open-data JSON files.

The ONE writer of economy_items (commission, state_aid_case | dma_case). It replaces the browser
harvest of the case portals' search API (27 Dec 2026).

  python3.12 scripts/sync_competition_cases.py --type dma_case              # dry run (default)
  python3.12 scripts/sync_competition_cases.py --type state_aid_case --apply

Rows are keyed by public_url, so ids stay. The file is authoritative: a shorter body replaces a
longer one, and a row that would not change is not written. A stored date that means the same day
as the source's (the old local-midnight form, 22:00 or 23:00 UTC the day before) is left as it is:
repairing stored dates is a separate decision.

A case the file no longer carries gets removed_at (migration 360), only when the file is complete
(at or above the register's floor) and at most 5% of the rows would be marked; otherwise nothing is
marked and the run fails. State aid marks only with --mark (see REGISTERS); DMA marks by default.
"""
from __future__ import annotations

import argparse
import os
import resource
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.commission_competition_cases import REGISTERS, case_item, iter_cases  # noqa: E402
from services.sync import register_writer as rw  # noqa: E402

LARGEST_FILE = 800_000_000        # assumed when the server states no length (state aid: 720 MB on 27 Dec 2026)


class NoRoom(IOError):
    pass


def check_room(folder: str, expected: int) -> None:
    """The file is written to disk before it is read: ask for twice its size first."""
    free = shutil.disk_usage(folder).free
    if free < 2 * expected:
        raise NoRoom(f"{free:,} bytes free in {folder}, {2 * expected:,} needed for a {expected:,} byte file")


def download(url: str, folder: str) -> tuple[str, str]:
    path = os.path.join(folder, "cases.json")
    with requests.get(url, stream=True, timeout=(30, 300)) as r:
        r.raise_for_status()
        expected, got = int(r.headers.get("Content-Length") or 0), 0
        check_room(folder, expected or LARGEST_FILE)
        with open(path, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                got += len(chunk)
        if expected and got != expected:
            raise IOError(f"got {got:,} of {expected:,} bytes")
        print(f"[INFO] {url}: {got:,} bytes, Last-Modified {r.headers.get('Last-Modified')}", flush=True)
    return path, r.headers.get("Last-Modified") or ""


def run(item_type: str, apply: bool, source_file: str | None = None, mark: bool | None = None) -> int:
    register = REGISTERS[item_type]
    mark = register["mark"] if mark is None else mark
    with tempfile.TemporaryDirectory(prefix="comp_cases_") as folder:
        try:
            path = source_file or download(register["url"], folder)[0]
        except NoRoom as exc:
            print(f"[ERROR] {item_type}: {exc}; nothing written")
            return 1
        now = datetime.now(timezone.utc)
        conn = rw.connect()                       # after the download: an idle session would be dropped
        held, has_removed = rw.read_held(conn, "commission", item_type)
        result = rw.plan((case_item(k, v, item_type, now) for k, v in iter_cases(path)), held)
    live = sum(1 for r in held.values() if r["removed_at"] is None)
    stop, no_mark = rw.refusal(result, live, register["floor"])
    rw.report(item_type, held, result)
    if stop:
        print(f"[ERROR] {item_type}: {stop}; nothing written")
        return 1
    held_back = "" if mark or not result["missing"] else "; marking is off: the missing rows stay unmarked"
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // (1024 * 1024 if sys.platform == "darwin" else 1024)
    print(f"[INFO] peak memory {peak:,} MB")
    if not apply:
        print(f"[OK] dry run: nothing written{'' if has_removed else ' (migration 360 is not applied)'}"
              f"{'; ' + no_mark if no_mark else ''}{held_back}")
        return 0
    if not has_removed:
        print("[ERROR] migration 360 (economy_items.removed_at) is not applied; nothing written")
        return 1
    marking = mark and not no_mark
    if result["missing"] and marking:
        rw.backup(result["missing"], item_type)
    rw.write(conn, "commission", item_type, result, mark=marking)
    print(f"[{'ERROR' if no_mark else 'OK'}] {item_type}: written{'; ' + no_mark if no_mark else ''}{held_back}")
    return 1 if no_mark else 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--type", required=True, choices=sorted(REGISTERS))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    p.add_argument("--file", help="read this copy of the case file instead of downloading it")
    marks = p.add_mutually_exclusive_group()
    marks.add_argument("--mark", dest="mark", action="store_true", default=None, help="mark absent cases removed")
    marks.add_argument("--no-mark", dest="mark", action="store_false", help="write, but mark nothing removed")
    a = p.parse_args()
    return run(a.type, a.apply, a.file, a.mark)


if __name__ == "__main__":
    sys.exit(main())
