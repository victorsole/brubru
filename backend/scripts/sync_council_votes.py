"""
Sync Council of the EU legislative voting results into ep_roll_call_votes
(level='council') for the MEUB Votes "Council results" tab.

Work list: the voting-result sheets already held from the Council's public register
(institutional_publications, source consilium_register; 27 Dec 2026, no browser listing) that have no
tally yet. Per sheet: fetch the PDF -> page-1 text (procedure ref / act / configuration) + page-2 vote
picture -> machine reading into per-country votes,
checked against the sheet's own printed totals (votes stored only when they agree, else flagged
for review) -> store. The
source PDF URL is kept so the UI can link and verify. NO Anthropic.

Usage:
    python3.12 -m scripts.sync_council_votes                  # dry run: what would be read
    python3.12 -m scripts.sync_council_votes --apply --max 20
"""

import argparse
import os
import sys
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv()

import logging
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

from core.config import settings
from sqlalchemy import text
from core.database import SessionLocal
from api.v1._council_votes_from_register import _SHEETS, superseded
from models.ep_vote import EpVote, EpVoteRecord
from services.scrapers import council_vote_titles as titles
from services.scrapers.council_votes_client import (
    fetch_pdf, parse_pdf, set_deadline, vision_extract, stored_form, EU27,
)

# Council configuration -> short code (best-effort, for display/filter)
_CONFIG_CODE = {
    "general affairs": "GAC", "foreign affairs": "FAC", "economic and financial": "ECOFIN",
    "justice and home": "JHA", "agriculture and fisheries": "AGRIFISH", "environment": "ENVI",
    "competitiveness": "COMPET", "transport": "TTE", "employment": "EPSCO", "education": "EDUC",
}


def _config_code(raw):
    if not raw:
        return None
    low = raw.lower()
    for k, v in _CONFIG_CODE.items():
        if k in low:
            return v
    return raw[:20]


SINCE_DAYS = 120            # older sheets are read only when asked (--since-days): each read is a paid vision call
STALE_DAYS = 90             # no sheet this recent means the register collection has stopped
BUDGET_SECONDS = 600        # no sheet, retry or further model after this: the cron kills the job at 900 s
MAX_ATTEMPTS = 3            # an unreadable sheet is given up after this many readings, not paid for for ever

_ATTEMPTS = """coalesce((SELECT (p.extra_metadata->>'vote_read_attempts')::int FROM institutional_publications p
                 WHERE p.source_slug = 'consilium_register' AND p.external_id = s.external_id), 0)"""
_COUNT_ATTEMPT = """
    UPDATE institutional_publications SET extra_metadata = coalesce(extra_metadata, '{}'::jsonb)
           || jsonb_build_object('vote_read_attempts',
                                 coalesce((extra_metadata->>'vote_read_attempts')::int, 0) + 1,
                                 'vote_read_last', CAST(:day AS text))
     WHERE source_slug = 'consilium_register' AND external_id = :e"""


_SHORT_TITLE = "SELECT title FROM legislative_carriages WHERE oeil_procedure_ref = :p ORDER BY id LIMIT 1"


def work_list(db, since_days: int, today: date) -> tuple[list[dict], date | None]:
    """(sheets of the last `since_days` days with no tally yet, newest first; the newest sheet's date)."""
    newest = db.execute(text(f"SELECT max(published_date) AS newest FROM ({_SHEETS}) s")).scalar()
    rows = db.execute(text(f"""
        SELECT s.external_id, s.url, s.title, s.published_date FROM ({_SHEETS}) s
         WHERE s.published_date >= :since
           AND NOT EXISTS (SELECT 1 FROM ep_roll_call_votes v WHERE v.vote_key = 'council-' || s.external_id)
           AND {_ATTEMPTS} < {MAX_ATTEMPTS}
         ORDER BY s.published_date DESC, s.external_id DESC"""),
        {"since": today - timedelta(days=since_days)}).mappings()
    rows = [dict(r) for r in rows]
    # A sheet a revision replaces is not listed, so reading it would be paid for nothing.
    replaced = superseded(db.execute(text(f"SELECT s.external_id FROM ({_SHEETS}) s")).scalars())
    return [r for r in rows if r["external_id"] not in replaced], newest.date() if newest else None


def given_up(db, since_days: int, today: date) -> list[str]:
    """Sheets of the window with no tally that are no longer read."""
    return list(db.execute(text(f"""
        SELECT s.external_id FROM ({_SHEETS}) s
         WHERE s.published_date >= :since
           AND NOT EXISTS (SELECT 1 FROM ep_roll_call_votes v WHERE v.vote_key = 'council-' || s.external_id)
           AND {_ATTEMPTS} >= {MAX_ATTEMPTS}
         ORDER BY s.external_id"""), {"since": today - timedelta(days=since_days)}).scalars())


