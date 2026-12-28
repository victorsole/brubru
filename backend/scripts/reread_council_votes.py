#!/usr/bin/env python3.12
"""B098/O323: read every stored Council vote sheet again with the checking reader.

The new reading is stored as votes only when it matches the Yes / No / Abstain / Not participating
totals printed on the sheet; otherwise the row's votes are withheld and it is flagged for review
(services.scrapers.council_votes_client.stored_form, the rule the daily job also uses).

    python3.12 scripts/reread_council_votes.py                      # dry run: rows, images, cost. No model
    python3.12 scripts/reread_council_votes.py --read r.json        # PAID: read, diff, no database write
    python3.12 scripts/reread_council_votes.py --apply --from r.json    # back up, then write those readings
    python3.12 scripts/reread_council_votes.py --apply              # PAID: read, back up, write

--only-high leaves a row as it is when its new reading does not check out. --limit N takes N rows
(try 3 first: the printed model name shows which model answered).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from sqlalchemy import text  # noqa: E402

from core.config import settings  # noqa: E402
from core.database import SessionLocal  # noqa: E402
from services.scrapers.council_votes_client import (  # noqa: E402
    ENGINES, EU27, fetch_pdf, parse_pdf, stored_form, usable_engines, vision_extract,
)

BACKUPS = Path.home() / ".brubru_backups"      # outside the public repository

# USD per million tokens (input, output), read 28 Dec 2026: Medium 3.5 from mistral.ai/news/
# vibe-remote-agents-mistral-medium-3-5, Small 4 from docs.mistral.ai/inference/pricing, Ministral 3 14B
# from its model card.
PRICES = {"mistral-medium-2604": (1.50, 7.50), "mistral-small-2603": (0.15, 0.60), "ministral-14b-2512": (0.20, 0.20)}
TOKENS = (3000, 900)        # assumed per call: the sheet picture and prompt; 27 rows of JSON


def estimate(images: int) -> tuple[float, float]:
    """(one reading a sheet by the cheapest model, every sheet read by all of them), in USD."""
    cost = [(PRICES[m][0] * TOKENS[0] + PRICES[m][1] * TOKENS[1]) / 1e6 for m in ENGINES]
    return round(images * min(cost), 3), round(images * sum(cost), 3)


def _rows(db) -> list[dict]:
    return [dict(r) for r in db.execute(text(
        "SELECT CAST(id AS text) AS id, vote_key, source_url, votes_for, votes_against, votes_abstention, "
        "total_records, country_breakdown, CAST(vote_date AS text) AS vote_date "
        "FROM ep_roll_call_votes WHERE level = 'council' "
        "ORDER BY vote_key")).mappings().all()]


def _sheet(url: str, pause: float) -> tuple[str, bytes | None]:
    """('image', png) | ('no image', None) | ('unfetched', None)."""
    time.sleep(pause)
    pdf = fetch_pdf(url) if url else None
    if not pdf:
        return "unfetched", None
    meta = parse_pdf(pdf)
    return ("image", meta["vote_image"]) if meta["has_vote_image"] else ("no image", None)


def new_row(row: dict, vis: dict) -> dict:
    """The values a reading would give this row, keeping the keys the reading does not own."""
    store = stored_form(vis)
    old = row["country_breakdown"] or {}
    kept = {k: old[k] for k in ("meeting_no", "config") if k in old}
    return {"votes_for": store["votes_for"], "votes_against": store["votes_against"],
            "votes_abstention": store["votes_abstention"], "total_records": len(store["records"]),
            "country_breakdown": {**store["breakdown"], **kept}, "records": store["records"]}


def _tally(values: dict) -> str:
    bd = values["country_breakdown"] or {}
    share = (bd.get("qmv") or {}).get("member_states_pct")
    return (f"{values['votes_for']}/{values['votes_against']}/{values['votes_abstention']} "
            f"[{bd.get('confidence')}] states%={share}")


def diff_line(row: dict, new: dict, o322_old: dict) -> str:
    before = (row["country_breakdown"] or {}).get("votes") or {}
    bd = new["country_breakdown"]
    after = bd.get("votes") or bd.get("unverified_votes") or {}
    moved = [f"{k} {before.get(k, '-')}>{after.get(k, '-')}" for k in EU27
             if before.get(k) != after.get(k)]
    line = f"  {row['vote_key']:34s} {_tally(row)} -> {_tally(new)} model={bd.get('vision_model')}"
    if moved:
        line += f"\n      {'withheld reading' if bd.get('review') else 'changed'}: {', '.join(moved)}"
    if bd.get("review"):
        line += f"\n      REVIEW: {'; '.join(bd['review'])}"
    if row["id"] in o322_old:
        line += f"\n      before O322 states% was {o322_old[row['id']]}"
    return line


def _o322(folder: Path) -> dict:
    """{row id: the member-states figure before O322}, from that fix's backups, if it was applied."""
    out: dict = {}
    for path in sorted(folder.glob("o322_council_votes_*.json")):
        for c in json.loads(path.read_text()):
            out.setdefault(c["id"], c["old"]["qmv"]["member_states_pct"])
    return out


def back_up(db, rows: list[dict], folder: Path) -> Path:
    """The rows and their records as they are now; read back before anything is written."""
    folder.mkdir(parents=True, exist_ok=True)
    saved = []
    for row in rows:
        records = [dict(r) for r in db.execute(text(
            "SELECT CAST(id AS text) AS id, mep_name, political_group, country, vote_choice, is_intention, "
            "CAST(created_at AS text) AS created_at FROM ep_roll_call_records "
            "WHERE vote_id = CAST(:id AS uuid)"), {"id": row["id"]}).mappings().all()]
        saved.append({**row, "records": records})
    path = folder / f"o323_council_votes_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(saved, ensure_ascii=False, indent=1))
    if json.loads(path.read_text()) != saved:
        raise RuntimeError(f"backup {path} does not read back: nothing written")
    return path


