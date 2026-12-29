"""
List every legislative_carriages row whose title disagrees with OEIL's (B190). Dry by default.

No scheduled job rewrites the title of a row that exists: it is set when the row is created
(OEIL and EUR-Lex feed syncs, sync_oeil_carriages_from_procedures, a user tracking a file) and
changed only by hand. Short names from the Legislative Train are wanted, so a title is listed
only when it shares under half of its words with OEIL's.

OEIL's title is read from oeil_procedures (kept by scripts/sync_oeil_procedures.py); for a file
not held there, from the procedure page, one request a second, honest User-Agent. A wall stops
the reading (D12) and the report says how far it got.

    python3.12 -m scripts.check_carriage_titles_against_oeil --out /tmp/titles.tsv --cache /tmp/oeil.json
    python3.12 -m scripts.check_carriage_titles_against_oeil --apply --only "YYYY/NNNN(COD)"

--apply writes only the files named with --only: there is no write-them-all.
A disagreement can mean the procedure number is the wrong one, not the title (a right name filed
under another number): read both on OEIL before naming a file.
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv()

import logging
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

from sqlalchemy import text

from core.database import SessionLocal
from services.scrapers.council_vote_titles import _stems
from services.scrapers.oeil_probe import OeilProber, ProbeBlocked

_ROWS = """SELECT CAST(id AS text) AS id, oeil_procedure_ref AS ref, title, description
             FROM legislative_carriages
            WHERE oeil_procedure_ref ~ '^[0-9]{4}/[0-9]{4}\\([A-Z]+\\)$' ORDER BY oeil_procedure_ref, id"""
_HELD = "SELECT procedure_ref, title FROM oeil_procedures WHERE title IS NOT NULL AND title <> ''"
_UPDATE = """UPDATE legislative_carriages SET title = :title, description = :description,
                    last_updated = now() WHERE id = CAST(:id AS uuid)"""
_PLACEHOLDER = re.compile(r"^\s*(?:Procedure File\s*:|Procedure \d{4}/|CELEX\s*:)", re.I)


def verdict(title: str, oeil_title: str) -> str:
    """'placeholder', 'agrees', 'partly' (under half the words shared) or 'different' (none)."""
    if _PLACEHOLDER.match(title or ""):
        return "placeholder"
    ours, theirs = _stems(title or ""), _stems(oeil_title)
    if not ours or not theirs:
        same = " ".join((title or "").lower().split()) == " ".join(oeil_title.lower().split())
        return "agrees" if same else "partly"
    shared = len(ours & theirs)
    if not shared:
        return "different"
    return "agrees" if shared * 2 >= min(len(ours), len(theirs)) else "partly"


def read_missing(refs: list, cache: dict, prober, save=lambda: None) -> str | None:
    """OEIL's title for each ref into `cache` (None: OEIL has no such file). Returns why it stopped."""
    for done, ref in enumerate(refs):
        try:
            res = prober.probe(ref)
        except ProbeBlocked as e:
            return f"{e} ({len(refs) - done} file(s) not read)"
        cache[ref] = res.record.get("title") if res.kind == "hit" else None
        if done % 50 == 49:
            save()
            print(f"[INFO] {done + 1}/{len(refs)} read", flush=True)
    return None


def main(argv=None, prober=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write the files named with --only")
    ap.add_argument("--only", action="append", default=[], metavar="REF")
    ap.add_argument("--out", help="write the listed rows here (tab-separated)")
    ap.add_argument("--cache", help="keep the titles read from OEIL here, to resume")
    ap.add_argument("--pace", type=float, default=1.0)
    args = ap.parse_args(argv)
    if args.apply and not args.only:
        ap.error("--apply needs --only: name the files to correct")

    db = SessionLocal()
    try:
        rows = [dict(r) for r in db.execute(text(_ROWS)).mappings()]
        held = {r["procedure_ref"]: r["title"] for r in db.execute(text(_HELD)).mappings()}
    finally:
        db.close()                                # nothing is held open while OEIL is read
    if args.only:
        rows = [r for r in rows if r["ref"] in args.only]

    cache = {}
    if args.cache and Path(args.cache).exists():
        cache = json.loads(Path(args.cache).read_text())
    save = lambda: args.cache and Path(args.cache).write_text(json.dumps(cache, ensure_ascii=False))
    missing = sorted({r["ref"] for r in rows} - set(held) - set(cache))
    print(f"[INFO] {len(rows)} carriages with a procedure; {len(missing)} file(s) to read on OEIL", flush=True)
    stopped = None
    if missing:
        # No retry on 429 or 5xx: a refusal stops the reading.
        stopped = read_missing(missing, cache, prober or OeilProber(pace=args.pace, retry_delays=()), save)
        save()

    counts = {"agrees": 0, "partly": 0, "different": 0, "placeholder": 0, "not on OEIL": 0, "not read": 0}
    listed = []
    for r in rows:
        ref = r["ref"]
        oeil = held.get(ref) or cache.get(ref)
        if not oeil:
            counts["not on OEIL" if ref in cache else "not read"] += 1
            continue
        kind = verdict(r["title"], oeil)
        counts[kind] += 1
        if kind != "agrees":
            listed.append({**r, "kind": kind, "oeil": oeil})

    if args.out:
        Path(args.out).write_text("".join(
            f"{x['kind']}\t{x['ref']}\t{x['id']}\t{' '.join((x['title'] or '').split())}\t{x['oeil']}\n"
            for x in sorted(listed, key=lambda x: (x["kind"], x["ref"]))))
    if args.only:
        for x in listed:
            # The description is replaced only when it too is about something else.
            described = verdict(x["description"] or "", x["oeil"]) in ("agrees",)
            new = {"id": x["id"], "title": x["oeil"],
                   "description": x["description"] if described else x["oeil"]}
            print(f"--- {x['ref']}\n  title before: {x['title']}\n  title after:  {new['title']}\n"
                  f"  description before: {(x['description'] or '')[:200]}\n"
                  f"  description after:  {(new['description'] or '')[:200]}")
            if args.apply:
                db = SessionLocal()
                try:
                    db.execute(text(_UPDATE), new)
                    db.commit()
                finally:
                    db.close()
    if stopped:
        print(f"[SYNC_STATUS] degraded: OEIL reading stopped: {stopped}")
    print(f"[{'OK' if not stopped else 'INCOMPLETE'}] " + ", ".join(f"{k}: {v}" for k, v in counts.items())
          + ("" if args.apply else " (dry run, nothing written)"))
    return 1 if stopped else 0


if __name__ == "__main__":
    sys.exit(main())
