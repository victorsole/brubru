#!/usr/bin/env python3.12
"""Write the Catalan acts that are live on the site to data/catalan_live_ids.tsv (id, date), for the sitemap.

The daily Official Journal job publishes acts from the server, so no single computer holds every page: on
28 Dec 2026 the sitemap, built from one Mac's folder, left out 1,636 live acts. catalan_translations.deployed_at is
stamped only after the remote file size matched the local one, so it says what is live. Read-only on the database.

Usage: python3.12 backend/scripts/export_live_catalan_ids.py [output file]
"""
import pathlib
import sys

from dotenv import dotenv_values
from sqlalchemy import create_engine, text

ROOT = pathlib.Path(__file__).resolve().parents[2]


def main() -> int:
    out = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "catalan_live_ids.tsv"
    engine = create_engine(dotenv_values(ROOT / ".env")["DATABASE_URL"])
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT coalesce(celex, oj_id), max(deployed_at)::date FROM catalan_translations "
            "WHERE deployed_at IS NOT NULL AND coalesce(celex, oj_id) IS NOT NULL GROUP BY 1 ORDER BY 1")).fetchall()
    if len(rows) < 40000:
        print(f"[ERROR] only {len(rows)} live acts in the database: {out} not written")
        return 1
    out.write_text("".join(f"{act}\t{day}\n" for act, day in rows), encoding="utf-8")
    print(f"[OK] {len(rows)} live acts written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
