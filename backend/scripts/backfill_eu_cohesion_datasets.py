"""
Backfill ``eu_cohesion_datasets`` from Socrata at cohesiondata.ec.europa.eu.

Source: ``/api/views.json`` returns the full catalog. Each entry is a
Socrata view with rich metadata: name, description, columns, tags,
view/download counts, ESF+/ERDF/CF/JTF/Interreg classification, and
the URL pattern for the actual rows API.

Run:
    python3.12 backend/scripts/backfill_eu_cohesion_datasets.py            # dry-run
    python3.12 backend/scripts/backfill_eu_cohesion_datasets.py --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from html import escape as html_escape
from pathlib import Path
from typing import Any
from urllib import request as ureq

import psycopg2
from psycopg2.extras import Json

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _specialised_helpers import ChunkedDb, get_env  # noqa: E402

CATALOG_URL = "https://cohesiondata.ec.europa.eu/api/views.json"
PUBLIC_URL_TPL = "https://cohesiondata.ec.europa.eu/d/{socrata_id}"
API_ENDPOINT_TPL = "https://cohesiondata.ec.europa.eu/resource/{socrata_id}.json"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36"
MIN_BODY_LEN = 200


def fetch_catalog() -> list[dict]:
    items: list[dict] = []
    page = 1
    while True:
        url = f"{CATALOG_URL}?limit=200&page={page}"
        req = ureq.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        with ureq.urlopen(req, timeout=120) as r:
            payload = json.loads(r.read())
        if not payload:
            break
        items.extend(payload)
        if len(payload) < 200:
            break
        page += 1
        if page > 50:  # safety: a list cut here is not the catalogue
            raise RuntimeError("the catalogue did not end within 50 pages")
    return items


def compose_body(view: dict) -> tuple[str | None, str | None, str | None]:
    name = view.get("name") or ""
    desc = view.get("description") or ""
    cols = view.get("columns", []) or []
    tags = view.get("tags") or []
    if not name and not desc:
        return None, None, None

    # Composed body — name + description + tags + columns
    parts_text = []
    parts_html = []
    if desc:
        parts_text.append(f"Description\n\n{desc}")
        parts_html.append(f"<section><h2>Description</h2><p>{html_escape(desc)}</p></section>")
    if tags:
        parts_text.append("Tags\n\n" + ", ".join(tags))
        parts_html.append(f"<section><h2>Tags</h2><p>{html_escape(', '.join(tags))}</p></section>")
    if cols:
        col_lines = []
        col_html = ["<table><thead><tr><th>Field</th><th>Type</th><th>Description</th></tr></thead><tbody>"]
        for c in cols[:100]:
            cn = c.get("name") or "?"
            ct = (c.get("dataTypeName") or "?")
            cd = (c.get("description") or "").strip()
            col_lines.append(f"  - {cn}  ({ct})  {cd}".rstrip())
            col_html.append(
                f"<tr><td>{html_escape(cn)}</td><td>{html_escape(ct)}</td><td>{html_escape(cd)}</td></tr>"
            )
        col_html.append("</tbody></table>")
        parts_text.append("Columns\n\n" + "\n".join(col_lines))
        parts_html.append(f"<section><h2>Columns ({len(cols)})</h2>{''.join(col_html)}</section>")

    body_text = "\n\n".join(parts_text)
    body_html = f"<article>{''.join(parts_html)}</article>"
    return body_html, body_text, "cohesion_composed"


def to_iso(epoch_or_iso: Any) -> str | None:
    if epoch_or_iso is None or epoch_or_iso == "":
        return None
    if isinstance(epoch_or_iso, (int, float)):
        try:
            return datetime.fromtimestamp(int(epoch_or_iso), timezone.utc).isoformat()
        except Exception:
            return None
    s = str(epoch_or_iso)
    return s


UPSERT_SQL = """
INSERT INTO eu_cohesion_datasets (
    socrata_id, name, description, category, tags, attribution,
    download_count, view_count, row_count,
    last_updated_at, created_at_src, columns,
    public_url, api_endpoint,
    has_body, body_html, body_text, body_source,
    fetched_at, updated_at
) VALUES (
    %(socrata_id)s, %(name)s, %(description)s, %(category)s, %(tags)s, %(attribution)s,
    %(download_count)s, %(view_count)s, %(row_count)s,
    %(last_updated_at)s, %(created_at_src)s, %(columns)s,
    %(public_url)s, %(api_endpoint)s,
    %(has_body)s, %(body_html)s, %(body_text)s, %(body_source)s,
    NOW(), NOW()
)
ON CONFLICT (socrata_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    category = EXCLUDED.category,
    tags = EXCLUDED.tags,
    attribution = EXCLUDED.attribution,
    download_count = EXCLUDED.download_count,
    view_count = EXCLUDED.view_count,
    row_count = EXCLUDED.row_count,
    last_updated_at = EXCLUDED.last_updated_at,
    columns = EXCLUDED.columns,
    public_url = EXCLUDED.public_url,
    api_endpoint = EXCLUDED.api_endpoint,
    has_body = EXCLUDED.has_body,
    body_html = EXCLUDED.body_html,
    body_text = EXCLUDED.body_text,
    body_source = EXCLUDED.body_source,
    updated_at = NOW();
"""

# The dataset's content: updated_date moves only when one of these differs.
CONTENT = ("name", "description", "category", "tags", "attribution", "row_count", "last_updated_at", "columns",
           "public_url", "api_endpoint", "has_body", "body_html", "body_text", "body_source")
# Popularity counters: most change every day, so they are refreshed without moving updated_date.
COUNTERS = ("download_count", "view_count")
SHOWN = CONTENT + COUNTERS
FLOOR = 1_300              # the catalogue listed 1,502 on 28 Dec 2026
MAX_REMOVED_SHARE = 0.05


def to_row(v: dict) -> dict:
    body_html, body_text, body_source = compose_body(v)
    has_body = bool(body_text and len(body_text) >= MIN_BODY_LEN)
    columns = v.get("columns") or []
    return {
        "socrata_id": v["id"],
        "name": v.get("name"),
        "description": v.get("description"),
        "category": v.get("category"),
        "tags": v.get("tags") or [],
        "attribution": v.get("attribution"),
        "download_count": v.get("downloadCount"),
        "view_count": v.get("viewCount"),
        "row_count": columns[0].get("cachedContents", {}).get("count") if columns else None,
        "last_updated_at": to_iso(v.get("rowsUpdatedAt") or v.get("updatedAt") or v.get("indexUpdatedAt")),
        "created_at_src": to_iso(v.get("createdAt")),
        "columns": columns,
        "public_url": PUBLIC_URL_TPL.format(socrata_id=v["id"]),
        "api_endpoint": API_ENDPOINT_TPL.format(socrata_id=v["id"]),
        "has_body": has_body,
        "body_html": body_html if has_body else None,
        "body_text": body_text if has_body else None,
        "body_source": body_source if has_body else None,
    }


def _comparable(name: str, value):
    if value is None:
        return None
    if name == "last_updated_at":
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    if name == "row_count":
        return int(value)          # the catalogue states it as text
    return value


def read_held(db) -> tuple[dict, bool]:
    db.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' "
               "AND table_name = 'eu_cohesion_datasets' AND column_name = 'removed_at'")
    has_removed = db.cur.fetchone() is not None
    db.execute(f"SELECT socrata_id, {'removed_at' if has_removed else 'NULL'}, {', '.join(SHOWN)} "
               "FROM eu_cohesion_datasets")
    return {r[0]: dict(zip(("removed_at", *SHOWN), r[1:])) for r in db.cur.fetchall()}, has_removed


def plan(rows: list, held: dict) -> dict:
    new, changed, counted, back = [], [], [], []
    for row in rows:
        old = held.get(row["socrata_id"])
        if old is None:
            new.append(row)
            continue
        if old["removed_at"] is not None:
            back.append(row["socrata_id"])
        if any(_comparable(n, old[n]) != _comparable(n, row[n]) for n in CONTENT):
            changed.append(row)
        elif any(old[n] != row[n] for n in COUNTERS):
            counted.append(row)
    listed = {r["socrata_id"] for r in rows}
    missing = sorted(i for i, old in held.items() if i not in listed and old["removed_at"] is None)
    return {"new": new, "changed": changed, "counted": counted, "back": back, "missing": missing}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=5, help="unused: the catalogue is always read in full")
    args = ap.parse_args(argv)

    print("[INFO] Fetching Cohesion Open Data catalog...", flush=True)
    try:
        items = fetch_catalog()
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] the catalogue could not be read ({type(exc).__name__}: {exc}); nothing written")
        return 1
    rows = [to_row(v) for v in items if v.get("id")]
    if len(rows) < FLOOR:
        print(f"[ERROR] the catalogue holds {len(rows):,} datasets, under the floor of {FLOOR:,}; nothing written")
        return 1

    db = ChunkedDb()
    held, has_removed = read_held(db)
    p = plan(rows, held)
    live = sum(1 for r in held.values() if r["removed_at"] is None)
    no_mark = len(p["missing"]) > MAX_REMOVED_SHARE * live
    print(f"[INFO] catalogue {len(rows):,}, stored {len(held):,}, new {len(p['new']):,}, changed "
          f"{len(p['changed']):,}, counters only {len(p['counted']):,}, to mark removed {len(p['missing']):,}, reappeared {len(p['back']):,}")
    print(f"[INFO] missing sample: {p['missing'][:5]}")
    if not args.apply:
        db.close()
        print(f"[OK] dry run: nothing written{'' if has_removed else ' (migration 400 is not applied)'}")
        return 0

    errors = 0
    for i, row in enumerate(p["new"] + p["changed"], 1):
        try:
            db.execute(UPSERT_SQL, {**row, "columns": Json(row["columns"])})
            if i % 50 == 0:
                db.commit()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            errors += 1
            print(f"[ERROR] DB error {row['socrata_id']}: {exc!s}", flush=True)
    for i, row in enumerate(p["counted"], 1):
        db.execute("UPDATE eu_cohesion_datasets SET download_count = %(download_count)s, "
                   "view_count = %(view_count)s WHERE socrata_id = %(socrata_id)s", row)
        if i % 100 == 0:
            db.commit()
    if has_removed:
        if p["back"]:
            db.execute("UPDATE eu_cohesion_datasets SET removed_at = NULL, updated_at = NOW() "
                       "WHERE socrata_id = ANY(%s)", (p["back"],))
        if p["missing"] and not no_mark:
            print(f"[INFO] marking removed: {p['missing']}")
            db.execute("UPDATE eu_cohesion_datasets SET removed_at = NOW(), updated_at = NOW() "
                       "WHERE socrata_id = ANY(%s)", (p["missing"],))
    db.commit()
    db.close()
    if no_mark:
        print(f"[ERROR] {len(p['missing']):,} of {live:,} stored datasets are not listed, over "
              f"{MAX_REMOVED_SHARE:.0%}: none marked removed")
    print(f"[{'ERROR' if errors or no_mark else 'DONE'}] written {len(p['new']) + len(p['changed']) - errors:,}, "
          f"errors {errors}")
    return 1 if errors or no_mark else 0


if __name__ == "__main__":
    sys.exit(main())
