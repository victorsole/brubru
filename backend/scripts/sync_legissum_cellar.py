#!/usr/bin/env python3.12
"""Summaries of EU legislation (LegisSum) from Cellar into legissum_summaries.

Why (27 Dec 2026): the table was one crawl of the EUR-Lex summaries pages in May. Cellar holds the
summaries as open data, with the act each one summarises; current ones (the EU-Mercosur and
EU-Mexico agreements among them) were missing and 85% of rows had no CELEX.

Each run: list Cellar's summaries (English), match held rows by legissum_id, then by a title that
is unique on both sides; add current summaries not held (obsolete = 0 only), fill the act's CELEX,
and re-read a summary Cellar changed after its text was fetched. Nothing is removed. Texts are
read one a second until the time budget ends; the next run goes on.

    python3.12 scripts/sync_legissum_cellar.py                       # dry run, 3 texts read
    python3.12 scripts/sync_legissum_cellar.py --apply --max-seconds 420
"""
from __future__ import annotations

import argparse
import collections
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402

from services.sync import register_writer as rw  # noqa: E402

SPARQL = "https://publications.europa.eu/webapi/rdf/sparql"
UA = {"User-Agent": "Brubru/1.0 (+https://brubru.beresol.eu)"}
FLOOR = 1500         # Cellar held 2,115 current summaries on 27 Dec 2026
PAGE = 3000
_PREFIX = "PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>\n"
_BASE = """?w a cdm:summary_legislation_eu ; cdm:summary_legislation_eu_id_legissum ?id .
  ?e cdm:expression_belongs_to_work ?w ;
     cdm:expression_uses_language <http://publications.europa.eu/resource/authority/language/ENG> ."""
QUERIES = {
    "works": """SELECT ?id ?title ?obsolete ?modified WHERE { %s ?e cdm:expression_title ?title .
  OPTIONAL { ?w cdm:summary_legislation_eu_obsolete ?obsolete }
  OPTIONAL { ?w <http://publications.europa.eu/ontology/cdm/cmr#lastModificationDate> ?modified } }
  ORDER BY ?id""" % _BASE,
    "items": """SELECT ?id ?type ?item WHERE { %s ?m cdm:manifestation_manifests_expression ?e ;
  cdm:manifestation_type ?type . FILTER(STR(?type) IN ("xhtml5", "xhtml"))
  ?item cdm:item_belongs_to_manifestation ?m } ORDER BY ?id ?item""" % _BASE,
    "acts": """SELECT DISTINCT ?id ?celex WHERE { %s ?w cdm:summary_legislation_eu_summarizes_resource_legal ?a .
  ?a cdm:resource_legal_id_celex ?celex } ORDER BY ?id ?celex""" % _BASE,
}


class Unanswered(Exception):
    pass


def _paged(query: str, offset: int) -> str:
    """Virtuoso refuses OFFSET past 10,000 on a sorted query unless the sort is in a subquery."""
    head = query[:query.index("WHERE")].replace("DISTINCT ", "")
    return f"{head}WHERE {{ {{ {query} }} }} LIMIT {PAGE} OFFSET {offset}"


def select(query: str) -> list:
    """Every row of a query, in pages. Raises Unanswered rather than returning part."""
    rows, offset = [], 0
    while True:
        for attempt in range(3):
            try:
                r = requests.post(SPARQL, data={"query": f"{_PREFIX}{_paged(query, offset)}",
                                                "format": "application/sparql-results+json"},
                                  headers={**UA, "Accept": "application/sparql-results+json"}, timeout=120)
                r.raise_for_status()
                page = [{k: v["value"] for k, v in b.items()} for b in r.json()["results"]["bindings"]]
                break
            except (requests.RequestException, ValueError, KeyError) as exc:
                if attempt == 2:
                    raise Unanswered(f"Cellar did not answer: {exc}") from exc
                time.sleep(5 * (attempt + 1))
        rows += page
        offset += len(page)
        time.sleep(1.0)
        if len(page) < PAGE:
            return rows


def union(query: str) -> list:
    return union_of(select, query)


def union_of(ask, query: str) -> list:
    """Two passes, united: Cellar now and then answers short without saying so."""
    seen = {}
    for _ in range(2):
        for row in ask(query):
            seen.setdefault(tuple(sorted(row.items())), row)
    return list(seen.values())


