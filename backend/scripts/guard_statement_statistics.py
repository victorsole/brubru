#!/usr/bin/env python3.12
"""Keep the text held by pg_stat_statements small; empty the store when it is not.

Why (problem register O249, 4 Dec 2026): Supabase's metrics agent reads pg_stat_statements twice every two
minutes, and a read writes the stored statement texts to temporary files once they pass the 3.5 MB the server
keeps in memory. With 180 MB of text that was about 385 MB every two minutes, some 280 GB a day of disk writes:
the Disk IO budget. The jobs that sent the long statements now keep them out (services/sql_untracked.py); this
guard is for the next job that does not.

It measures the text (one read, which itself spills once when the text is large), and over LIMIT_MB it empties
the store with pg_stat_statements_reset(): query statistics only, no table data. Before emptying it prints
which statements held the text, so the job that needs services/sql_untracked.py can be named. A reset is
reported as `degraded`: somebody has to look.

Warm tier (api/cron.py, key statement_statistics). Usage (from backend/):
    python3.12 scripts/guard_statement_statistics.py [--apply] [--limit-mb N]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND.parent / ".env")

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402

LIMIT_MB = 20
MEASURE = text("SELECT count(*), coalesce(sum(length(query)), 0) FROM pg_stat_statements")
HOLDERS = text(
    "SELECT left(regexp_replace(query, '\\s+', ' ', 'g'), 70) AS opening, count(*) AS entries, "
    "sum(length(query)) AS chars FROM pg_stat_statements GROUP BY 1 ORDER BY 3 DESC LIMIT 5")
RESET = text("SELECT pg_stat_statements_reset()")


def verdict(chars: int, limit_mb: float = LIMIT_MB) -> bool:
    """Whether the stored text is over the limit. Pure: unit-tested."""
    return chars > limit_mb * 1_000_000


def holders_note(rows: list) -> str:
    """'INSERT INTO x (...) 77 MB in 398 entries; ...' for the statements holding the text. Pure."""
    return "; ".join(f"{re.sub(' +', ' ', str(o)).strip()[:60]} {int(c) / 1e6:.0f} MB in {int(n)} entries"
                     for o, n, c in rows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="empty the store when over the limit")
    ap.add_argument("--limit-mb", type=float, default=LIMIT_MB)
    a = ap.parse_args()
    db = SessionLocal()
    try:
        entries, chars = db.execute(MEASURE).one()
        print(f"[INFO] pg_stat_statements: {entries} statements, {int(chars) / 1e6:.1f} MB of text "
              f"(limit {a.limit_mb:g} MB)", flush=True)
        if not verdict(int(chars), a.limit_mb):
            return 0
        note = holders_note(db.execute(HOLDERS).all())
        if a.apply:
            db.execute(RESET)
            db.commit()
        print(f"[SYNC_STATUS] degraded: statement texts reached {int(chars) / 1e6:.0f} MB "
              f"({'store emptied' if a.apply else 'dry run, not emptied'}); held by: {note}", flush=True)
        return 0
    finally:
        db.rollback()
        db.close()


if __name__ == "__main__":
    sys.exit(main())
