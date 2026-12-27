#!/usr/bin/env python3.12
"""data.europa.eu: every catalogue, and every High-Value Dataset, into open_data_*.

Why (27 Dec 2026): both tables came from one keyword sweep on 5 June. Catalogue rows had a title
made from their id and no country or count; the portal lists 30,605 High-Value Datasets, which
/open-data/high-value-datasets held a sample of. The other 1.9 million datasets stay a sample:
this job does not mirror the portal.

A full walk is about 155 requests, so it runs on Sundays (--on-weekday 6). A row is rewritten
only when the portal's record differs. Nothing is removed.

    python3.12 scripts/sync_open_data_hvd.py                        # dry run: catalogues + one page
    python3.12 scripts/sync_open_data_hvd.py --apply --on-weekday 6
"""
from __future__ import annotations

import argparse
import html
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402
from psycopg2.extras import Json, execute_values  # noqa: E402

from services.scrapers import open_data_ingest as oi  # noqa: E402
from services.sync import register_writer as rw  # noqa: E402

UA = {"Accept": "application/json", "User-Agent": "Brubru/1.0 (+https://brubru.beresol.eu)"}
FIELDS = "id,title.en,description.en,publisher,catalog.id,country,categories,keywords,distributions,modified,issued,is_hvd"
PAGE = 200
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
    """(total, records) per page of the High-Value Datasets."""
    got = _get("search", {"filters": "dataset", "limit": PAGE, "facets": '{"is_hvd":["true"]}',
                          "scroll": "true", "sort": "modified+desc, id+asc", "includes": FIELDS})
    total, scroll = got.get("count", 0), got.get("scrollId")
    while got.get("results"):
        yield total, got["results"]
        time.sleep(1.0)
        got = _get("scroll", {"scrollId": scroll})
        scroll = got.get("scrollId") or scroll


def rows_of(records: list) -> list:
    out = {}
    for rec in records:
        row = oi.normalise(rec)
        if row and row["is_hvd"]:        # the filter is checked, not trusted
            out[row["dataset_id"]] = row
    return list(out.values())


def store(table: str, key: str, cols: tuple, rows: list) -> int:
    """Insert, or rewrite a row whose content differs; returns how many were written."""
    if not rows:
        return 0
    values = [tuple(Json(r[c]) if c == "distributions" else r.get(c) for c in cols) for r in rows]
    others = [c for c in cols if c != key]
    sql = (f"INSERT INTO {table} (id, {', '.join(cols)}) VALUES %s "
           f"ON CONFLICT ({key}) DO UPDATE SET {', '.join(f'{c} = EXCLUDED.{c}' for c in others)}, "
           f"fetched_at = now() WHERE ({', '.join(f'{table}.{c}' for c in others)}) IS DISTINCT FROM "
           f"({', '.join(f'EXCLUDED.{c}' for c in others)}) RETURNING 1")
    conn = rw.connect()
    with conn.cursor() as cur:
        written = execute_values(cur, sql, values, template=f"(gen_random_uuid(), {', '.join(['%s'] * len(cols))})",
                                 page_size=200, fetch=True)
    conn.commit()
    conn.close()
    return len(written)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    ap.add_argument("--on-weekday", type=int, help="run only on this UTC weekday (0 = Monday)")
    args = ap.parse_args(argv)
    if args.on_weekday is not None and datetime.now(timezone.utc).weekday() != args.on_weekday:
        print("[OK] not the day of the weekly walk; nothing to do")
        return 0
    total, read, written, seen = 0, 0, 0, set()
    try:
        catalogues = read_catalogues()
        print(f"[INFO] catalogues: {len(catalogues)}")
        if args.apply:
            n = store("open_data_catalogues", "catalogue_id",
                      ("catalogue_id", "title", "country", "dataset_count", "public_url", "body_txt", "body_html"),
                      catalogues)
            print(f"[APPLIED] catalogues written: {n}")
        for total, records in dataset_pages():
            rows = rows_of(records)
            read += len(records)
            seen.update(r["dataset_id"] for r in rows)
            if args.apply:
                written += store("open_data_datasets", "dataset_id", DATASET_COLS, rows)
                continue
            print(f"  {len(rows)} High-Value Datasets on page one; first: {rows[0]['title'][:80]}")
            print(f"[DRY-RUN] portal lists {total} High-Value Datasets; nothing written")
            return 0
    except Unanswered as exc:
        print(f"[ERROR] {exc}; {written} datasets written before it")
        return 1
    print(f"[APPLIED] High-Value Datasets listed {total}, read {read}, distinct {len(seen)}, written {written}")
    if not seen:
        print("[ERROR] no High-Value Dataset read")
        return 1
    if len(seen) < total * 0.98:
        print(f"[SYNC_STATUS] degraded: {len(seen)} of {total} High-Value Datasets read")
    return 0


if __name__ == "__main__":
    sys.exit(main())
