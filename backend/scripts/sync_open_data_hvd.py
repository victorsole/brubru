#!/usr/bin/env python3.12
"""data.europa.eu: every catalogue, and every High-Value Dataset, into open_data_*.

Why (27 Dec 2026): both tables came from one keyword sweep on 5 June. Catalogue rows had a title
made from their id and no country or count; the portal lists 30,605 High-Value Datasets, which
/open-data/high-value-datasets held a sample of. The other 1.9 million datasets stay a sample:
this job does not mirror the portal.

Weekly (api/cron.py), catalogue by catalogue in plain pages: /scroll answers from the portal's
cache (the same page again and again), and one query reaches 10,000 rows at most, so a larger
catalogue is read from both ends. A row is rewritten only when the record differs. Only after
a listing as long as the portal's own count: a held one it lacks is looked up one by one and
marked removed_at when the portal answers 404 (never deleted; over 5% missing marks nothing).

    python3.12 scripts/sync_open_data_hvd.py                        # dry run: catalogues + one page
    python3.12 scripts/sync_open_data_hvd.py --apply
    python3.12 scripts/sync_open_data_hvd.py --walk                 # dry run of the whole listing
"""
from __future__ import annotations

import argparse
import html
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402
from psycopg2.extras import Json, execute_values  # noqa: E402

from services.scrapers import open_data_ingest as oi  # noqa: E402
from services.sync import register_writer as rw  # noqa: E402

UA = {"Accept": "application/json", "User-Agent": "Brubru/1.0 (+https://brubru.beresol.eu)"}
MAX_REMOVED_SHARE = 0.05
LIMIT = 1000
WINDOW = 10_000        # the portal answers nothing past this many rows of one query
SORTS = ("modified+desc, id+asc", "modified+asc, id+desc", "id+asc", "id+desc")
FIELDS = "id,title.en,description.en,publisher,catalog.id,country,categories,keywords,distributions,modified,issued,is_hvd"
DATASET_COLS = ("dataset_id", "title", "description", "publisher", "catalogue", "country", "country_code",
                "themes", "keywords", "formats", "is_hvd", "distributions", "public_url", "issued",
                "modified", "source_url", "body_txt", "body_html")


class Unanswered(Exception):
    pass


def _get(path: str, params: dict) -> dict:
    for attempt in range(3):
        try:
            r = requests.get(f"{oi.BASE}/{path}", params=params, headers=UA, timeout=180)
            r.raise_for_status()
            body = r.json()
            return body.get("result", body)
        except (requests.RequestException, ValueError) as exc:
            if attempt == 2:
                raise Unanswered(f"data.europa.eu did not answer /{path}: {exc}") from exc
            time.sleep(10 * (attempt + 1))


def catalogue_row(rec: dict) -> dict:
    cid = rec["id"]
    title = oi._pick(rec.get("title")) or cid
    about = oi._pick(rec.get("description")) or ""
    country = (rec.get("country") or {}).get("label")
    count = int(rec["count"]) if str(rec.get("count") or "").isdigit() else None
    url = oi.CATALOGUE_PAGE.format(id=cid)
    facts = [("Country", country), ("Datasets", count)]
    text = "\n".join([title, about] + [f"{k}: {v}" for k, v in facts if v is not None] + [f"URL: {url}"])
    body = "".join(f"<p><strong>{k}:</strong> {html.escape(str(v))}</p>" for k, v in facts if v is not None)
    return {"catalogue_id": cid, "title": title[:1000], "country": country, "dataset_count": count,
            "public_url": url, "body_txt": text,
            "body_html": f"<article><h2>{html.escape(title)}</h2><p>{html.escape(about)}</p>{body}"
                         f'<p><a href="{html.escape(url)}">Browse catalogue</a></p></article>'}


def read_catalogues() -> list:
    got = _get("search", {"filters": "catalogue", "limit": 1000})
    rows = [catalogue_row(r) for r in got.get("results") or [] if r.get("id")]
    if not rows or len(rows) < got.get("count", 0):
        raise Unanswered(f"the catalogue list holds {len(rows)} of {got.get('count')}")
    return rows


