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
import hashlib
import json
import os
import resource
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2
import requests
from psycopg2.extras import execute_values

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers.commission_competition_cases import REGISTERS, case_item, iter_cases  # noqa: E402

BRUSSELS = ZoneInfo("Europe/Brussels")
MAX_REMOVED_SHARE = 0.05
BATCH = 500
LARGEST_FILE = 800_000_000        # assumed when the server states no length (state aid: 720 MB on 27 Dec 2026)


def same_day(stored: datetime, source: datetime) -> bool:
    return source.date() in (stored.astimezone(timezone.utc).date(), stored.astimezone(BRUSSELS).date())


def plan(items, held: dict) -> dict:
    """Sort the file's cases against the stored rows. `held`: public_url -> dict of one row."""
    new, changed, unchanged, back, seen = [], [], 0, [], set()
    reasons = {"title": 0, "summary": 0, "body": 0, "date": 0}
    for it in items:
        seen.add(it.public_url)
        row = held.get(it.public_url)
        if row is None:
            new.append(it)
            continue
        if row.get("removed_at") is not None:
            back.append(row["id"])
        date_moves = it.document_date is not None and (
            row["document_date"] is None or not same_day(row["document_date"], it.document_date))
        differs = {"title": row["title"] != it.title, "summary": (row["summary"] or "") != it.summary,
                   "body": row["body_md5"] != hashlib.md5(it.body_txt.encode()).hexdigest(), "date": date_moves}
        if not any(differs.values()):
            unchanged += 1
            continue
        for name, moved in differs.items():
            reasons[name] += moved
        changed.append((row["id"], it, it.document_date if date_moves else row["document_date"]))
    missing = [row for url, row in held.items() if url not in seen and row.get("removed_at") is None]
    return {"source": len(seen), "new": new, "changed": changed, "unchanged": unchanged, "back": back,
            "missing": missing, "reasons": reasons}


def refusal(result: dict, held_live: int, floor: int) -> tuple[str | None, str | None]:
    """(why nothing at all is written, why nothing is marked removed)."""
    if result["source"] < floor:
        return f"the file holds {result['source']:,} cases, under the floor of {floor:,}", None
    if held_live and len(result["missing"]) > MAX_REMOVED_SHARE * held_live:
        return None, (f"{len(result['missing']):,} of {held_live:,} stored cases are not in the file, "
                      f"over {MAX_REMOVED_SHARE:.0%}: none marked removed")
    return None, None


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


def _connect():
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def read_held(conn, item_type: str) -> tuple[dict, bool]:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' "
                    "AND table_name = 'economy_items' AND column_name = 'removed_at'")
        has_removed = cur.fetchone() is not None
        cur.execute("SELECT id, public_url, title, summary, md5(coalesce(body_txt, '')), document_date, "
                    f"{'removed_at' if has_removed else 'NULL'} FROM economy_items "
                    "WHERE body_code = 'commission' AND item_type = %s", (item_type,))
        held = {r[1]: {"id": r[0], "public_url": r[1], "title": r[2], "summary": r[3], "body_md5": r[4],
                       "document_date": r[5], "removed_at": r[6]} for r in cur.fetchall()}
    conn.rollback()
    return held, has_removed


def write(conn, item_type: str, result: dict, mark: bool) -> None:
    with conn.cursor() as cur:
        for start in range(0, len(result["new"]), BATCH):
            execute_values(cur, """
                INSERT INTO economy_items (body_code, item_type, title, summary, public_url, body_txt, body_html,
                                           document_date, creation_date, source_kind, guid)
                VALUES %s ON CONFLICT (body_code, item_type, public_url) DO NOTHING""",
                [(it.body_code, it.item_type, it.title, it.summary, it.public_url, it.body_txt, it.body_html,
                  it.document_date, it.creation_date, it.source_kind, it.guid)
                 for it in result["new"][start:start + BATCH]])
            conn.commit()
        for start in range(0, len(result["changed"]), BATCH):
            execute_values(cur, """
                UPDATE economy_items e SET title = v.title, summary = v.summary, body_txt = v.body_txt,
                       body_html = v.body_html, document_date = v.document_date::timestamptz,
                       source_kind = v.source_kind, guid = v.guid, fetched_at = now()
                  FROM (VALUES %s) AS v(id, title, summary, body_txt, body_html, document_date, source_kind, guid)
                 WHERE e.id = v.id""",
                [(i, it.title, it.summary, it.body_txt, it.body_html, when, it.source_kind, it.guid)
                 for i, it, when in result["changed"][start:start + BATCH]])
            conn.commit()
        if result["back"]:
            cur.execute("UPDATE economy_items SET removed_at = NULL WHERE id = ANY(%s)", (result["back"],))
        if mark and result["missing"]:
            cur.execute("UPDATE economy_items SET removed_at = now() WHERE id = ANY(%s) AND removed_at IS NULL",
                        ([row["id"] for row in result["missing"]],))
        cur.execute("""
            INSERT INTO economy_feed_reads (body_code, item_type, items_read) VALUES ('commission', %s, %s)
            ON CONFLICT (body_code, item_type) DO UPDATE
               SET scraped_at = now(), items_read = EXCLUDED.items_read, last_updated = now()""",
            (item_type, result["source"]))
    conn.commit()


def backup(rows: list, item_type: str) -> str:
    """The rows about to be marked, to a file and to the log (the log outlives a container's disk)."""
    lines = json.dumps([{"id": r["id"], "public_url": r["public_url"], "title": r["title"]} for r in rows],
                       ensure_ascii=False)
    fd, path = tempfile.mkstemp(prefix=f"removed_{item_type}_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(lines)
    print(f"[INFO] backup of the rows to be marked removed ({path}): {lines}")
    return path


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
        conn = _connect()                       # after the download: an idle session would be dropped
        held, has_removed = read_held(conn, item_type)
        result = plan((case_item(k, v, item_type, now) for k, v in iter_cases(path)), held)
    live = sum(1 for r in held.values() if r["removed_at"] is None)
    stop, no_mark = refusal(result, live, register["floor"])
    print(f"[INFO] {item_type}: source {result['source']:,}, stored {len(held):,}, new {len(result['new']):,}, "
          f"changed {len(result['changed']):,} (by field {result['reasons']}), unchanged {result['unchanged']:,}, "
          f"to mark removed {len(result['missing']):,}, reappeared {len(result['back']):,}")
    for name, urls in (("new", [it.public_url for it in result["new"]]),
                       ("changed", [it.public_url for _, it, _ in result["changed"]]),
                       ("missing", [r["public_url"] for r in result["missing"]])):
        print(f"[INFO] {name} sample: {sorted(urls)[-5:]}")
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
        backup(result["missing"], item_type)
    write(conn, item_type, result, mark=marking)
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
