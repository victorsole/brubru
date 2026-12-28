#!/usr/bin/env python3.12
"""The EU's international agreements (Cellar, CELEX sector 2, type A) into
council_register_items, which /council/council-treaties-agreements reads.

Why (27 Dec 2026): the route served one row, a link to the Council's treaties database. Cellar
holds about 4,100 agreements as published. Type P is left out: it is not protocols but the acts of
parliamentary bodies set up by agreements (ACP-EU and Euronest resolutions), which are not treaties.

Each run inserts the ones not held (title, CELEX, date) and then fills full texts, newest first,
one a second until the time budget ends; the next run goes on. The pointer row stays; nothing is
removed.

    python3.12 scripts/sync_treaties.py                        # dry run, 3 texts read
    python3.12 scripts/sync_treaties.py --apply --max-seconds 420
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402
from psycopg2.extras import Json  # noqa: E402

from scripts.sync_legissum_cellar import UA, Unanswered, select, union_of  # noqa: E402 - paged
from services.sync import register_writer as rw  # noqa: E402

TYPE = "treaty_agreement"
FLOOR = 3500          # Cellar held 4,065 type A on 27 Dec 2026
_WHERE = """?w cdm:resource_legal_id_celex ?celex . FILTER(REGEX(STR(?celex), "^2[0-9]{4}A") && !CONTAINS(STR(?celex), "R("))
  ?e cdm:expression_belongs_to_work ?w ;
     cdm:expression_uses_language <http://publications.europa.eu/resource/authority/language/ENG> ."""
QUERIES = {
    "works": """SELECT ?celex ?title ?date WHERE { %s ?e cdm:expression_title ?title .
  OPTIONAL { ?w cdm:work_date_document ?date } } ORDER BY ?celex""" % _WHERE,
    "items": """SELECT ?celex ?type ?item WHERE { %s ?m cdm:manifestation_manifests_expression ?e ;
  cdm:manifestation_type ?type . FILTER(STR(?type) IN ("xhtml", "html", "fmx4"))
  ?item cdm:item_belongs_to_manifestation ?m } ORDER BY ?celex ?item""" % _WHERE,
}
_RANK = {"xhtml": 0, "html": 1, "fmx4": 2}


def url_of(celex: str) -> str:
    return f"https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{celex}"


def read_source() -> dict:
    """celex -> {title, date, item, rank}."""
    out = {}
    for r in union_of(select, QUERIES["works"]):
        day = None
        try:
            day = date.fromisoformat((r.get("date") or "")[:10])
        except ValueError:
            pass
        out[r["celex"]] = {"title": " ".join(r["title"].split()), "date": day, "item": None, "rank": 9}
    if len(out) < FLOOR:
        raise Unanswered(f"Cellar listed {len(out)} agreements, under {FLOOR}")
    for r in sorted(union_of(select, QUERIES["items"]), key=lambda r: r["item"]):
        s = out.get(r["celex"])
        if s and _RANK[r["type"]] < s["rank"]:
            s["item"], s["rank"] = r["item"], _RANK[r["type"]]
    return out


def read_text(url: str) -> tuple[str, str | None]:
    """(text, html of the body or None for a Formex file)."""
    r = requests.get(url.replace("https://", "http://"), headers=UA, timeout=60)
    r.raise_for_status()
    xml = "fmx" in r.headers.get("content-type", "")
    soup = BeautifulSoup(r.content, "xml" if xml else "lxml")
    body = soup if xml else soup.body
    words = body.get_text("\n", strip=True) if body is not None else ""
    if len(words) < 200:
        raise ValueError(f"text of {len(words)} characters")
    return words, None if xml else body.decode_contents()


def read_held(conn) -> dict:
    """celex -> whether its full text is held."""
    with conn.cursor() as cur:
        cur.execute("SELECT document_ref, coalesce(extra->>'text', '') = 'true' FROM council_register_items "
                    "WHERE content_type = %s AND item_key LIKE %s", (TYPE, TYPE + ":%"))
        held = {r[0]: r[1] for r in cur.fetchall() if r[0]}
    conn.rollback()
    return held


def row_of(celex: str, s: dict) -> dict:
    day = f" Dated {s['date'].isoformat()}." if s["date"] else ""
    return {"item_key": f"{TYPE}:{celex}", "content_type": TYPE, "title": s["title"], "url": url_of(celex),
            "body": f"{s['title']}. CELEX {celex}.{day}", "date": s["date"], "celex": celex,
            "extra": Json({"celex": celex})}


def store(rows: list, texts: list) -> None:
    conn = rw.connect()
    with conn.cursor() as cur:
        for row in rows:
            cur.execute("""INSERT INTO council_register_items (id, item_key, content_type, title, public_url,
                    source_url, body_txt, document_date, document_ref, extra)
                VALUES (gen_random_uuid(), %(item_key)s, %(content_type)s, %(title)s, %(url)s, %(url)s,
                    %(body)s, %(date)s, %(celex)s, %(extra)s)
                ON CONFLICT (item_key) DO NOTHING""", row)
        for celex, words, html in texts:
            cur.execute("""UPDATE council_register_items SET body_txt = %s, body_html = %s, fetched_at = now(),
                    extra = coalesce(extra, '{}'::jsonb) || '{"text": true}'::jsonb
                WHERE item_key = %s""", (words, html, f"{TYPE}:{celex}"))
    conn.commit()
    conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-seconds", type=int, default=420, help="time budget for texts; 0 = none")
    args = ap.parse_args(argv)
    try:
        source = read_source()
    except Unanswered as exc:
        print(f"[ERROR] {exc}; nothing written")
        return 1
    conn = rw.connect()
    held = read_held(conn)
    conn.close()
    new = sorted(c for c in source if c not in held)
    todo = sorted((c for c, s in source.items() if s["item"] and not held.get(c)),
                  key=lambda c: (source[c]["date"] or date.min, c), reverse=True)
    print(f"[INFO] Cellar {len(source)} agreements; held {len(held)}; to add {len(new)}; "
          f"texts to read {len(todo)}; without a readable file {sum(1 for s in source.values() if not s['item'])}")
    if args.apply:
        store([row_of(c, source[c]) for c in new], [])
    else:
        todo = todo[:3]
    deadline = time.monotonic() + (args.max_seconds or 10 ** 9)
    read, failed, left, batch = 0, [], 0, []
    for i, celex in enumerate(todo):
        if time.monotonic() > deadline:
            left = len(todo) - i
            break
        try:
            words, html = read_text(source[celex]["item"])
        except (requests.RequestException, ValueError) as exc:
            failed.append(f"{celex}: {exc}")
            if len(failed) >= 10 and not read:
                break
            continue
        finally:
            time.sleep(1.0)
        read += 1
        batch.append((celex, words, html))
        if not args.apply:
            print(f"  text {celex} {len(words)} characters: {source[celex]['title'][:70]}")
        elif len(batch) >= 25:
            store([], batch)
            batch = []
    if args.apply and batch:
        store([], batch)
    print(f"[{'APPLIED' if args.apply else 'DRY-RUN'}] added {len(new) if args.apply else 0}, texts read {read}, "
          f"failed {len(failed)}, left for the next run {left}")
    if failed and not read:
        print(f"[ERROR] no text could be read: {failed[0]}")
        return 1
    why = []
    if failed:
        why.append(f"{len(failed)} texts unread, e.g. {failed[0][:160]}")
    if left:
        why.append(f"{left} texts left for the next run")
    if why:
        print("[SYNC_STATUS] degraded: " + "; ".join(why))
    return 0


if __name__ == "__main__":
    sys.exit(main())
