"""Load the news history since the retention floor for agencies whose daily job reads page 1 only.

The daily readers take the newest page, so what was published before Brubru started reading a body
was never loaded (28 Dec 2026: about 3,400 items across ten agencies). This script walks each news
list page by page, with the reader's own parser, until a page holds nothing dated on or after
retention's floor, and writes the items the table lacks, dated, with their text. Nothing held is
changed. Every request is paced at one a second per host; a 202, 403, 429 or a check page is a
wall: that body stops, is named on the [SYNC_STATUS] degraded line, and nothing more is asked of it.

Dry run by default (lists, and reads the database read-only); `--sizes` also reads every missing page
and prints the text and HTML bytes each source would add. `--apply` writes, and stops when the database
reaches --max-db-gb. A run that stops at --max-seconds or --limit is continued by running it again:
held items are skipped.

    python3.12 -m scripts.backfill_agency_news_history [--apply] [--sizes] [--body era] [--body emsa]
        [--limit 500] [--max-seconds 1500]
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402

from services.retention import FLOOR  # noqa: E402
from services.scrapers import economy_common as ec  # noqa: E402
from services.scrapers.agency_consultations import CHECK_ADDRESS  # noqa: E402

PACE_SECONDS = 1.0
MAX_PAGES = 250
STALE_PAGES = 5   # pages in a row with nothing new before a list is read as ended (ENISA repeats rows across pages)
MAX_DB_GB = 24.3   # decimal gigabytes: the stop for tonight's disk (28 Dec 2026)
_DB_SIZE = "SELECT pg_database_size(current_database())"
_WALL_STATUS = (202, 403, 429, 503)
_last: dict[str, float] = {}


def paced_get(url: str, *, session=requests, sleep=time.sleep):
    """economy_common.http_get, paced per host, and a wall raises instead of reading as nothing."""
    host = urlsplit(url).netloc
    wait = PACE_SECONDS - (time.monotonic() - _last.get(host, 0.0))
    if wait > 0:
        sleep(wait)
    try:
        r = session.get(url, headers={"User-Agent": ec._UA}, timeout=30, allow_redirects=True)
    except requests.RequestException:
        return None
    finally:
        _last[host] = time.monotonic()
    if (r.status_code in _WALL_STATUS or r.headers.get("x-amzn-waf-action")
            or CHECK_ADDRESS.search(urlsplit(r.url).path)):
        raise ec.SourceBlocked(f"{url}: HTTP {r.status_code}")
    return r if r.status_code == 200 else None


def _sources(body: str):
    """[(first page URL, page URL for n, parser)] for a body, from the body's own reader."""
    import importlib
    mod = importlib.import_module(
        "services.scrapers." + {"eu_lisa": "economy_eulisa"}.get(body, f"economy_{body}"))
    paged = lambda base: lambda n: base if n == 0 else f"{base}{'&' if '?' in base else '?'}page={n}"  # noqa: E731
    if body == "emsa":
        return [(lambda n, u=u: u if n == 0 else f"{u}?start={n * 10}", mod._parse) for u in mod.NEWS_PAGES]
    if body == "eu_lisa":
        return [(paged(u), lambda h, s=mod._SOURCES["news"][1]: mod._parse(h, s)) for u in mod._SOURCES["news"][0]]
    if body == "frontex":
        base = mod._BASE + mod.NEWS_LISTING
        return [(lambda n: base if n == 0 else f"{base}?p={n + 1}", mod._parse_news)]
    if body == "eccc":
        return [(paged(u), lambda h: ec._parse_ecl_cards(h, mod._BASE)) for u in mod.NEWS_PAGES]
    if body == "eppo":
        return [(paged(u), lambda h: ec._parse_ecl_cards(h, mod._BASE)) for u in mod.EPPO_NEWS_PAGES]
    if body == "esm":
        return [(paged(f"{mod._BASE}/newsroom"), mod.parse_news_cards)]
    parser = {"acer": "_parse_news"}.get(body, "_parse")
    return [(paged(u), getattr(mod, parser)) for u in mod.NEWS_PAGES]


BODIES = ("acer", "easa", "eccc", "emsa", "enisa", "era", "eu_lisa", "eurojust", "euspa", "frontex",
          "eppo", "esm", "ecb")


def _day(value) -> date | None:
    if value is None:
        return None
    value = ec.brussels_day(value)
    return value.date()


