"""Fill tenders.questions_deadline (TED BT-13, O329) for notices stored before the column existed.

Scope: TED notices a bidder can still act on: status open, forthcoming or unknown, or a submission deadline
in the last --days days or later. --matched narrows it to open notices with a deadline ahead that a user is
matched to, the ones "Your matches" shows (Victor, 30 Dec 2026: at most 10,000 notices; 6,684 that day). Only NULL is filled; a notice that states no BT-13 stays NULL.
TED's search API is asked 100 numbers at a time with a pause; any answer other than 200 stops the run (D12).

Dry run by default. --apply writes in chunks of 100 and commits each.
Run: python3.12 scripts/fill_ted_questions_deadline.py [--days 30] [--pause 1.5] [--apply]
"""
from __future__ import annotations

import argparse
import pathlib
import sys
import time
from collections import Counter

_REPO_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
sys.path.insert(0, f"{_REPO_ROOT}/backend")

import requests  # noqa: E402
from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402
from services.scrapers.user_agent import BOT_UA  # noqa: E402
from services.tenders.search_fields import questions_deadline  # noqa: E402

SEARCH_URL = "https://api.ted.europa.eu/v3/notices/search"
BATCH = 100

_TARGETS = text("""
SELECT id, publication_number AS pub FROM tenders
WHERE source = 'ted_api' AND questions_deadline IS NULL AND publication_number IS NOT NULL
  AND (status IN ('open', 'forthcoming', 'unknown') OR submission_deadline >= now() - make_interval(days => :days))
ORDER BY publication_number""")
_MATCHED = text("""
SELECT DISTINCT t.id, t.publication_number AS pub FROM tenders t JOIN tender_matches m ON m.tender_id = t.id
WHERE t.source = 'ted_api' AND t.questions_deadline IS NULL AND t.publication_number IS NOT NULL
  AND t.status = 'open' AND t.submission_deadline >= now()
ORDER BY t.publication_number""")
_SET = text("UPDATE tenders SET questions_deadline = :q WHERE id = :id AND questions_deadline IS NULL")


class Stopped(Exception):
    """TED did not answer 200: nothing more is asked of it in this run."""


def ask(session, numbers: list) -> dict:
    body = {"query": f"publication-number IN ({' '.join(numbers)})", "limit": BATCH, "scope": "ALL",
            "fields": ["publication-number", "BT-13(d)-Lot", "BT-13(t)-Lot"]}
    try:
        answer = session.post(SEARCH_URL, json=body, timeout=120)
    except requests.ConnectionError:
        time.sleep(30)
        answer = session.post(SEARCH_URL, json=body, timeout=120)
    if answer.status_code != 200:
        raise Stopped(f"TED search answered HTTP {answer.status_code}")
    return {n["publication-number"]: n for n in answer.json().get("notices", [])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--pause", type=float, default=1.5)
    ap.add_argument("--limit", type=int, default=0, help="only the first N targets (a sample)")
    ap.add_argument("--matched", action="store_true", help="only open notices a user is matched to")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    db = SessionLocal()
    try:
        targets = (db.execute(_MATCHED) if a.matched else db.execute(_TARGETS, {"days": a.days})).fetchall()
        db.commit()
    finally:
        db.close()
    if a.limit:
        targets = targets[:a.limit]
    print(f"[INFO] {len(targets)} notices without a questions deadline in scope")
    session = requests.Session()
    session.headers.update({"User-Agent": BOT_UA, "Content-Type": "application/json"})
    counts, samples, written = Counter(), [], 0
    try:
        for i in range(0, len(targets), BATCH):
            part = targets[i:i + BATCH]
            notices = ask(session, [r.pub for r in part])
            found = []
            for r in part:
                n = notices.get(r.pub)
                q = questions_deadline(n) if n else None
                counts["not on TED" if n is None else ("stated" if q else "none stated")] += 1
                if q:
                    found.append({"id": r.id, "q": q})
                    if len(samples) < 5:
                        samples.append((r.pub, q.isoformat()))
            if a.apply and found:
                db = SessionLocal()
                try:
                    for f in found:
                        written += db.execute(_SET, f).rowcount
                    db.commit()
                finally:
                    db.close()
            if (i // BATCH) % 20 == 0:
                print(f"[INFO] {i + len(part)} of {len(targets)} read; {dict(counts)}; written {written}", flush=True)
            time.sleep(a.pause)
    except Stopped as e:
        print(f"[ERROR] stopped: {e}; {dict(counts)}; written {written}")
        return 1
    print(f"[INFO] done: {dict(counts)}; written {written}")
    for s in samples:
        print(f"   {s[0]} questions until {s[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
