#!/usr/bin/env python3
"""The reference catalogues whose source lists every item (ODP reform round 3).

    python3 scripts/sync_reference_catalogues.py --type tariff_code             # dry run: writes nothing
    python3 scripts/sync_reference_catalogues.py --type tariff_code --apply

tariff_code (Combined Nomenclature, EU Vocabularies), agri_data_series (the agri-food data API's own
specification), cap_beneficiary_portal (the Commission's page of national CAP portals) and
geographical_indication (EUIPO GIView's union registers,
in one answer) are read in full, so a stored row its source no longer lists is marked removed_at (migration 360, the
owner rule: at most 5%, never deleted). The first three left sync_economy, which
never marked anything, so a dropped CN code or a moved national portal stayed served as current.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers import (commission_agridata, commission_cap_beneficiaries, commission_taric,  # noqa: E402
                               economy_euipo)
from services.sync import register_writer as rw  # noqa: E402

# type -> (body, reader, floor under which nothing is written). Held on 28 Dec 2026: 12,680 / 116 / 28 / 4,119.
CATALOGUES = {
    "tariff_code": ("commission", commission_taric.ingest_taric_tariffs, 10_000),
    "agri_data_series": ("commission", commission_agridata.ingest_agridata_catalogue, 90),
    "cap_beneficiary_portal": ("commission", commission_cap_beneficiaries.ingest_cap_beneficiaries, 25),
    "geographical_indication": ("euipo", economy_euipo.ingest_euipo_giview, 3_900),
}


def run(item_type: str, apply: bool) -> int:
    body, reader, floor = CATALOGUES[item_type]
    try:
        items = reader()
    except Exception as exc:  # noqa: BLE001 - any unread list is the same verdict
        print(f"[ERROR] {item_type} could not be read ({type(exc).__name__}: {exc}); nothing written")
        return 1
    conn = rw.connect()
    held, has_removed = rw.read_held(conn, body, item_type)
    # An older edition than the one held (the new year's list did not answer) would mark every new code.
    edition = max((i.document_date for i in items if i.document_date), default=None)
    newest = max((r["document_date"] for r in held.values() if r["document_date"]), default=None)
    # Not for the GI register: there the date is each entry's own, and the newest may be withdrawn.
    if item_type != "geographical_indication" and edition and newest and edition.date() < newest.date():
        print(f"[ERROR] {item_type}: the source read is of {edition.date()}, older than the {newest.date()} "
              "held; nothing written")
        return 1
    result = rw.plan(items, held)
    live = sum(1 for r in held.values() if r["removed_at"] is None)
    stop, no_mark = rw.refusal(result, live, floor)
    rw.report(item_type, held, result)
    if stop:
        print(f"[ERROR] {item_type}: {stop}; nothing written")
        return 1
    if not apply:
        print(f"[OK] dry run: nothing written{'' if has_removed else ' (migration 360 is not applied)'}"
              f"{'; ' + no_mark if no_mark else ''}")
        return 0
    if not has_removed:
        print("[ERROR] migration 360 (economy_items.removed_at) is not applied; nothing written")
        return 1
    if result["missing"] and not no_mark:
        rw.backup(result["missing"], item_type)
    rw.write(conn, body, item_type, result, mark=not no_mark)
    print(f"[{'ERROR' if no_mark else 'OK'}] {item_type}: written{'; ' + no_mark if no_mark else ''}")
    return 1 if no_mark else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--type", required=True, choices=sorted(CATALOGUES))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    return run(a.type, a.apply)


if __name__ == "__main__":
    sys.exit(main())
