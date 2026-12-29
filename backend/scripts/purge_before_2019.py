#!/usr/bin/env python3.12
"""Remove the rows services/retention.py no longer keeps: dated before 2019 (committee papers: before
2024) and no longer live.

Default is a dry run: one count per rule. A row is deleted only in the same run that wrote it to the
export file (--export DIR, gzip JSON lines, one file per table and run), in chunks by primary key
with a pause, so the live API keeps answering. `--apply` without `--export` is for the daily tier:
it refuses any table where more than --max-rows rows match, because by then the bulk is gone and a
large count means a rule or a writer changed.

Usage (from backend/):
    python3.12 scripts/purge_before_2019.py                         # counts only
    python3.12 scripts/purge_before_2019.py --export DIR --apply    # export, then delete what was exported
    python3.12 scripts/purge_before_2019.py --apply --max-rows 5000 # daily tier
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND.parent / ".env")

import psycopg2  # noqa: E402
import psycopg2.extras  # noqa: E402

from ingest_funding_sedia import get_env  # noqa: E402
from services.retention import RULES  # noqa: E402
from services.sql_untracked import untracked  # noqa: E402

psycopg2.extras.register_uuid()   # uuid keys go back to the server as uuid, not text

CHUNK = 500
PAUSE = 0.3


def chunks(ids: list, size: int = CHUNK):
    for i in range(0, len(ids), size):
        yield ids[i:i + size]


def refused(matching: int, max_rows: int | None) -> bool:
    """A run without an export deletes small numbers only. Pure: unit-tested."""
    return max_rows is not None and matching > max_rows


def _ids(conn, rule) -> list:
    with conn.cursor() as cur:
        cur.execute(f"SELECT {rule.pk} FROM {rule.table} WHERE {rule.where} ORDER BY {rule.pk}")
        ids = [r[0] for r in cur.fetchall()]
    conn.commit()
    return ids


def _export(conn, rule, ids: list, folder: Path, stamp: str) -> Path:
    path = folder / f"{rule.table}_{stamp}.jsonl.gz"
    written = 0
    with gzip.open(path, "wt", encoding="utf-8") as out:
        for part in chunks(ids):
            with conn.cursor() as cur:
                untracked(cur)
                cur.execute(f"SELECT row_to_json(t)::text FROM {rule.table} t WHERE t.{rule.pk} = ANY(%s)", (part,))
                for (line,) in cur.fetchall():
                    out.write(line + "\n")
                    written += 1
            conn.commit()
    if written != len(ids):
        raise RuntimeError(f"{rule.table}: {len(ids)} rows matched, {written} exported; nothing deleted")
    with gzip.open(path, "rt", encoding="utf-8") as back:      # the file reads back, line for line
        if sum(1 for line in back if json.loads(line)) != written:
            raise RuntimeError(f"{rule.table}: the export file does not read back; nothing deleted")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    print(f"[INFO] {rule.table}: {written} row(s) exported to {path}, sha256 {digest}", flush=True)
    return path


def _delete(conn, rule, ids: list) -> int:
    gone = 0
    for part in chunks(ids):
        with conn.cursor() as cur:
            untracked(cur)
            # the rule is checked again at delete time: a row that became live in between stays
            cur.execute(f"DELETE FROM {rule.table} WHERE {rule.pk} = ANY(%s) AND ({rule.where})", (part,))
            gone += cur.rowcount
        conn.commit()
        time.sleep(PAUSE)
    return gone


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--export", type=Path, help="folder for the export files; required for a large delete")
    ap.add_argument("--max-rows", type=int, default=None, help="without --export: refuse a table matching more")
    ap.add_argument("--only", action="append", help="table name; repeatable")
    a = ap.parse_args(argv)
    if a.apply and not a.export and a.max_rows is None:
        ap.error("--apply needs --export DIR, or --max-rows N for the small daily run")
    if a.export:
        a.export.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    conn = psycopg2.connect(get_env("DATABASE_URL"), connect_timeout=15)
    total = held = 0
    notes = []
    try:
        for rule in RULES:
            if a.only and rule.table not in a.only:
                continue
            ids = _ids(conn, rule)
            line = f"[INFO] {rule.table}: {len(ids)} row(s), {rule.why}"
            if not ids or not a.apply:
                print(line, flush=True)
                total += len(ids)
                continue
            if not a.export and refused(len(ids), a.max_rows):
                held += 1
                notes.append(f"{rule.table} {len(ids)} rows over the limit of {a.max_rows}")
                print(line + " -> NOT deleted (over the limit, no export)", flush=True)
                continue
            where = f", exported to {_export(conn, rule, ids, a.export, stamp).name}" if a.export else ""
            gone = _delete(conn, rule, ids)
            total += gone
            print(f"{line} -> {gone} deleted{where}", flush=True)
        print(f"[OK] {'deleted' if a.apply else 'would delete'} {total} row(s)", flush=True)
        if held:
            print(f"[SYNC_STATUS] degraded: {'; '.join(notes)}", flush=True)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
