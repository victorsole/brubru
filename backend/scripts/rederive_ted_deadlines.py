"""
Set TED notices' submission deadline to the one TED states (B246, 30 Dec 2026).

Until then the fetch fell back to the search answer's `DD` field when it could not read a deadline,
which is another, earlier date: notices showed as closed one to three weeks early.

Reads the stored number, deadline and status of the notices whose deadline is on or after --since
(default: 30 days ago, what a user can see), asks TED's search API for those numbers, 250 a request,
and compares. Only a stored deadline EARLIER than TED's is moved; a later one, and a notice TED states
no submission deadline for, are counted and left alone. No database
session is held while TED is read; any answer other than 200 stops the run.

Dry run by default. --apply needs --backup: each batch's earlier values are written there before the
batch is updated, then its status is derived again.

Run: python3.12 scripts/rederive_ted_deadlines.py [--since YYYY-MM-DD] [--apply --backup DIR]
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402
from services.scrapers.user_agent import BOT_UA  # noqa: E402
from services.tenders.search_fields import FIELDS, deadlines  # noqa: E402
from services.tenders.status import NOT_OPPORTUNITIES, refresh_for, sync_ft_copies  # noqa: E402

SEARCH_URL = "https://api.ted.europa.eu/v3/notices/search"
BATCH = 250
_STORED = text("SELECT publication_number AS pub, submission_deadline AS deadline, status, form_type "
               "FROM tenders WHERE source = 'ted_api' AND submission_deadline >= :since")


class Stopped(Exception):
    """TED did not answer 200: nothing more is asked of it in this run."""


def read_stored(since: date) -> list:
    db = SessionLocal()
    try:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SET LOCAL statement_timeout = '30s'"))
        rows = db.execute(_STORED, {"since": since}).fetchall()
    finally:
        db.close()
    return sorted(rows, key=lambda r: r.pub)


def ask(session, numbers: list) -> dict:
    """{publication number: notice} for these numbers."""
    body = {"query": f"publication-number IN ({' '.join(numbers)})", "limit": BATCH, "scope": "ALL",
            "fields": ["publication-number", "DD"] + FIELDS}
    try:
        answer = session.post(SEARCH_URL, json=body, timeout=120)
    except requests.ConnectionError:       # the line dropped, nothing was refused: once more
        time.sleep(30)
        answer = session.post(SEARCH_URL, json=body, timeout=120)
    if answer.status_code != 200:
        raise Stopped(f"TED search answered HTTP {answer.status_code}")
    return {n["publication-number"]: n for n in answer.json().get("notices", [])}


def _minute(value: datetime) -> datetime:
    value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(second=0, microsecond=0)


def _dd(notice: dict):
    value = notice.get("DD")
    value = value[0] if isinstance(value, list) and value else value
    try:
        return _minute(datetime.fromisoformat(str(value).replace("Z", "+00:00"))) if value else None
    except ValueError:
        return None


def compare(rows: list, notices: dict, now: datetime) -> tuple[list, Counter]:
    """(the changes, the counts). A stored deadline that is one of the notice's lots' is right."""
    changes, counts = [], Counter()
    for r in rows:
        notice = notices.get(r.pub)
        if notice is None:
            counts["not_answered"] += 1
            continue
        stated, stored = deadlines(notice), _minute(r.deadline)
        if not stated:
            counts["ted_states_none"] += 1
            counts["ted_states_none_and_stored_is_dd"] += stored == _dd(notice)
            continue
        if stored in {_minute(d) for d in stated}:
            counts["same"] += 1
            continue
        new = stated[0]
        status = r.status
        if r.form_type not in NOT_OPPORTUNITIES:
            status = "closed" if _minute(new) < now else "open"
        counts["differ"] += 1
        if stored > _minute(new):      # not the fault being repaired (a later correction can be): left alone
            counts["stored_later_left_alone"] += 1
            continue
        counts["stored_earlier"] += 1
        counts["another_day"] += stored.date() != _minute(new).date()
        counts["stored_is_dd"] += stored == _dd(notice)
        counts[f"status {r.status} to {status}"] += status != r.status
        changes.append({"pub": r.pub, "old": r.deadline, "new": new, "was": r.status, "will": status})
    return changes, +counts


def write(changes: list, backup: Path) -> int:
    """Back the batch up, then update the rows that still hold the value read."""
    with backup.open("a") as out:
        out.writelines(f"{c['pub']}\t{c['old'].isoformat()}\t{c['was']}\t{c['new'].isoformat()}\n" for c in changes)
    db = SessionLocal()
    try:
        changed = 0
        for c in changes:
            changed += db.execute(text(
                "UPDATE tenders SET submission_deadline = :new, updated_at = CURRENT_TIMESTAMP "
                "WHERE publication_number = :pub AND source = 'ted_api' AND submission_deadline = :old"),
                {"pub": c["pub"], "new": c["new"], "old": c["old"]}).rowcount
        refresh_for(db, [c["pub"] for c in changes])
        db.commit()
    finally:
        db.close()
    return changed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n", 1)[0])
    ap.add_argument("--apply", action="store_true", help="Write (default: dry run).")
    ap.add_argument("--backup", type=Path, help="Folder for the earlier values; needed to write.")
    ap.add_argument("--since", type=date.fromisoformat, default=date.today() - timedelta(days=30),
                    help="Only stored deadlines on or after this day (default: 30 days ago).")
    ap.add_argument("--pause", type=float, default=1.0, help="Seconds between TED requests.")
    ap.add_argument("--differences", type=Path, help="Also write every difference to this file.")
    args = ap.parse_args(argv)
    if args.apply and not args.backup:
        ap.error("--apply needs --backup DIR")

    rows = read_stored(args.since)
    print(f"[INFO] {len(rows)} notices with a stored deadline from {args.since}; "
          f"{(len(rows) + BATCH - 1) // BATCH} TED requests", flush=True)
    backup = None
    if args.apply:
        args.backup.mkdir(parents=True, exist_ok=True)
        backup = args.backup / f"ted_deadlines_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.tsv"
    session = requests.Session()
    session.headers["User-Agent"] = BOT_UA
    every, counts, changed, stopped, now = [], Counter(), 0, None, datetime.now(timezone.utc)
    for start in range(0, len(rows), BATCH):
        batch = rows[start:start + BATCH]
        try:
            notices = ask(session, [r.pub for r in batch])
        except (Stopped, requests.RequestException, ValueError) as exc:
            stopped = str(exc)
            break
        changes, found = compare(batch, notices, now)
        every += changes
        counts.update(found)
        if args.apply and changes:
            changed += write(changes, backup)
        if start % (BATCH * 40) == 0:
            print(f"[INFO] {start + len(batch)} of {len(rows)} read, {counts['differ']} differ", flush=True)
        time.sleep(args.pause)

    for key, n in sorted(counts.items()):
        print(f"[COUNT] {key}: {n}")
    step = max(1, len(every) // 10)
    for c in every[::step][:10]:
        print(f"[SAMPLE] {c['pub']} stored {c['old'].isoformat()} TED {c['new'].isoformat()} "
              f"{c['was']} -> {c['will']}")
    if args.differences:
        args.differences.write_text("".join(
            f"{c['pub']}\t{c['old'].isoformat()}\t{c['new'].isoformat()}\t{c['was']}\t{c['will']}\n" for c in every))
    if args.apply:
        db = SessionLocal()
        try:
            copies = sync_ft_copies(db, apply=True)
        finally:
            db.close()
        print(f"[OK] {changed} deadlines written; earlier values in {backup}; F&T copies moved: {sum(copies.values())}")
    else:
        print("[DRY-RUN] Nothing written. --apply --backup DIR to write.")
    if stopped:
        print(f"[ERROR] Stopped: {stopped}; run again to resume")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
