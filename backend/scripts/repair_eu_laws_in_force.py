#!/usr/bin/env python3.12
"""
List, and with --apply write, every eu_laws.in_force value the current rule changes (B194).

The same rule and writer as the daily job (refresh_eu_laws_in_force.py); this run shows each flip first, in both
directions, and keeps a backup. Rows where the column is empty are fills and are counted apart. Reads all laws from
Cellar, about 10 minutes.

    python3.12 -m scripts.repair_eu_laws_in_force [--apply]
"""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND.parent / ".env")

from sqlalchemy import text  # noqa: E402

from scripts import refresh_eu_laws_in_force as daily  # noqa: E402
from scripts.leg_export_metadata import Budget, CellarDown, cellar_facts  # noqa: E402

SessionLocal = daily.SessionLocal   # one connection per transaction, none while Cellar is read
ROUNDS = 6
BACKUPS = Path.home() / ".brubru_tools" / "backups"


def read_rows():
    db = SessionLocal()
    try:
        return db.execute(text(daily.ROWS)).fetchall()
    finally:
        db.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="List or write the in_force flips.")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    rows = read_rows()   # no session open while Cellar is read
    budget = Budget(3600, pace=daily.PACE_SECONDS, pause=daily.PAUSE_SECONDS)
    try:
        facts = cellar_facts([r[1] for r in rows], groups=("dossier",), budget=budget, log=lambda m: None)
        retried = 0
        # A batch Cellar timed out on, and a law it returned no row for, are asked again: on 29 Dec 2026 acts it
        # held answered "no row" in one run and in full minutes later.
        for _ in range(ROUNDS):
            again = [r[1] for r in rows if not (facts.get(r[1]) or {}).get("seen")]
            if not again:
                break
            retried += len(again)
            facts.update(cellar_facts(again, groups=("dossier",), budget=budget, log=lambda m: None))
    except CellarDown as e:
        print(f"[ERROR] Cellar: {e}. Nothing written; run again. {budget.report()}", file=sys.stderr)
        return 1
    unread = [r[1] for r in rows if r[1] not in facts]
    unknown = [r[1] for r in rows if r[1] in facts and not facts[r[1]].get("seen")]
    print(f"[INFO] asked again: {retried}; still unanswered: {len(unread)} {unread[:10]}; "
          f"still no row at Cellar (kept as stored): {len(unknown)} {unknown[:40]}")
    seen = sum(1 for r in rows if (facts.get(r[1]) or {}).get("seen"))
    print(f"[INFO] {len(rows)} laws read, Cellar returned {seen}")
    if seen < daily.MIN_ANSWERED * len(rows):
        print("[ERROR] Cellar returned too few laws. Nothing written; run again.", file=sys.stderr)
        return 1
    news = daily.values(rows, facts)
    entry = {r[1]: r[3] for r in rows}
    changes = [n for n in news if n[2] is not None and n[3] != n[2]]
    fills = [n for n in news if n[2] is None]
    for label, want in (("false -> true", True), ("true -> false", False)):
        flips = [n for n in changes if n[3] is want]
        by_date = sum(1 for n in flips if n[3] != n[4])
        print(f"[INFO] {label}: {len(flips)} ({by_date} by the dates against the Publications Office flag, "
              f"{len(flips) - by_date} as the flag says)")
        for _, celex, *_ in flips[:10]:
            f = facts[celex]
            print(f"SAMPLE {label} {celex} entry_into_force={[str(d) for d in entry[celex] or []]} "
                  f"end_of_validity={f.get('end_validity')} flag={f.get('in_force')}")
    print(f"[INFO] empty -> set: {len(fills)} (true {sum(1 for n in fills if n[3])})")
    if not a.apply:
        print("[DONE] dry run: nothing written")
        return 0
    BACKUPS.mkdir(parents=True, exist_ok=True)
    path = BACKUPS / f"eu_laws_in_force_before_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.csv"
    with path.open("w", newline="") as fh:
        out = csv.writer(fh)
        out.writerow(["id", "celex", "in_force_before", "in_force_after"])
        out.writerows(n[:4] for n in changes + fills)
    print(f"[INFO] backup: {path}")
    db = SessionLocal()
    try:
        changed = daily.write(db, [(n[0], n[3]) for n in changes], keep_signal=False)
        filled = daily.write(db, [(n[0], n[3]) for n in fills], keep_signal=True)
    finally:
        db.close()
    print(f"[DONE] APPLIED: {changed} changed, {filled} filled")
    return 0


if __name__ == "__main__":
    sys.exit(main())
