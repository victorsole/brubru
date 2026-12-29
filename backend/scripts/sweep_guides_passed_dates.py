#!/usr/bin/env python3.12
"""
Report the knowledge-guide sentences that present a passed date as still to come (B217).

Reads what the chat reads (guide_excerpt of each tracked guide) with the same rule the chat applies
to its context. Changes nothing.

    python3.12 scripts/sweep_guides_passed_dates.py [--today YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import subprocess
import sys

BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from services.ai.context_builder import guide_excerpt  # noqa: E402
from services.ai.temporal_guard import passed_dates  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--today", type=dt.date.fromisoformat, default=dt.date.today())
    args = parser.parse_args()
    # tracked guides only: an untracked file never reaches production
    names = subprocess.run(["git", "ls-files", "knowledge_base/guides/*.md"], cwd=BACKEND,
                           capture_output=True, text=True, check=True).stdout.split()
    found = guides = 0
    for name in sorted(names):
        rows = passed_dates(guide_excerpt((BACKEND / name).read_text(encoding="utf-8"), 4000), args.today)
        guides += bool(rows)
        for sentence, last in rows:
            found += 1
            print(f"{pathlib.Path(name).stem}\t{last.isoformat()}\t{' '.join(sentence.split())}")
    print(f"[OK] {len(names)} guides read, {guides} with a passed date worded as still to come, "
          f"{found} dates", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
