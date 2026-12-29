"""Merge Legislative Train stubs into the carriage that holds the procedure (B207, 29 Dec 2026).

The Train scraper left rows with no procedure reference (file_id is the Train page slug),
beside the OEIL-sourced row of the same file, so a search shows both and the full row has
no Train page. A merge moves every reference from the stub to the carriage, copies the
Train fields the carriage does not have, saves the stub to a backup file and deletes it.

Nothing on the stub names the procedure, so the only evidence is the title. A Parliament
resolution or own-initiative report on a subject is not the Commission file the stub
stands for, so INI, INL and RSP rows are never proposed. The dry run proposes; --apply writes ONLY the pairs given with --pair, after a person has read them.

Run:  python3.12 scripts/merge_train_stubs.py                                   # proposals
      python3.12 scripts/merge_train_stubs.py --pair 'crypto-assets-1=2020/0265(COD)'
      python3.12 scripts/merge_train_stubs.py --pair 'SLUG=REF' --apply
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal, engine  # noqa: E402
from models.legislative_train import CarriageSourceEnum, LegislativeCarriage  # noqa: E402

# Every foreign key into legislative_carriages (read from the catalogue on 29 Dec 2026).
REFERENCES = (
    ("amendments", "carriage_id"), ("carriage_status_history", "carriage_id"),
    ("commission_documents", "legislative_carriage_id"), ("committee_work_items", "legislative_carriage_id"),
    ("ep_roll_call_votes", "carriage_id"), ("file_position_snapshots", "carriage_id"),
    ("oj_entries", "carriage_id"), ("plenary_tabled_texts", "legislative_carriage_id"),
    ("procedure_snapshots", "carriage_id"), ("resolution_to_legislation", "carriage_id"),
    ("texts_adopted", "legislative_carriage_id"), ("user_carriage_tracks", "carriage_id"),
)
TRAIN_FIELDS = ("legislative_train_url", "legislative_train_summary", "legislative_train_updated_at",
                "train_id", "package_id", "package_slug", "spotlight_tags", "related_themes",
                "ec_priority_ids")

_LEAD = re.compile(
    r"^(amended )?proposal for an? (council |commission )?(implementing |delegated )?"
    r"(regulation|directive|decision|recommendation)( of the european parliament and of the council)?"
    r"( of the council)?( (on|concerning|establishing|laying down))?\b")
_STOP = frozenset("a an and as at by for from in into of on or the to with their its eu european union "
                  "regulation directive decision proposal".split())
# A title that changes an act is never the same file as one that does not.
_AMENDS = frozenset(("amend", "revis", "recas", "repea", "exten"))
# Parliament's own files.
_OWN_INITIATIVE = re.compile(r"\((INI|INL|RSP)\)$")


def stems(title: str) -> frozenset:
    words = re.findall(r"[a-z0-9]+", _LEAD.sub(" ", (title or "").lower().strip()))
    return frozenset(w if w.isdigit() else w[:5] for w in words if w not in _STOP)


def forms(title: str | None) -> list:
    """A title as written, without a "Subject:" prefix and without a closing (ACRONYM)."""
    if not title:
        return []
    bare = re.sub(r"\s*\([^()]{2,20}\)\s*$", "", title)
    return [f for f in {title, bare, bare.split(": ", 1)[-1]} if stems(f)]


def score(stub_title: str, title: str) -> str | None:
    """"same words", "near" or None."""
    best = None
    for other in forms(title):
        a, b = stems(stub_title), stems(other)
        if (a & _AMENDS) != (b & _AMENDS) or {w for w in a if w.isdigit()} != {w for w in b if w.isdigit()}:
            continue
        if a == b and len(a) >= 2:
            return "same words"
        if len(a & b) >= 4 and len(a & b) / len(a | b) >= 0.8:
            best = "near"
    return best


def propose(stubs: list, targets: list) -> list:
    """(stub, target, how) where exactly one carriage matches at the best level."""
    index: dict = {}
    for t in targets:
        if _OWN_INITIATIVE.search(t.oeil_procedure_ref or ""):
            continue
        for title in (t.title, t.description):
            for form in forms(title):
                for stem in stems(form):
                    index.setdefault(stem, {})[t.id] = t
    out = []
    for stub in stubs:
        near: dict = {}
        for stem in stems(stub.title):
            near.update(index.get(stem, {}))
        found: dict = {"same words": [], "near": []}
        for t in near.values():
            hows = {score(stub.title, title) for title in (t.title, t.description)}
            for how in ("same words", "near"):
                if how in hows:
                    found[how].append(t)
                    break
        for how in ("same words", "near"):
            if found[how]:
                if len(found[how]) == 1:
                    out.append((stub, found[how][0], how))
                break
    return out


def train_changes(stub, target) -> dict:
    """The Train fields the carriage takes from the stub: only where it has nothing."""
    values = {f: getattr(stub, f) for f in TRAIN_FIELDS}
    if not values["legislative_train_url"] and "/legislative-train/" in (stub.url or ""):
        values["legislative_train_url"] = stub.url
    return {f: v for f, v in values.items() if v not in (None, "", []) and getattr(target, f) in (None, "", [])}


def backup(stub) -> dict:
    return {c.name: getattr(stub, c.name) for c in LegislativeCarriage.__table__.columns}


def merge(db, stub, target) -> None:
    ids = {"old": stub.id, "new": target.id}
    # One track per user and file: drop the stub's where the user already tracks the carriage.
    db.execute(text("DELETE FROM user_carriage_tracks s WHERE s.carriage_id = :old AND EXISTS (SELECT 1 FROM "
                    "user_carriage_tracks t WHERE t.carriage_id = :new AND t.user_id = s.user_id)"), ids)
    for table_name, column in REFERENCES:
        db.execute(text(f"UPDATE {table_name} SET {column} = :new WHERE {column} = :old"), ids)
    for field, value in train_changes(stub, target).items():
        setattr(target, field, value)
    db.delete(stub)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pair", action="append", default=[], metavar="SLUG=REF", help="repeatable")
    ap.add_argument("--apply", action="store_true", help="merge the given pairs (default: dry-run)")
    ap.add_argument("--backup-dir", default=str(Path.home() / ".brubru_tools" / "backups"))
    args = ap.parse_args(argv)
    if args.apply and not args.pair:
        ap.error("--apply needs --pair: a title match is a proposal, not evidence enough to delete a row")
    engine.echo = False

    db = SessionLocal()
    try:
        C = LegislativeCarriage
        no_ref = (C.oeil_procedure_ref.is_(None)) | (C.oeil_procedure_ref == "")
        stubs = db.query(C).filter(C.source == CarriageSourceEnum.LEGISLATIVE_TRAIN, no_ref)
        if args.pair:
            pairs = []
            for pair in args.pair:
                slug, _, ref = pair.partition("=")
                stub = stubs.filter(C.file_id == slug).first()
                matches = db.query(C).filter(C.oeil_procedure_ref == ref).all()
                if stub is None or len(matches) != 1:
                    print(f"[SKIP] {pair}: {'no such stub' if stub is None else f'{len(matches)} carriages hold {ref!r}'}")
                    continue
                pairs.append((stub, matches[0], "given"))
        else:
            every_stub = stubs.all()
            pairs = propose(every_stub, db.query(C).filter(~no_ref).all())
            print(f"{len(every_stub)} stub(s) with no procedure reference")

        for stub, target, how in pairs:
            print(f"[{how}] {stub.file_id}\n    stub: {stub.title[:150]}\n    into: {target.oeil_procedure_ref} "
                  f"{target.title[:130]}\n    takes: {sorted(train_changes(stub, target))}")

        if not args.apply:
            print(f"\nDRY RUN: {len(pairs)} merge(s) {'given' if args.pair else 'proposed'}; nothing written")
            return 0
        folder = Path(args.backup_dir)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"carriage_stubs_merged_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.json"
        path.write_text(json.dumps([backup(stub) for stub, _, _ in pairs], default=str, ensure_ascii=False))
        for stub, target, _ in pairs:
            merge(db, stub, target)
        db.commit()
        print(f"\nAPPLY: merged {len(pairs)} stub(s); deleted rows saved in {path}")
        return 0 if len(pairs) == len(args.pair) else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
