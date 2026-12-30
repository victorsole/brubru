"""Add to /api/v2/eeas/tenders the EEAS procedures its rule lists and `economy_items` does not yet hold:
the closed Funding & Tenders portal procedures, the EEAS's own TED notices (services/scrapers/eeas_ted.py),
and the name-only notices of 2019 to 2023 listed by number in data/eeas_name_only_ted_notices.json, which
the `tenders` table does not hold and TED is asked for by number.

Only new rows are written, through the economy sync's own writer; no stored row is changed. The EEAS
website is not read. TED's search API is asked, one request a second. Dry by default; a second dry run
after --apply must show 0 new.

    python3.12 -m backend.scripts.load_eeas_own_procedures
    python3.12 -m backend.scripts.load_eeas_own_procedures --apply --backup DIR
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import pathlib
import sys
from collections import Counter
from datetime import datetime, timezone

_REPO_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
for _path in (_REPO_ROOT, f"{_REPO_ROOT}/backend", f"{_REPO_ROOT}/backend/scripts"):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402
from services.scrapers import eeas_ted  # noqa: E402
from services.scrapers.economy_common import take_partial_reads, take_refusals  # noqa: E402

_NAMED = pathlib.Path(__file__).resolve().parents[1] / "data" / "eeas_name_only_ted_notices.json"

_STORED = text("""SELECT public_url, tender_reference, row_to_json(economy_items)::text FROM economy_items
                   WHERE body_code = 'eeas' AND item_type = 'tender' ORDER BY id""")


def stored_rows() -> list[tuple]:
    db = SessionLocal()
    try:
        return [tuple(r) for r in db.execute(_STORED)]
    finally:
        db.close()


def as_held(stored, items) -> list[tuple]:
    """(title, date, address and text) of the stored rows and of the items about to be written."""
    rows = [json.loads(r[2]) for r in stored]
    return ([(r.get("title"), (r.get("document_date") or "")[:10] or None,
              f"{r.get('public_url')} {r.get('body_html') or ''} {r.get('body_txt') or ''}") for r in rows]
            + [(i.title, i.document_date, f"{i.public_url} {i.body_txt or ''}") for i in items])


def new_items(items, stored) -> list:
    """The items no stored row has the address of. A reference another row holds is dropped from the new
    item: the writer would otherwise move that row to the new item's address."""
    urls, references = {r[0] for r in stored}, {r[1] for r in stored if r[1]}
    new = list({i.public_url: i for i in items if i.public_url not in urls}.values())
    for item in new:
        if (item.extras or {}).get("tender_reference") in references:
            item.extras["tender_reference"] = None
    return new


def write(items) -> int:
    """Through the sync's writer, without recording a read of the EEAS's feed (its website was not read)."""
    import sync_economy

    sync_economy.INGESTORS[("eeas", "tender")] = lambda **_: items
    sync_economy._record_feed_reads = lambda db, rows: None
    db = sync_economy.ChunkedDb(autocommit=False)
    n = sync_economy._run_one(db, "eeas", "tender", fetch_bodies=False, legal_limit=0)
    if sync_economy._FAILED:
        raise RuntimeError("; ".join(sync_economy._FAILED))
    return n


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write; without it nothing is written")
    parser.add_argument("--backup", type=pathlib.Path, help="folder for the stored EEAS tender rows; needed to write")
    parser.add_argument("--show", type=int, default=0, help="print this many new name-only rows in full")
    args = parser.parse_args(argv)
    if args.apply and not args.backup:
        parser.error("--apply needs --backup DIR")
    history = eeas_ted.portal_history([])
    items = history + eeas_ted.ted_tenders(history)[0]
    faults = take_partial_reads() + take_refusals()
    if faults:
        print(f"[ERROR] TED was not read in full, nothing written: {'; '.join(faults)}")
        return 1
    stored = stored_rows()
    other = new_items(items, stored)
    numbers = json.loads(_NAMED.read_text())
    named, left = eeas_ted.named_items(numbers, as_held(stored, other))
    if left["not_answered"]:
        print(f"[ERROR] TED did not answer for {len(left['not_answered'])} notices, nothing written: "
              f"{' '.join(left['not_answered'])}")
        return 1
    print(f"[INFO] name-only notices: {len(numbers)} listed, {len(named)} to add; left out: "
          + ", ".join(f"{k} {len(v)}" for k, v in left.items()))
    for number, title, twin in left["same_title"]:
        print(f"[INFO] same title, not added: {number} {title!r} = {twin!r}")
    for item in named[:args.show]:
        print(json.dumps({**vars(item)}, default=str, ensure_ascii=False, indent=1))
    items = items + named
    new = other + new_items(named, stored)
    print(f"[INFO] {len(items)} items by the rule {dict(Counter(i.source_kind for i in items))}; "
          f"{len(stored)} EEAS tender rows stored; {len(new)} new {dict(Counter(i.source_kind for i in new))}, "
          f"status {dict(Counter((i.extras or {}).get('status') for i in new))}")
    for label, line in (("TED, name only", eeas_ted._BY_NAME), ("portal, no TED notice", eeas_ted._BY_PORTAL),
                        ("portal, name only on TED", eeas_ted._BY_PORTAL_NAME),
                        ("joint", "Joint procurement:")):
        print(f"[INFO] new and {label}: {sum(line in (i.body_txt or '') for i in new)}")
    for item in new:
        print(f"[INFO] {item.source_kind} {item.document_date and item.document_date.date()} {item.guid} "
              f"{item.title[:80]}")
    if not args.apply:
        print("[OK] dry run: nothing written")
        return 0
    if not new:
        print("[OK] nothing to write")
        return 0
    args.backup.mkdir(parents=True, exist_ok=True)
    path = args.backup / f"eeas_tender_rows_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.jsonl.gz"
    with gzip.open(path, "wt", encoding="utf-8") as out:
        out.writelines(row[2] + "\n" for row in stored)
    with gzip.open(path, "rt", encoding="utf-8") as back:
        if sum(1 for line in back if json.loads(line)) != len(stored):
            raise RuntimeError("the backup does not read back; nothing written")
    print(f"[INFO] {len(stored)} stored rows in {path}, sha256 {hashlib.sha256(path.read_bytes()).hexdigest()}")
    print(f"[OK] {write(new)} rows written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
