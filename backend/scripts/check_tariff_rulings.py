#!/usr/bin/env python3.12
"""
Count check of the binding tariff rulings: the references in the EBTI file against the stored ones.
Read-only. The writer stays scripts/sync_economy.py (commission, tariff_ruling).

  python3.12 scripts/check_tariff_rulings.py
  python3.12 scripts/check_tariff_rulings.py --file EBTI_Full.zip

Exit 1 when the file cannot be read, or more than 1% of its references are not stored.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.commission_tariff_rulings import ingest_tariff_rulings  # noqa: E402
from services.sync import register_writer as rw  # noqa: E402

MAX_UNHELD = 0.01


def run(source_zip: str | None = None) -> int:
    try:
        items = ingest_tariff_rulings(source_zip=source_zip)
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] {type(exc).__name__}: {exc}")
        return 1
    conn = rw.connect()
    with conn.cursor() as cur:
        cur.execute("SELECT public_url FROM economy_items WHERE body_code = 'commission' AND item_type = 'tariff_ruling'")
        held = {r[0] for r in cur.fetchall()}
    conn.rollback()
    new = sorted(it.guid for it in items if it.public_url not in held)
    gone = len(held - {it.public_url for it in items})
    print(f"[INFO] file {len(items):,}, stored {len(held):,}, not stored {len(new):,} (sample {new[-5:]}), "
          f"stored but not in these files {gone:,}")
    if len(new) > MAX_UNHELD * len(items):
        print(f"[ERROR] more than {MAX_UNHELD:.0%} of the file's rulings are not stored")
        return 1
    print("[OK] nothing written")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--file", help="read this copy of the EBTI zip instead of downloading it")
    return run(p.parse_args().file)


if __name__ == "__main__":
    sys.exit(main())
