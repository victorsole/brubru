"""
Write the live number of adopted EU laws with full text into the public pages that state it, so the figure stops
being the October 2026 export's (27,103) while the table grows every day from the Official Journal.

The number is the count of distinct regulations, directives and decisions with text in the laws table:

    select count(distinct celex) from eu_laws
    where celex ~ '^3[0-9]{4}[RLD][0-9]{4,6}$' and length(coalesce(body_txt, '')) > 0

Victor's rule (10 Dec 2026): every public count of laws is the live count, never the export's. The figure now on
the pages is read from the docs home page; the export's 27,103 is also replaced wherever a page still carries it (the
translated docs pages, the pitch pages and the DORA canon page were written before the rule). Then run it again
with any new count:

    python3.12 frontend/scripts/sync_public_law_count.py --count 28421

Not covered here: the landing page needs a site build to go live; the dataset catalogue's entry lives in the database
(brubru_dataset_catalog, dcat_uri .../eu-laws-tsvector); the MCP server counts live by itself (services/mcp/stats.py).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[1]
HOME = FRONTEND / "public/api/docs/index.html"
EXPORT_FIGURE = 27103
DORA = "public/eucanon/2022-2554_dora/"
PAGES = [
    "public/api/docs/index.html",
    "public/api/docs/fr.html",
    "public/api/docs/ca.html",
    "public/api/docs/es.html",
    "public/api/docs/it.html",
    "public/api/docs/nl.html",
    "public/api/docs/institutions.html",
    "public/api/docs/endpoints.html",
    "public/llms.txt",
    "src/pages/landing_page.tsx",
    "public/clientpitch/index.html",
    "public/efpia/index.html",
] + [DORA + f for f in ("index.html", "ca.html", "es.html", "fr.html", "it.html", "nl.html")]


def forms(n: int) -> list:
    """The figure as each language writes it: English comma, French space (plain, no-break, entity), the dot of
    Catalan, Spanish, Italian and Dutch, and the bare digits of the pitch pages' counting animation."""
    en = f"{n:,}"
    return [en, en.replace(",", " "), en.replace(",", "\u00a0"), en.replace(",", "&nbsp;"), en.replace(",", "."),
            f'data-target="{n}"']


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
    olds = sorted({old, EXPORT_FIGURE} - {args.count})
    changed = 0
    for rel in PAGES:
        path = FRONTEND / rel
        text = path.read_text(encoding="utf-8")
        new = text
        for figure in olds:
            for a, b in zip(forms(figure), forms(args.count)):
                new = new.replace(a, b)
        if new != text:
            path.write_text(new, encoding="utf-8")
            changed += 1
            print(f"  [OK] {rel}")
    print(f"[OK] {', '.join(f'{o:,}' for o in olds)} -> {args.count:,} in {changed} of {len(PAGES)} files")
    left = [rel for rel in PAGES for o in olds for f in forms(o) if f in (FRONTEND / rel).read_text(encoding="utf-8")]
    if left:
        print(f"[ERROR] an old figure is still on {sorted(set(left))}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