def read_source() -> dict:
    """legissum id -> {title, current, modified, item, celex: [...]}."""
    out = {}
    for r in union(QUERIES["works"]):
        out[r["id"]] = {"title": " ".join(r["title"].split()), "current": r.get("obsolete") == "0",
                        "modified": _when(r.get("modified")), "item": None, "celex": []}
    current = sum(s["current"] for s in out.values())
    if current < FLOOR:
        raise Unanswered(f"Cellar listed {current} current summaries, under {FLOOR}")
    for r in sorted(union(QUERIES["items"]), key=lambda r: r["item"]):
        s = out.get(r["id"])
        if s and (s["item"] is None or r["type"] == "xhtml5"):
            s["item"] = r["item"]
    for r in sorted(union(QUERIES["acts"]), key=lambda r: r["celex"]):
        if r["id"] in out and r["celex"] not in out[r["id"]]["celex"]:
            out[r["id"]]["celex"].append(r["celex"])
    return out


def _when(value):
    try:
        d = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _key(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", title or "").lower())


def main_act(acts: list, held: str | None, stated: str | None = None) -> str | None:
    """The one act a summary is about. Cellar links every covered act alike, so: the act the
    summary's own "SUMMARY OF" list names first; else the only act; else the value held. Several
    acts and none of these says which: none, never the lowest number."""
    if stated in acts:
        return stated
    if held in acts:
        return held
    if len(acts) == 1:
        return acts[0]
    return held


def stated_act(html: str) -> str | None:
    """CELEX of the first act under "SUMMARY OF", read from its ELI or CELEX link."""
    section = BeautifulSoup(html or "", "lxml").find(id="lseu-section-summary-of")
    link = section.find("a", href=True) if section else None
    if not link:
        return None
    href = link["href"]
    found = re.search(r"/celex/([0-9][0-9A-Z()]+)", href)
    if found:
        return found.group(1)
    found = re.search(r"/eli/(reg|dir|dec)(?:_impl|_del)?/(\d{4})/(\d+)/", href)
    if not found:
        return None
    kind, year, number = found.groups()
    return f"3{year}{ {'reg': 'R', 'dir': 'L', 'dec': 'D'}[kind]}{int(number):04d}"


def _bare(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", text or "").lower())


def same_text(stored: str | None, fresh: str) -> bool:
    """Whether the stored page text already holds the whole summary (plus page clutter). Compared
    past the title block, line by line, on letters and digits only."""
    held = _bare(stored)
    lines = [_bare(line) for line in fresh.split("\n")]
    lines = [line for line in lines if len(line) >= 40]
    if not held or not lines:
        return False
    return sum(line in held for line in lines) >= 0.95 * len(lines)


def plan(source: dict, held: list) -> tuple[dict, list]:
    """(slug -> legissum id for held rows, ids of current summaries to add)."""
    by_number = {h["legissum_id"]: h["slug"] for h in held if h.get("legissum_id")}
    matched = {slug: number for number, slug in by_number.items() if number in source}
    titles = collections.defaultdict(list)
    for number, s in source.items():
        if number not in by_number:
            titles[_key(s["title"])].append(number)
    for k, numbers in titles.items():               # a current summary wins over its obsolete namesake
        live = [n for n in numbers if source[n]["current"]]
        titles[k] = live or numbers
    held_titles = collections.Counter(_key(h["title"]) for h in held)
    for h in held:
        k = _key(h["title"])
        if h["slug"] not in matched and held_titles[k] == 1 and len(titles.get(k, [])) == 1:
            matched[h["slug"]] = titles[k][0]
    taken, slugs = set(matched.values()), {h["slug"] for h in held}
    new = sorted(n for n, s in source.items()
                 if s["current"] and n not in taken and n not in slugs
                 and _key(s["title"]) not in held_titles)      # an ambiguous title is not added twice
    return matched, new


def read_text(url: str) -> tuple[str, str]:
    """(text, html of the body) of one summary."""
    r = requests.get(url.replace("https://", "http://"), headers=UA, timeout=60)
    r.raise_for_status()
    body = BeautifulSoup(r.content, "lxml").body
    if body is None:
        raise ValueError("no body")
    words = body.get_text("\n", strip=True)
    if len(words) < 200:
        raise ValueError(f"text of {len(words)} characters")
    return words, body.decode_contents()


def read_held(conn) -> tuple[list, bool]:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'legissum_summaries' "
                    "AND column_name = 'legissum_id'")
        migrated = cur.fetchone() is not None
        extra = "legissum_id, acts" if migrated else "NULL, NULL"
        cur.execute(f"SELECT slug, title, celex, text_fetched_at, summary_text, {extra} FROM legissum_summaries")
        rows = [dict(zip(("slug", "title", "celex", "fetched", "text", "legissum_id", "acts"), r)) for r in cur.fetchall()]
    conn.rollback()
    return rows, migrated


def store(links: list, texts: list) -> None:
    """links: (slug, legissum_id, celex, acts). texts: rows with slug, title, number, celex, acts,
    text, html, new."""
    conn = rw.connect()
    with conn.cursor() as cur:
        for slug, number, celex, acts in links:
            cur.execute("UPDATE legissum_summaries SET legissum_id = %s, celex = %s, acts = %s, "
                        "updated_at = now() WHERE slug = %s", (number, celex, acts, slug))
        for t in texts:
            if t["new"]:
                cur.execute("""INSERT INTO legissum_summaries (slug, title, url, celex, summary_text,
                        summary_html, legissum_id, acts, text_fetched_at, updated_at)
                    VALUES (%(number)s, %(title)s,
                        'https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=legissum:' || %(number)s,
                        %(celex)s, %(text)s, %(html)s, %(number)s, %(acts)s, now(), now())
                    ON CONFLICT (slug) DO NOTHING""", t)
            else:
                cur.execute("""UPDATE legissum_summaries SET title = %(title)s, summary_text = %(text)s,
                        summary_html = %(html)s, celex = %(celex)s, text_fetched_at = now(), updated_at = now()
                    WHERE slug = %(slug)s""", t)
    conn.commit()
    conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-seconds", type=int, default=420, help="time budget for texts; 0 = none")
    ap.add_argument("--sample", type=int, default=3, help="texts a dry run reads")
    args = ap.parse_args(argv)
    try:
        source = read_source()
    except Unanswered as exc:
        print(f"[ERROR] {exc}; nothing written")
        return 1
    conn = rw.connect()
    held, migrated = read_held(conn)
    conn.close()
    if args.apply and not migrated:
        print("[ERROR] migration 381 is not applied; nothing written")
        return 1
    by_slug = {h["slug"]: h for h in held}
    matched, new = plan(source, held)
    links, changed, unsure = [], [], []
    for h in held:
        number = matched.get(h["slug"])
        if not number:
            continue
        s = source[number]
        celex = main_act(s["celex"], h["celex"])
        if celex != h["celex"] or h.get("legissum_id") != number or (h.get("acts") or []) != s["celex"]:
            links.append((h["slug"], number, celex, s["celex"]))
        if not s["item"]:
            continue
        if s["modified"] and (h["fetched"] is None or s["modified"] > h["fetched"]):
            changed.append((h, number, celex))
        elif celex is None and len(s["celex"]) > 1:
            unsure.append((h, number, celex))          # only the summary's own page says which is main
    todo = ([(None, n, main_act(source[n]["celex"], None)) for n in new if source[n]["item"]]
            + sorted(changed, key=lambda c: source[c[1]]["modified"], reverse=True) + unsure)
    celex_new = sum(1 for slug, _, celex, _ in links if celex and not by_slug[slug]["celex"])
    several = sum(1 for n in matched.values() if len(source[n]["celex"]) > 1)
    print(f"[INFO] Cellar {len(source)} summaries ({sum(s['current'] for s in source.values())} current); "
          f"held {len(held)}, matched {len(matched)}, CELEX to fill now {celex_new}, {several} name several acts; "
          f"to add {len(new)} ({sum(1 for n in new if not source[n]['item'])} without a text), "
          f"changed in Cellar since fetched {len(changed)}, main act only on the page {len(unsure)}")
    if args.apply:
        store(links, [])
    else:
        for n in new[:8]:
            print(f"  new {n} {source[n]['title'][:80]}")
        todo = todo[:args.sample]
    deadline = time.monotonic() + (args.max_seconds or 10 ** 9)
    read, failed, left, batch = 0, [], 0, []
    revised = cleaned = 0
    for i, (row, number, celex) in enumerate(todo):
        if time.monotonic() > deadline:
            left = len(todo) - i
            break
        try:
            words, html = read_text(source[number]["item"])
        except (requests.RequestException, ValueError) as exc:
            failed.append(f"{number}: {exc}")
            if len(failed) >= 10 and not read:
                break
            continue
        finally:
            time.sleep(1.0)
        read += 1
        acts = source[number]["celex"]
        celex = main_act(acts, row["celex"] if row else None, stated_act(html))
        if row:
            if same_text(row["text"], words):
                cleaned += 1
            else:
                revised += 1
        batch.append({"slug": row["slug"] if row else None, "number": number, "title": source[number]["title"],
                      "celex": celex, "acts": acts, "text": words, "html": html, "new": row is None})
        if not args.apply:
            print(f"  text {number} {len(words)} characters: {source[number]['title'][:70]}")
        elif len(batch) >= 25:
            store([], batch)
            batch = []
    if args.apply and batch:
        store([], batch)
    print(f"[{'APPLIED' if args.apply else 'DRY-RUN'}] links {len(links)}, texts read {read}, "
          f"(held rows: {revised} revised, {cleaned} same text without the page clutter), "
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
