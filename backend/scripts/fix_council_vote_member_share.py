#!/usr/bin/env python3.12
"""B097/O322: stored Council votes whose qmv.member_states_pct is not a share of Member States.

Re-derived from each row's own country_breakdown votes with the reader's rule (member_share).
No model is called. A row the rule does not change is not touched.

    python3.12 scripts/fix_council_vote_member_share.py            # dry run
    python3.12 scripts/fix_council_vote_member_share.py --apply    # backs the rows up first
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402
from services.scrapers.council_votes_client import member_share  # noqa: E402

BACKUPS = Path.home() / ".brubru_backups"      # outside the public repository


def changes(rows) -> list[dict]:
    out = []
    for row in rows:
        old = row["country_breakdown"] or {}
        votes, qmv = old.get("votes") or {}, old.get("qmv") or {}
        raw = qmv.get("member_states_pct")
        if not votes or raw is None:
            continue
        in_favour = sum(1 for v in votes.values() if v == "for")
        stored, confidence = member_share(raw, in_favour, len(votes))
        if stored is not None and str(stored) == str(float(raw)):
            continue
        new = {**old, "qmv": {**qmv, "member_states_pct": stored}, "confidence": confidence}
        out.append({"id": str(row["id"]), "vote_key": row["vote_key"], "old": old, "new": new})
    return out


def back_up(found: list[dict], folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"o322_council_votes_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(found, ensure_ascii=False, indent=1))
    if json.loads(path.read_text()) != found:
        raise RuntimeError(f"backup {path} does not read back: nothing written")
    return path


SUPERSEDED = ("[ERROR] superseded (B100, Victor 28 Dec 2026): this repair marks a row 'high' after checking only "
              "the printed in-favour count. Not run: scripts/reread_council_votes.py (O323) re-reads all "
              "Council votes against the sheet's four printed totals instead.")


def main(argv=None) -> int:
    """Refuses: Victor's decision of 28 Dec 2026 (B100). Nothing is read or written."""
    print(SUPERSEDED, flush=True)
    return 2


def _run(argv=None) -> int:
    """The repair as built (O322), kept for its tests only; main() no longer reaches it."""
    ap = argparse.ArgumentParser(description=__doc__.split("\\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    db = SessionLocal()
    try:
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))      # first statement of the transaction
        rows = db.execute(text("SELECT id, vote_key, country_breakdown FROM ep_roll_call_votes "
                               "WHERE level = 'council' ORDER BY vote_key")).mappings().all()
        found = changes(rows)
        for c in found:
            print(f"  {c['vote_key']:34s} {c['old']['qmv']['member_states_pct']} -> "
                  f"{c['new']['qmv']['member_states_pct']} ({c['old'].get('confidence')} -> {c['new']['confidence']})")
        if not args.apply:
            print(f"[DRY-RUN] {len(found)} of {len(rows)} Council votes would change; nothing written")
            return 0
        if not found:
            print("[OK] nothing to change")
            return 0
        print(f"[INFO] backup: {back_up(found, BACKUPS)}")
        written = 0
        for c in found:
            # Only the row as it was read: a row written since is left and counted.
            written += db.execute(text(
                "UPDATE ep_roll_call_votes SET country_breakdown = CAST(:new AS jsonb) "
                "WHERE id = CAST(:id AS uuid) AND country_breakdown = CAST(:old AS jsonb)"),
                {"id": c["id"], "new": json.dumps(c["new"]), "old": json.dumps(c["old"])}).rowcount
        db.commit()
        print(f"[APPLIED] {written} of {len(found)} row(s) rewritten")
        return 0 if written == len(found) else 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
