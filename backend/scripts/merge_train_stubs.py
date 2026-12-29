"""Merge Legislative Train stubs into the carriage that holds the procedure (B207, 29 Dec 2026).

The Train scraper left rows with no procedure reference (file_id is the Train page slug),
beside the OEIL-sourced row of the same file, so a search shows both and the full row has
no Train page. A merge moves every reference from the stub to the carriage, copies the
Train fields the carriage does not have, saves the stub to a backup file and deletes it.
Where both already hold the same unique key (a snapshot of the same day), the stub's row
is deleted instead, and saved in the same backup.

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

# Every column that points at a carriage, from the catalogue: its foreign keys, and the
# carriage_id columns that were never given one (file_journey_analyses).
REFERENCE_SQL = """
SELECT tc.table_name, kcu.column_name
  FROM information_schema.referential_constraints rc
  JOIN information_schema.table_constraints tc ON tc.constraint_name = rc.constraint_name
  JOIN information_schema.key_column_usage kcu ON kcu.constraint_name = rc.constraint_name
  JOIN information_schema.constraint_column_usage ccu ON ccu.constraint_name = rc.unique_constraint_name
 WHERE ccu.table_name = 'legislative_carriages'
 UNION
SELECT c.table_name, c.column_name
  FROM information_schema.columns c
  JOIN information_schema.tables t USING (table_schema, table_name)
 WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE'
   AND c.column_name IN ('carriage_id', 'legislative_carriage_id')
"""
# Every unique index of a table: its columns (NULL for an expression) and its predicate.
UNIQUE_SQL = """
SELECT t.relname AS table_name,
       array_agg(a.attname ORDER BY k.ord) AS columns,
       pg_get_expr(i.indpred, i.indrelid) AS predicate
  FROM pg_index i
  JOIN pg_class t ON t.oid = i.indrelid
  JOIN pg_namespace n ON n.oid = t.relnamespace AND n.nspname = 'public'
 CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY k(attnum, ord)
  LEFT JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
 WHERE i.indisunique
 GROUP BY i.indexrelid, t.relname, i.indpred, i.indrelid
"""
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


def catalogue(db) -> tuple[list, list]:
    """(references, unique keys) as the database declares them now."""
    references = [(r[0], r[1]) for r in db.execute(text(REFERENCE_SQL)).all()]
    keys = [(r[0], list(r[1]), r[2]) for r in db.execute(text(UNIQUE_SQL)).all()]
    return references, keys


def move_references(db, old, new, references: list, keys: list, write: bool = True) -> list:
    """Point every reference at `new`. Returns the rows deleted because the carriage
    already holds their unique key, as they were, for the backup. write=False only reads them."""
    ids = {"old": old, "new": new}
    deleted = []
    for table_name, column in references:
        for key_table, columns, predicate in keys:
            if key_table != table_name or column not in columns:
                continue
            if any(c is None for c in columns):
                raise RuntimeError(f"{table_name}: unique index on an expression, merge it by hand")
            held = f"(SELECT * FROM {table_name}{f' WHERE {predicate}' if predicate else ''}) AS t"
            same = "".join(f" AND t.{c} = {table_name}.{c}" for c in columns if c != column)
            clash = (f"{table_name}.{column} = :old{f' AND ({predicate})' if predicate else ''} "
                     f"AND EXISTS (SELECT 1 FROM {held} WHERE t.{column} = :new{same})")
            rows = db.execute(text(f"SELECT * FROM {table_name} WHERE {clash}"), ids).mappings().all()
            if rows:
                deleted += [{"table": table_name, "row": dict(r)} for r in rows]
                if write:
                    db.execute(text(f"DELETE FROM {table_name} WHERE {clash}"), ids)
        if write:
            db.execute(text(f"UPDATE {table_name} SET {column} = :new WHERE {column} = :old"), ids)
    return deleted


def merge(db, stub, target, references: list, keys: list) -> list:
    deleted = move_references(db, stub.id, target.id, references, keys)
    for field, value in train_changes(stub, target).items():
        setattr(target, field, value)
    db.delete(stub)
    return deleted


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
            references, keys = catalogue(db)
            for stub, target, _ in pairs if args.pair else []:
                deleted = move_references(db, stub.id, target.id, references, keys, write=False)
                if deleted:
                    print(f"    {stub.file_id}: {len(deleted)} colliding row(s) would be deleted: "
                          f"{sorted({d['table'] for d in deleted})}")
            print(f"\nDRY RUN: {len(pairs)} merge(s) {'given' if args.pair else 'proposed'}; nothing written")
            return 0
        references, keys = catalogue(db)
        saved = {"carriages": [backup(stub) for stub, _, _ in pairs], "rows": []}
        for stub, target, _ in pairs:
            saved["rows"] += merge(db, stub, target, references, keys)
        folder = Path(args.backup_dir)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"carriage_stubs_merged_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.json"
        path.write_text(json.dumps(saved, default=str, ensure_ascii=False))
        db.commit()  # after the backup is on disk
        print(f"\nAPPLY: merged {len(pairs)} stub(s); deleted rows saved in {path}")
        return 0 if len(pairs) == len(args.pair) else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