def main(argv=None, today: date | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--max", type=int, default=20)
    ap.add_argument("--since-days", type=int, default=SINCE_DAYS)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="read the pictures and store (default: list only)")
    mode.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    today = today or date.today()
    deadline = time.monotonic() + BUDGET_SECONDS
    left = 0
    reasons: list[str] = []

    mistral = os.getenv("MISTRAL_API_KEY") or getattr(settings, "MISTRAL_API_KEY", None)

    db = SessionLocal()
    added = unread = no_image = 0
    review: list[str] = []
    try:
        sheets, newest = work_list(db, args.since_days, today)
        dropped = given_up(db, args.since_days, today)
        if dropped:
            reasons.append(f"{len(dropped)} voting-result sheet(s) given up after "
                           f"{MAX_ATTEMPTS} unreadable readings: {', '.join(dropped[:10])}")
        stale = newest is None or (today - newest).days > STALE_DAYS
        print(f"[INFO] council votes: newest sheet {newest}, {len(sheets)} of the last {args.since_days} days "
              f"without a tally; this run takes {min(args.max, len(sheets))}")
        if stale:
            print(f"[ERROR] no voting-result sheet in {STALE_DAYS} days: the register collection has stopped")
        if not args.apply:
            print(f"[INFO] sample: {[s['external_id'] for s in sheets[:5]]}")
            if reasons:
                print(f"[SYNC_STATUS] degraded: {'; '.join(reasons)}")
            print("[OK] dry run: nothing read, nothing written")
            return 1 if stale else 0
        set_deadline(deadline)
        for done, sheet in enumerate(sheets[:args.max]):
            if time.monotonic() > deadline:
                left = len(sheets) - done
                break
            pdf = fetch_pdf(sheet["url"])
            if not pdf:
                unread += 1
                continue
            meta = parse_pdf(pdf)
            vis = None
            if meta["has_vote_image"]:
                answered: list = []
                vis = vision_extract(meta["vote_image"], mistral, answered,
                                     day=sheet["published_date"].date())
                if not vis:
                    unread += 1      # no row: the sheet is read again, up to MAX_ATTEMPTS
                    if answered:     # a service that did not reply is not the sheet's fault
                        db.execute(text(_COUNT_ATTEMPT), {"e": sheet["external_id"], "day": today.isoformat()})
                        db.commit()
                    continue
                if vis["confidence"] != "high":
                    review.append(sheet["external_id"])
            else:
                no_image += 1
            store = stored_form(vis)
            procedure = meta.get("procedure_ref")
            short = db.execute(text(_SHORT_TITLE), {"p": procedure}).scalar() if procedure else None
            note = meta.get("act_title") or sheet["title"]
            act_title = titles.readable_title(note, short, procedure) or sheet["title"]
            published = sheet["published_date"].date()
            met = titles.vote_day(meta.get("page_text") or "", published)
            config_raw = meta.get("config_raw")
            config = _config_code(config_raw)
            conf = store["breakdown"]["confidence"]
            tag = f"[{conf}]" if conf else "(no vote image)"
            print(f"  {sheet['external_id']:22s} {config or '-':8s} "
                  f"for={store['votes_for']} against={store['votes_against']} "
                  f"abs={store['votes_abstention']} {tag} model={store['breakdown']['vision_model']} :: {(act_title or '')[:46]}")
            vote = EpVote(
                id=uuid.uuid4(), vote_key=f"council-{sheet['external_id']}", level="council",
                procedure_ref=procedure,
                title=act_title, subject=config_raw,
                committee_code=config, vote_date=met or published, sitting_date=met,
                result="adopted", votes_for=store["votes_for"], votes_against=store["votes_against"],
                votes_abstention=store["votes_abstention"], vote_type="qmv",
                country_breakdown={**store["breakdown"], "meeting_no": meta.get("meeting_no"),
                                   "config": config_raw},
                total_records=len(store["records"]), source_url=sheet["url"],
            )
            db.add(vote)
            db.flush()
            for code, sign in store["records"]:
                db.add(EpVoteRecord(
                    id=uuid.uuid4(), vote_id=vote.id, mep_name=EU27.get(code, code),
                    country=code, political_group=None, vote_choice=sign, is_intention=False,
                ))
            db.commit()
            added += 1
    finally:
        set_deadline(None)
        db.close()
    if unread:
        reasons.append(f"{unread} sheet(s) not read")
    if left:
        reasons.append(f"time budget of {BUDGET_SECONDS} s reached, {left} sheet(s) left for the next run")
    if review:
        reasons.append(f"{len(review)} sheet(s) did not match their printed totals, "
                       f"votes withheld for review: {', '.join(review[:10])}")
    if reasons:
        print(f"[SYNC_STATUS] degraded: {'; '.join(reasons)}")
    print(f"[{'ERROR' if stale or (unread and not added) else 'OK'}] council votes: added={added} "
          f"unread={unread} no_image={no_image}")
    return 1 if stale or (unread and not added) else 0


if __name__ == "__main__":
    sys.exit(main())
