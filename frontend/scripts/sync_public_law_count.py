"""
Write the live number of adopted EU laws with full text into the public pages that state it, so the figure stops
being the October 2026 export's (27,103) while the table grows every day from the Official Journal.

The number is the count of distinct regulations, directives and decisions with text in the laws table:

    select count(distinct celex) from eu_laws
    where celex ~ '^3[0-9]{4}[RLD][0-9]{4,6}$' and length(coalesce(body_txt, '')) > 0

The figure now on the pages is read from the docs home page, so the script can be run again with any new count:

    python3.12 frontend/scripts/sync_public_law_count.py --count 28393
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[1]
HOME = FRONTEND / "public/api/docs/index.html"
PAGES = [
    "public/api/docs/index.html",
    "public/api/docs/fr.html",
    "public/api/docs/institutions.html",
    "public/api/docs/endpoints.html",
    "public/llms.txt",
    "src/pages/landing_page.tsx",
]


def forms(n: int) -> list:
    """The figure as English, French (plain and no-break space) write it."""
    en = f"{n:,}"
    return [en, en.replace(",", " "), en.replace(",", " "), en.replace(",", "&nbsp;")]


def current() -> int:
    m = re.search(r"([0-9]{2},[0-9]{3}) EU laws", HOME.read_text(encoding="utf-8"))
    if not m:
        raise SystemExit("[ERROR] the docs home page no longer states a number of EU laws")
    return int(m.group(1).replace(",", ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, required=True)
    args = ap.parse_args()
    old = current()
    if not 20000 < args.count < 200000:
        raise SystemExit(f"[ERROR] {args.count} is not a plausible number of laws")
    if old == args.count:
        print(f"[OK] pages already say {old:,}")
        return 0
    changed = 0
    for rel in PAGES:
        path = FRONTEND / rel
        text = path.read_text(encoding="utf-8")
        new = text
        for a, b in zip(forms(old), forms(args.count)):
            new = new.replace(a, b)
        if new != text:
            path.write_text(new, encoding="utf-8")
            changed += 1
            print(f"  [OK] {rel}")
    print(f"[OK] {old:,} -> {args.count:,} in {changed} of {len(PAGES)} files")
    return 0 if changed else 1


if __name__ == "__main__":
    sys.exit(main())