def read_item(body: str, url: str):
    """fetch_detail through the body's own cleaning (ESM: no banner, no press contacts)."""
    text, html, kind = ec.fetch_detail(url)
    if body == "esm":
        from services.scrapers.economy_esm import clean_esm
        text, html = clean_esm(text, html)
    from services.news.page_widgets import is_site_furniture
    if is_site_furniture(text):  # not the item: left unwritten, so a later run reads it again (B243)
        return None, None, "unreachable"
    return text, html, kind


def listed(body: str, *, get=paced_get) -> tuple[dict, list[str]]:
    """{url: (title, date, summary)} of every listed item dated FLOOR or later, and what was not read."""
    if body == "ecb":   # not a paged list: the ECB's own database of its publications
        from services.scrapers import economy_ecb
        try:
            return economy_ecb.list_press_history(get)
        except RuntimeError as exc:
            return {}, [str(exc)]
    floor = date.fromisoformat(FLOOR)
    found: dict = {}
    unread: list[str] = []
    for page_url, parse in _sources(body):
        seen: set[str] = set()
        stale = 0
        for n in range(MAX_PAGES):
            url = page_url(n)
            r = get(url)
            if r is None:
                unread.append(f"{url} not read")
                break
            page = parse(r.text)
            if not page:
                break
            rows = [row for row in page if row[0] not in seen]
            if not rows:
                stale += 1
                if stale >= STALE_PAGES:
                    break
                continue
            stale = 0
            seen.update(row[0] for row in rows)
            days = []
            for row in rows:
                day = _day(row[2])
                if day is None:
                    continue
                days.append(day)
                if day >= floor:
                    found[row[0]] = (row[1], row[2], row[3] if len(row) > 3 else None)
            if days and max(days) < floor:
                break
        else:
            unread.append(f"{body}: stopped at {MAX_PAGES} pages")
    if body == "esm":   # quiz, test pages, galleries and translated copies are not news
        from services.scrapers.economy_esm import news_only
        found = news_only(found)
    return found, unread


_HELD = "SELECT public_url FROM economy_items WHERE body_code = %s AND item_type = 'news'"
# The ECB's feeds file some press pages as publications: held under any type is held.
_HELD_ANY_TYPE = "SELECT public_url FROM economy_items WHERE body_code = %s"


def _held_sql(body: str) -> str:
    return _HELD_ANY_TYPE if body == "ecb" else _HELD


def _same_page(body: str, url: str) -> str:
    """The key two spellings of one page share. ESM re-spelled its bond addresses from
    "eu1-billion" to "eur1-billion": six held press releases read as missing (28 Dec 2026)."""
    return re.sub(r"-eur(?=\d)", "-eu", url) if body == "esm" else url


