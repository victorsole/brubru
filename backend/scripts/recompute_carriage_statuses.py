#!/usr/bin/env python3.12
"""
One-off (B224, 29 Dec 2026): recompute every stored carriage status with the current rule.

The scheduled writers only ever advance a status, so files the old rule put at CLOSE_TO_ADOPTION
on a committee vote alone never come back by themselves. This moves a row when the rule proves a
later status, or when a CLOSE_TO_ADOPTION is no longer proved. Nothing else is lowered: the other
statuses' rule did not change, and stored events may be incomplete. Blocked, withdrawn and rejected are
left; a Status line that says rejected moves a row there (migration 404 first).

"set by train": the row came from the Legislative Train scraper, which writes a status only when it
inserts a row and now maps its "close to adoption" to tabled. "rule": every other row.

With --apply the old values are written to a file first; the statuses and the trackers' notification
baseline then change in one transaction, so no tracker is told about a correction.

    python3.12 scripts/recompute_carriage_statuses.py               # dry run, read only
    python3.12 scripts/recompute_carriage_statuses.py --out changes.tsv
    python3.12 scripts/recompute_carriage_statuses.py --apply
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import pathlib
import re
import sys

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT / "backend"))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from services.scrapers.oeil_procedure_parser import STATUS_RANK, infer_carriage_status  # noqa: E402

BACKUP_DIR = _REPO_ROOT / "docs" / "data_quality" / "backups"  # docs/ is not in git
_READ = text(r"""
    SELECT c.id::text AS id, c.oeil_procedure_ref AS ref, c.current_status::text AS status,
           c.source::text AS source, c.oeil_key_events AS events, c.last_updated,
           COALESCE(p.oeil_status,
                    substring(c.oeil_text_body from 'Status\s+(Procedure rejected|Procedure completed|Procedure lapsed or withdrawn|Awaiting Parliament.s vote)'))
               AS oeil_status,
           p.key_events AS procedure_events,
           (SELECT count(*) FROM user_carriage_tracks t
             WHERE t.carriage_id = c.id AND t.archived_at IS NULL) AS tracks
      FROM legislative_carriages c
      LEFT JOIN oeil_procedures p ON p.procedure_ref = c.oeil_procedure_ref
""")


def _types(events, key: str) -> list:
    return [e.get(key) for e in (events or []) if isinstance(e, dict)]


def plan(rows) -> tuple[list, collections.Counter]:
    """The changes, and why every other row was left."""
    changes, left = [], collections.Counter()
    for r in rows:
        stored = (r["status"] or "").lower()
        own = _types(r["events"], "event_type")
        events = own + _types(r["procedure_events"], "event")
        stage = r["oeil_status"]
        if stored not in STATUS_RANK:
            left["blocked, withdrawn or rejected"] += 1
            continue
        if not r["ref"] or not events:
            left["no reference or no events: " + stored] += 1
            continue
        new = infer_carriage_status(events, stage, procedure_ref=r["ref"])
        if "lapsed or withdrawn" in (stage or "").lower():
            new = "withdrawn"
        if new == "adopted" and not stage:
            left["plenary voted but OEIL Status not stored, so not marked adopted: " + stored] += 1
            continue
        if new == stored:
            left["already right"] += 1
            continue
        if new is None:
            left["rule proves nothing: " + stored] += 1
            continue
        up = STATUS_RANK.get(new, -1) > STATUS_RANK[stored]
        outside = new in ("withdrawn", "rejected")
        if not up and not outside and stored != "close_to_adoption":
            left["stored further along, not lowered: " + stored] += 1
            continue
        origin = "train" if (r["source"] or "").upper() == "LEGISLATIVE_TRAIN" else "rule"
        kind = re.search(r"\(([A-Z]{3})\)", r["ref"])
        changes.append({"id": r["id"], "ref": r["ref"], "type": kind.group(1) if kind else "-",
                        "old": stored, "new": new, "origin": origin, "tracks": r["tracks"],
                        "direction": new if outside else ("up" if up else "down")})
    return changes, left


def report(changes, left) -> None:
    table = collections.Counter((c["type"], c["old"], c["new"], c["origin"]) for c in changes)
    tracks = collections.Counter()
    for c in changes:
        tracks[(c["type"], c["old"], c["new"], c["origin"])] += c["tracks"]
    print(f"{'type':5} {'from':22} {'to':18} {'set by':6} {'files':>5} {'tracks':>6}")
    for key, n in sorted(table.items()):
        print(f"{key[0]:5} {key[1]:22} {key[2]:18} {key[3]:6} {n:5} {tracks[key]:6}")
    by = collections.Counter(c["direction"] for c in changes)
    print(f"[INFO] changes={len(changes)} up={by['up']} down={by['down']} withdrawn={by['withdrawn']} rejected={by['rejected']} "
          f"to adopted={sum(c['new'] == 'adopted' for c in changes)}")
    for reason, n in sorted(left.items()):
        print(f"[INFO] left: {reason}: {n}")


def apply(engine, rows, changes, backup_dir: pathlib.Path) -> int:
    """Back up, then statuses and notification baselines in one transaction."""
    if not changes:
        return 0
    ids = {c["id"] for c in changes}
    backup_dir.mkdir(parents=True, exist_ok=True)
    path = backup_dir / f"carriage_status_{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}.json"
    with engine.begin() as conn:
        tracks = conn.execute(text(
            "SELECT id::text AS id, carriage_id::text AS carriage_id, last_notified_status "
            "FROM user_carriage_tracks WHERE carriage_id::text = ANY(:ids)"), {"ids": sorted(ids)}).mappings().all()
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"carriages": [{"id": r["id"], "ref": r["ref"], "status": r["status"],
                                      "last_updated": str(r["last_updated"])} for r in rows if r["id"] in ids],
                       "tracks": [dict(t) for t in tracks]}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        written = 0
        for c in changes:
            # only a row that still holds the status the plan read
            done = conn.execute(text(
                "UPDATE legislative_carriages SET current_status = :new, last_updated = now() "
                "WHERE id::text = :id AND current_status::text = :old"),
                {"new": c["new"].upper(), "old": c["old"].upper(), "id": c["id"]}).rowcount
            if done:
                written += 1
                conn.execute(text(
                    "UPDATE user_carriage_tracks SET last_notified_status = :new "
                    "WHERE carriage_id::text = :id AND last_notified_status IS NOT NULL"),
                    {"new": c["new"].upper(), "id": c["id"]})
    print(f"[OK] {written} of {len(changes)} statuses written; backup {path}")
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--out", type=pathlib.Path, help="write every change as TSV")
    args = parser.parse_args()
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    engine = create_engine(url.replace("postgresql://", "postgresql+psycopg2://"), poolclass=NullPool)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("SET default_transaction_read_only = on"))
        rows = [dict(r) for r in conn.execute(_READ).mappings().all()]
    changes, left = plan(rows)
    print(f"[INFO] {len(rows)} carriages read" + ("" if args.apply else " (DRY RUN)"))
    report(changes, left)
    if args.out:
        columns = ["ref", "type", "old", "new", "origin", "direction", "tracks"]
        args.out.write_text("\n".join(["\t".join(columns)] + [
            "\t".join(str(c[k]) for k in columns) for c in sorted(changes, key=lambda c: (c["type"], c["ref"]))]) + "\n",
            encoding="utf-8")
    if args.apply:
        apply(engine, rows, changes, BACKUP_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