def write(db, row: dict, new: dict) -> bool:
    """One row and its records in one transaction; False if the row was written since it was read."""
    done = db.execute(text(
        "UPDATE ep_roll_call_votes SET votes_for = :f, votes_against = :a, votes_abstention = :ab, "
        "total_records = :n, country_breakdown = CAST(:new AS jsonb) "
        "WHERE id = CAST(:id AS uuid) AND country_breakdown = CAST(:old AS jsonb)"),
        {"id": row["id"], "f": new["votes_for"], "a": new["votes_against"], "ab": new["votes_abstention"],
         "n": new["total_records"], "new": json.dumps(new["country_breakdown"]),
         "old": json.dumps(row["country_breakdown"])}).rowcount
    if not done:
        db.rollback()
        return False
    db.execute(text("DELETE FROM ep_roll_call_records WHERE vote_id = CAST(:id AS uuid)"), {"id": row["id"]})
    for code, sign in new["records"]:
        db.execute(text(
            "INSERT INTO ep_roll_call_records (id, vote_id, mep_name, country, vote_choice, is_intention, "
            "created_at) VALUES (gen_random_uuid(), CAST(:v AS uuid), :n, :c, :s, false, now())"),
            {"v": row["id"], "n": EU27.get(code, code), "c": code, "s": sign})
    db.commit()
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="back up, then write")
    mode.add_argument("--read", metavar="FILE", help="PAID: read and save the readings; no database write")
    mode.add_argument("--dry-run", action="store_true")
    ap.add_argument("--from", dest="source", metavar="FILE", help="with --apply: use saved readings")
    ap.add_argument("--only-high", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--pause", type=float, default=1.0, help="seconds between PDF fetches")
    args = ap.parse_args(argv)
    if args.source and not args.apply:
        ap.error("--from goes with --apply")
    paid = bool(args.read) or (args.apply and not args.source)
    key = os.getenv("MISTRAL_API_KEY") or getattr(settings, "MISTRAL_API_KEY", None)
    if paid and not key:
        print("[ERROR] no MISTRAL_API_KEY: nothing read, nothing written")
        return 1
    if paid:
        engines = usable_engines(key)
        if not engines:
            print(f"[ERROR] this key lists none of {', '.join(ENGINES)}: nothing read, nothing written")
            return 1
        print(f"[INFO] models this key may call: {', '.join(engines)}")

    db = SessionLocal()
    try:
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))      # first statement of the transaction
        rows = _rows(db)
        total = len(rows)
        if args.source:
            readings = json.loads(Path(args.source).read_text())
            rows = [r for r in rows if r["vote_key"] in readings]
        rows = rows[:args.limit] if args.limit else rows
        db.rollback()                  # nothing held open across the slow part

        failed: list[str] = []
        if not args.source:
            readings, images = {}, 0
            for row in rows:
                state, png = _sheet(row["source_url"], args.pause)
                if state == "unfetched":
                    failed.append(row["vote_key"])
                if state != "image":
                    print(f"  {row['vote_key']:34s} {state}: left as it is")
                    continue
                images += 1
                if not paid:
                    print(f"  {row['vote_key']:34s} to read; stored {_tally(row)}")
                    continue
                vis = vision_extract(png, key, [], day=date.fromisoformat(row["vote_date"][:10]) if row.get("vote_date") else None)
                if not vis:
                    failed.append(row["vote_key"])
                    print(f"  {row['vote_key']:34s} no reading: left as it is")
                    continue
                readings[row["vote_key"]] = vis
                if args.read:          # saved as it goes: a paid reading is never lost to a later error
                    Path(args.read).write_text(json.dumps(readings, ensure_ascii=False, indent=1))
                elif args.apply:
                    Path(BACKUPS).mkdir(parents=True, exist_ok=True)
                    (BACKUPS / "o323_readings_last_run.json").write_text(json.dumps(readings, ensure_ascii=False))
            if not paid:
                low, high = estimate(images)
                print(f"[DRY-RUN] {len(rows)} of {total} Council votes looked at, {images} with a vote picture, "
                      f"{len(failed)} not fetched; {images} to {len(ENGINES) * images} paid calls, about USD {low} to {high}. "
                      f"No model called, nothing written")
                return 1 if failed else 0

        o322 = _o322(BACKUPS)
        planned = []
        for row in rows:
            vis = readings.get(row["vote_key"])
            if not vis:
                continue
            new = new_row(row, vis)
            left = args.only_high and vis["confidence"] != "high"
            print(diff_line(row, new, o322) + ("\n      --only-high: left as it is" if left else ""))
            if not left:
                planned.append((row, new))
        high = sum(1 for v in readings.values() if v["confidence"] == "high")
        print(f"[INFO] {len(readings)} reading(s): {high} match the printed totals, {len(readings) - high} "
              f"for review; {len(failed)} sheet(s) not read")
        if not args.apply:
            print("[OK] readings saved; nothing written to the database")
            return 1 if failed else 0

        skipped = []
        if planned:
            print(f"[INFO] backup: {back_up(db, [r for r, _ in planned], BACKUPS)}")
            db.rollback()
            for row, new in planned:
                if not write(db, row, new):
                    skipped.append(row["vote_key"])
        print(f"[{'ERROR' if skipped or failed else 'APPLIED'}] {len(planned) - len(skipped)} of {len(planned)} "
              f"row(s) written; written since they were read, so left: {', '.join(skipped) or 'none'}")
        return 1 if skipped or failed else 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