_INSERT = ("INSERT INTO economy_items (body_code, item_type, title, summary, public_url, body_txt, body_html, "
           "document_date, creation_date, source_kind, guid) "
           "VALUES (%s, 'news', %s, %s, %s, %s, %s, %s, %s, %s, %s) "
           "ON CONFLICT (body_code, item_type, public_url) DO NOTHING")


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def main(argv=None, *, conn=None, get=paced_get) -> int:
    ap = argparse.ArgumentParser(description="Agency news since the retention floor.")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--body", action="append", choices=BODIES, help="repeatable; default all")
    ap.add_argument("--limit", type=int, default=5000, help="items written per run")
    ap.add_argument("--max-seconds", type=float, default=0)
    ap.add_argument("--sizes", action="store_true", help="dry run: read the pages and count the bytes")
    ap.add_argument("--max-db-gb", type=float, default=MAX_DB_GB)
    args = ap.parse_args(argv)
    opener = (lambda: conn) if conn is not None else connect

    def session(work, *, write: bool = False):
        """One short database session: opened, used and closed before any page is asked for. The
        pooler has 15 sessions, shared with production (ten open runs exhausted them on 28 Dec 2026)."""
        c = opener()
        try:
            cur = c.cursor()
            if not write:
                cur.execute("SET TRANSACTION READ ONLY")
            out = work(cur)
            c.commit() if write else c.rollback()
            return out
        finally:
            c.close()

    def held_of(body):
        def work(cur):
            cur.execute(_held_sql(body), (body,))
            return {r[0] for r in cur.fetchall()}
        return session(work)

    def disk_full() -> bool:
        def work(cur):
            cur.execute(_DB_SIZE)
            return cur.fetchone()[0] >= args.max_db_gb * 1e9
        return session(work)

    def store(rows) -> int:
        def work(cur):
            n = 0
            for row in rows:
                cur.execute(_INSERT, row)
                n += max(cur.rowcount, 0)
            return n
        return session(work, write=True) if rows else 0

    bodies = args.body or BODIES
    cached = {} if args.apply else {body: held_of(body) for body in bodies}
    previous_get, ec.http_get = ec.http_get, get   # fetch_detail goes through the same guard
    try:
        started = time.monotonic()
        debts: list[str] = []
        written = total_missing = 0

        def out_of_time() -> bool:
            return bool(args.max_seconds) and time.monotonic() - started >= args.max_seconds

        for body in bodies:
            if out_of_time() or written >= args.limit:
                debts.append(f"{body}: not started")
                continue
            try:
                found, unread = listed(body, get=get)
            except ec.SourceBlocked as exc:
                debts.append(f"{body}: blocked by the site ({exc})")
                continue
            debts += unread
            held = held_of(body) if args.apply else cached[body]
            held_pages = {_same_page(body, u) for u in held}
            missing = sorted((u for u in found if _same_page(body, u) not in held_pages),
                             key=lambda u: str(found[u][1]), reverse=True)
            total_missing += len(missing)
            print(f"[INFO] {body}: listed since {FLOOR}={len(found)} held={len(held)} missing={len(missing)}"
                  + (f" e.g. {[(_day(found[u][1]).isoformat(), u) for u in missing[:2]]}" if missing else ""),
                  flush=True)
            if args.sizes and not args.apply:
                pages = unread_pages = with_text = short = txt = htm = 0
                try:
                    for url in missing:
                        if out_of_time():
                            debts.append(f"{body}: {len(missing) - pages} page(s) not measured")
                            break
                        body_txt, body_html, kind = read_item(body, url)
                        pages += 1
                        unread_pages += kind == "unreachable"
                        with_text += bool(body_txt)
                        short += bool(body_txt) and len(body_txt) < 500
                        txt += len((body_txt or "").encode())
                        htm += len((body_html or "").encode())
                        if pages % 50 == 0:
                            print(f"[INFO] {body}: {pages} page(s) so far, text_bytes={txt} html_bytes={htm}", flush=True)
                except ec.SourceBlocked as exc:
                    debts.append(f"{body}: blocked by the site after {pages} page(s) ({exc})")
                print(f"[INFO] {body}: pages read={pages} not_read={unread_pages} with_text={with_text} under_500_chars={short} "
                      f"text_bytes={txt} html_bytes={htm}", flush=True)
            if not args.apply:
                continue
            if disk_full():
                debts.append(f"{body}: database at {args.max_db_gb} GB or more, nothing written")
                continue
            n = unfetched = 0
            batch: list = []
            try:
                for url in missing:
                    if out_of_time() or written + len(batch) >= args.limit:
                        debts.append(f"{body}: {len(missing) - n - unfetched} item(s) left for the next run")
                        break
                    title, when, summary = found[url]
                    body_txt, body_html, kind = read_item(body, url)
                    if kind == "unreachable":   # written now it would stay without text: a later run retries
                        unfetched += 1
                        continue
                    batch.append((body, ec.clean(title)[:300], summary, url, ec.clean(body_txt), ec.clean(body_html),
                                  ec.brussels_day(when), datetime.now(timezone.utc),
                                  kind if kind in ("html", "pdf") else "html", url))
                    n += 1
                    if len(batch) == 25:
                        written += store(batch)
                        batch = []
                        if disk_full():
                            debts.append(f"{body}: stopped at {args.max_db_gb} GB after {n} item(s)")
                            break
            except ec.SourceBlocked as exc:
                debts.append(f"{body}: blocked by the site after {n} item(s) ({exc})")
            written += store(batch)
            if unfetched:
                debts.append(f"{body}: {unfetched} item page(s) not read, not written")
    finally:
        ec.http_get = previous_get
    if not args.apply:
        print(f"[INFO] dry run: {total_missing} item(s) to write, nothing written (--apply to write)")
    else:
        print(f"[OK] written={written} of {total_missing} missing")
    if debts:
        print(f"[SYNC_STATUS] degraded: {'; '.join(debts)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
