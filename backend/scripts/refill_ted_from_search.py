"""
Fill the TED notices stored without their XML (B168, 29 Dec 2026) from TED's search API.

Targets: source 'ted_api', form_type and xml_content both NULL. One publication day at a time, the
day's notices are read from api.ted.europa.eu (250 a request, paced), then only NULL columns of the
target rows are filled, in chunks committed on their own, and the notice's status is derived again
(an award becomes closed). The database is not held open while TED is read. Any answer other than
200 stops the run; only a dropped connection is asked once more.

Dry run by default: prints what would be filled, the size of it and 5 sample rows.

Run: python3.12 scripts/refill_ted_from_search.py [--apply] [--days N] [--pause 2]
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402
from services.scrapers.user_agent import BOT_UA  # noqa: E402
from services.tenders.search_fields import FIELDS, from_search  # noqa: E402
from services.tenders.status import refresh_for  # noqa: E402

SEARCH_URL = "https://api.ted.europa.eu/v3/notices/search"
CHUNK = 500
# column -> the SQL type its value is cast to
COLUMNS = {
    "form_type": "varchar", "notice_subtype": "varchar", "cpv_main": "varchar", "cpv_codes": "varchar[]",
    "description": "text", "estimated_value": "float8", "contract_nature": "varchar",
    "submission_deadline": "timestamptz", "buyer_legal_type": "varchar", "buyer_level": "varchar",
}
_TARGETS = text(
    "SELECT publication_number AS pub, (publication_date AT TIME ZONE 'Europe/Brussels')::date AS day "
    "FROM tenders WHERE source = 'ted_api' AND form_type IS NULL AND xml_content IS NULL")


class Stopped(Exception):
    """TED did not answer 200: nothing more is asked of it in this run."""


def update_sql(rows: int) -> str:
    """One statement for `rows` notices. Only NULL columns are filled; the currency (which has a
    default) moves only with the value it belongs to."""
    cells = [f"CAST(:pub{{i}} AS varchar)"] + [f"CAST(:{c}{{i}} AS {t})" for c, t in COLUMNS.items()] + ["CAST(:currency{i} AS varchar)"]
    values = ", ".join("(" + ", ".join(cells).format(i=i) + ")" for i in range(rows))
    sets = ", ".join(f"{c} = COALESCE(t.{c}, v.{c})" for c in COLUMNS)
    return (f"UPDATE tenders t SET {sets}, estimated_value_currency = CASE WHEN t.estimated_value IS NULL "
            f"AND v.estimated_value IS NOT NULL THEN v.currency ELSE t.estimated_value_currency END, "
            f"updated_at = now() FROM (VALUES {values}) AS v(pub, {', '.join(COLUMNS)}, currency) "
            f"WHERE t.publication_number = v.pub AND t.source = 'ted_api' AND t.form_type IS NULL "
            f"AND t.xml_content IS NULL")


def read_day(session: requests.Session, day, pause: float) -> dict:
    """{publication number: notice} for every notice TED published that day."""
    body = {"query": f"PD={day:%Y%m%d}", "fields": ["ND"] + FIELDS, "limit": 250, "paginationMode": "ITERATION"}
    notices: dict = {}
    while True:
        try:
            answer = session.post(SEARCH_URL, json=body, timeout=120)
        except requests.ConnectionError:       # the line dropped, nothing was refused: once more
            time.sleep(30)
            answer = session.post(SEARCH_URL, json=body, timeout=120)
        if answer.status_code != 200:
            raise Stopped(f"TED search answered HTTP {answer.status_code} on {day}")
        data = answer.json()
        batch = data.get("notices") or []
        for n in batch:
            pub = n.get("publication-number") or n.get("ND")
            if pub:
                notices[pub] = n
        token = data.get("iterationNextToken")
        time.sleep(pause)
        if not batch or not token:
            break
        body["iterationNextToken"] = token
    if data.get("timedOut"):
        raise Stopped(f"TED timed out on {day}")
    if len(notices) < int(data.get("totalNoticeCount") or 0):
        # TED's count is sometimes one above what its pages hold (18 Dec 2026: 4,727 of 4,728). What
        # was not sent stays a target; nothing wrong can be written from what was.
        print(f"[WARN] {day}: TED sent {len(notices)} of the {data.get('totalNoticeCount')} it counts", flush=True)
    return notices


def write(rows: list) -> int:
    """rows: (publication number, what the search states). Returns the rows changed."""
    changed = 0
    db = SessionLocal()
    try:
        for start in range(0, len(rows), CHUNK):
            chunk, params = rows[start:start + CHUNK], {}
            for i, (pub, found) in enumerate(chunk):
                params[f"pub{i}"] = pub
                params.update({f"{c}{i}": found.get(c) for c in COLUMNS})
                params[f"currency{i}"] = found.get("estimated_value_currency")
            changed += db.execute(text(update_sql(len(chunk))), params).rowcount
            refresh_for(db, [pub for pub, _ in chunk])
            db.commit()
    finally:
        db.close()
    return changed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n", 1)[0])
    ap.add_argument("--apply", action="store_true", help="Write (default: dry run).")
    ap.add_argument("--days", type=int, help="Only the newest N publication days.")
    ap.add_argument("--pause", type=float, default=2.0, help="Seconds between TED requests.")
    args = ap.parse_args(argv)

    db = SessionLocal()
    try:
        targets: dict = {}
        for r in db.execute(_TARGETS).fetchall():
            targets.setdefault(r.day, set()).add(r.pub)
    finally:
        db.close()
    days = sorted(targets, reverse=True)[: args.days]
    wanted = sum(len(targets[d]) for d in days)
    print(f"[INFO] {wanted} notices without XML or notice type, on {len(days)} publication day(s)", flush=True)

    session = requests.Session()
    session.headers["User-Agent"] = BOT_UA
    filled, forms, total_bytes, matched, changed, samples, stopped = Counter(), Counter(), 0, 0, 0, [], None
    for day in days:
        try:
            notices = read_day(session, day, args.pause)
        except (Stopped, requests.RequestException, ValueError) as exc:
            stopped = str(exc)
            break
        rows = []
        for pub in sorted(targets[day]):
            found = from_search(notices[pub]) if pub in notices else None
            if not found:
                continue
            rows.append((pub, found))
            matched += 1
            forms[found.get("form_type")] += 1
            for column in COLUMNS:
                if found.get(column) is not None:
                    filled[column] += 1
                    total_bytes += len(str(found[column]).encode())
        if rows and len(samples) < 5:
            samples.append(rows[len(rows) // 2])
        if args.apply:
            changed += write(rows)
        print(f"[OK] {day}: {len(rows)} of {len(targets[day])} found", flush=True)

    print(f"[INFO] found {matched} of {wanted}; form types {dict(forms)}")
    print(f"[INFO] filled per column: {dict(filled)}")
    print(f"[INFO] new values: {total_bytes / 1e6:,.0f} MB before compression")
    for pub, found in samples:
        desc = found.get("description") or ""
        print(f"[SAMPLE] {pub} {found.get('form_type')} {found.get('notice_subtype')} cpv={found.get('cpv_main')} "
              f"value={found.get('estimated_value')} {found.get('estimated_value_currency') or ''} "
              f"deadline={found.get('submission_deadline')}\n         head: {desc[:120]!r}\n         tail: {desc[-80:]!r}")
    print(f"[OK] {changed} rows filled" if args.apply else "[DRY-RUN] Nothing written. --apply to fill.")
    if stopped:
        print(f"[ERROR] Stopped: {stopped}; run again to resume")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