def dataset_pages():
    """(total, records) per page of the High-Value Datasets. A catalogue still short of its own
    count is read again in the next order: the other end, then by id."""
    got = _get("search", {"filters": "dataset", "limit": 0, "facets": '{"is_hvd":["true"]}'})
    total = got.get("count", 0)
    parts = next((f["items"] for f in got.get("facets", []) if f.get("id") == "catalog"), [])
    for part in parts:
        facets = json.dumps({"is_hvd": ["true"], "catalog": [part["id"]]})
        seen: set = set()
        for sort in SORTS:
            for page in range(WINDOW // LIMIT):
                time.sleep(1.0)
                records = _get("search", {"filters": "dataset", "limit": LIMIT, "page": page, "facets": facets,
                                          "sort": sort, "includes": FIELDS}).get("results") or []
                if records:
                    seen.update(r.get("id") for r in records)
                    yield total, records
                if len(records) < LIMIT:
                    break
            if len(seen) >= part["count"]:
                break


def rows_of(records: list) -> list:
    out = {}
    for rec in records:
        row = oi.normalise(rec)
        if row and row["is_hvd"]:        # the filter is checked, not trusted
            out[row["dataset_id"]] = row
    return list(out.values())


def store(table: str, key: str, cols: tuple, rows: list) -> int:
    """Insert, or rewrite a row whose content differs (or that was marked removed and is listed
    again); returns how many were written."""
    if not rows:
        return 0
    values = [tuple(Json(r[c]) if c == "distributions" else r.get(c) for c in cols) for r in rows]
    others = [c for c in cols if c != key]
    sql = (f"INSERT INTO {table} (id, {', '.join(cols)}) VALUES %s "
           f"ON CONFLICT ({key}) DO UPDATE SET {', '.join(f'{c} = EXCLUDED.{c}' for c in others)}, "
           f"fetched_at = now(), removed_at = NULL WHERE {table}.removed_at IS NOT NULL OR "
           f"({', '.join(f'{table}.{c}' for c in others)}) IS DISTINCT FROM "
           f"({', '.join(f'EXCLUDED.{c}' for c in others)}) RETURNING 1")
    conn = rw.connect()
    with conn.cursor() as cur:
        written = execute_values(cur, sql, values, template=f"(gen_random_uuid(), {', '.join(['%s'] * len(cols))})",
                                 page_size=200, fetch=True)
    conn.commit()
    conn.close()
    return len(written)


def read_state() -> tuple[bool, set, set]:
    """(migration 382 applied, held live High-Value Dataset ids, held live catalogue ids)."""
    conn = rw.connect()
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM information_schema.columns WHERE column_name = 'removed_at' "
                    "AND table_name IN ('open_data_datasets', 'open_data_catalogues')")
        if cur.fetchone()[0] < 2:
            conn.close()
            return False, set(), set()
        cur.execute("SELECT dataset_id FROM open_data_datasets WHERE is_hvd AND removed_at IS NULL")
        datasets = {r[0] for r in cur.fetchall()}
        cur.execute("SELECT catalogue_id FROM open_data_catalogues WHERE removed_at IS NULL")
        catalogues = {r[0] for r in cur.fetchall()}
    conn.close()
    return True, datasets, catalogues


def mark(table: str, key: str, ids: list, assignment: str = "removed_at = now()") -> None:
    if not ids:
        return
    conn = rw.connect()
    with conn.cursor() as cur:
        cur.execute(f"UPDATE {table} SET {assignment}, fetched_at = now() WHERE {key} = ANY(%s)", (ids,))
    conn.commit()
    conn.close()


def lookup(dataset_id: str) -> str:
    """"gone" (404), "not_hvd", "hvd", or "unknown" when the portal does not say."""
    try:
        r = requests.get(f"{oi.BASE}/datasets/{dataset_id}", headers=UA, timeout=60)
        if r.status_code == 404:
            return "gone"
        r.raise_for_status()
        return "hvd" if r.json()["result"].get("is_hvd") else "not_hvd"
    except (requests.RequestException, ValueError, KeyError):
        return "unknown"


def too_many(missing: set, held: set) -> bool:
    return bool(held) and len(missing) > MAX_REMOVED_SHARE * len(held)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    ap.add_argument("--walk", action="store_true", help="dry run reads the whole listing, not one page")
    args = ap.parse_args(argv)
    held, held_catalogues = set(), set()
    if args.apply:
        migrated, held, held_catalogues = read_state()
        if not migrated:
            print("[ERROR] migration 382 is not applied; nothing written")
            return 1
    total, written, seen, why = 0, 0, set(), []
    try:
        catalogues = read_catalogues()
        print(f"[INFO] catalogues: {len(catalogues)}")
        if args.apply:
            n = store("open_data_catalogues", "catalogue_id",
                      ("catalogue_id", "title", "country", "dataset_count", "public_url", "body_txt", "body_html"),
                      catalogues)
            print(f"[APPLIED] catalogues written: {n}")
            gone = held_catalogues - {c["catalogue_id"] for c in catalogues}
            if too_many(gone, held_catalogues):
                why.append(f"{len(gone)} held catalogues not listed, over 5%: none marked removed")
            else:
                mark("open_data_catalogues", "catalogue_id", sorted(gone))
        for total, records in dataset_pages():
            rows = rows_of(records)
            if args.apply:
                written += store("open_data_datasets", "dataset_id", DATASET_COLS,
                                 [r for r in rows if r["dataset_id"] not in seen])
            seen.update(r["dataset_id"] for r in rows)
            if not args.apply and not args.walk:
                print(f"  {len(rows)} High-Value Datasets on page one; first: {rows[0]['title'][:80]}")
                print(f"[DRY-RUN] portal lists {total} High-Value Datasets; nothing written")
                return 0
    except Unanswered as exc:
        print(f"[ERROR] {exc}; {written} datasets written before it")
        return 1
    print(f"[{'APPLIED' if args.apply else 'DRY-RUN'}] High-Value Datasets listed {total}, "
          f"distinct {len(seen)}, written {written}")
    if not seen:
        print("[ERROR] no High-Value Dataset read")
        return 1
    missing = held - seen
    if len(seen) < total:
        why.append(f"{len(seen)} of {total} High-Value Datasets read: none marked removed")
    elif too_many(missing, held):
        why.append(f"{len(missing)} held datasets not listed, over 5%: none marked removed")
    elif missing:
        answers = {}
        for dataset_id in sorted(missing):
            answers[dataset_id] = lookup(dataset_id)
            time.sleep(1.0)
        gone = [i for i, a in answers.items() if a == "gone"]
        mark("open_data_datasets", "dataset_id", gone)
        mark("open_data_datasets", "dataset_id", [i for i, a in answers.items() if a == "not_hvd"], "is_hvd = false")
        unknown = sum(a == "unknown" for a in answers.values())
        print(f"[APPLIED] not listed {len(missing)}: marked removed {len(gone)}, "
              f"no longer High-Value {sum(a == 'not_hvd' for a in answers.values())}, unanswered {unknown}")
        if unknown:
            why.append(f"{unknown} unlisted datasets could not be looked up")
    if why:
        print("[SYNC_STATUS] degraded: " + "; ".join(why))
    return 0


if __name__ == "__main__":
    sys.exit(main())
