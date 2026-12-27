"""
The write path of a register whose source lists EVERY item: one writer per (body_code, item_type)
of economy_items (27 Dec 2026).

Rows are keyed by public_url, so ids stay. The source is authoritative: a shorter text replaces a
longer one, and a row that would not change is not written. An item carrying no body or no date
keeps the stored one. A stored date that differs from the source's is replaced, the old local-midnight
form included (27 Dec 2026: repaired in the first run, and the row shows as changed). Rows the source no longer
lists get removed_at (migration 360) under the owner rule written in that migration; only for the
(body, type) pairs a caller lists in full, and never a row another job writes (OTHER_OWNERS).
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile

import psycopg2
from psycopg2.extras import execute_values

MAX_REMOVED_SHARE = 0.05
BATCH = 500
# Rows another job writes under a (body, type) this module may also write: they are never in this
# job's listing, so their absence says nothing and they are never marked removed (MEP declarations).
OTHER_OWNERS = ("ep_od_dci", "ep_dpi_pdf")


def connect():
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def read_held(conn, body_code: str, item_type: str) -> tuple[dict, bool]:
    """(public_url -> stored row, whether removed_at exists)."""
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' "
                    "AND table_name = 'economy_items' AND column_name = 'removed_at'")
        has_removed = cur.fetchone() is not None
        cur.execute("SELECT id, public_url, title, summary, md5(coalesce(body_txt, '')), document_date, "
                    f"{'removed_at' if has_removed else 'NULL'}, source_kind FROM economy_items "
                    "WHERE body_code = %s AND item_type = %s", (body_code, item_type))
        held = {r[1]: {"id": r[0], "public_url": r[1], "title": r[2], "summary": r[3], "body_md5": r[4],
                       "document_date": r[5], "removed_at": r[6], "source_kind": r[7] if len(r) > 7 else None}
                for r in cur.fetchall()}
    conn.rollback()
    return held, has_removed


def plan(items, held: dict) -> dict:
    """Sort the source's items against the stored rows."""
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
        date_moves = it.document_date is not None and row["document_date"] != it.document_date
        differs = {"title": row["title"] != it.title, "summary": (row["summary"] or "") != (it.summary or ""),
                   "body": it.body_txt is not None and row["body_md5"] != hashlib.md5(it.body_txt.encode()).hexdigest(),
                   "date": date_moves}
        if not any(differs.values()):
            unchanged += 1
            continue
        for name, moved in differs.items():
            reasons[name] += moved
        changed.append((row["id"], it, it.document_date if date_moves else row["document_date"]))
    missing = [row for url, row in held.items() if url not in seen and row.get("removed_at") is None
               and row.get("source_kind") not in OTHER_OWNERS]
    return {"source": len(seen), "new": new, "changed": changed, "unchanged": unchanged, "back": back,
            "missing": missing, "reasons": reasons}


def refusal(result: dict, held_live: int, floor: int) -> tuple[str | None, str | None]:
    """(why nothing at all is written, why nothing is marked removed)."""
    if result["source"] < floor:
        return f"the source holds {result['source']:,} items, under the floor of {floor:,}", None
    if held_live and len(result["missing"]) > MAX_REMOVED_SHARE * held_live:
        return None, (f"{len(result['missing']):,} of {held_live:,} stored items are not in the source, "
                      f"over {MAX_REMOVED_SHARE:.0%}: none marked removed")
    return None, None


def write(conn, body_code: str, item_type: str, result: dict, mark: bool) -> None:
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
                UPDATE economy_items e SET title = v.title, summary = v.summary,
                       body_txt = COALESCE(v.body_txt, e.body_txt), body_html = COALESCE(v.body_html, e.body_html),
                       document_date = v.document_date::timestamptz,
                       source_kind = COALESCE(v.source_kind, e.source_kind), guid = v.guid, fetched_at = now()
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
            INSERT INTO economy_feed_reads (body_code, item_type, items_read) VALUES (%s, %s, %s)
            ON CONFLICT (body_code, item_type) DO UPDATE
               SET scraped_at = now(), items_read = EXCLUDED.items_read, last_updated = now()""",
            (body_code, item_type, result["source"]))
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


def report(item_type: str, held: dict, result: dict) -> None:
    print(f"[INFO] {item_type}: source {result['source']:,}, stored {len(held):,}, new {len(result['new']):,}, "
          f"changed {len(result['changed']):,} (by field {result['reasons']}), unchanged {result['unchanged']:,}, "
          f"to mark removed {len(result['missing']):,}, reappeared {len(result['back']):,}")
    for name, urls in (("new", [it.public_url for it in result["new"]]),
                       ("changed", [it.public_url for _, it, _ in result["changed"]]),
                       ("missing", [r["public_url"] for r in result["missing"]])):
        print(f"[INFO] {name} sample: {sorted(urls)[-5:]}")
