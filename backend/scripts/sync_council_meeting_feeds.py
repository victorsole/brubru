"""European Council, Euro Summit and Eurogroup meetings, from the Council's own meeting feeds.

Why (16 Dec 2026): /euco-meetings and /eurogroup-meetings served 4 and 5 meetings that a browser scrape
wrote once, on 5 June 2026. The European Council of 16 December 2026 was still listed on the 17th and the
Special European Council of 26-27 November was missing.

The Council publishes one meetings feed per body: www.consilium.europa.eu/en/rss/meetings.ashx?cat=euco,
euros and eurog. Plain XML, reachable from Railway (the meeting pages are not: they answer a browser
check), each listing every meeting to come and the latest past ones, 50 at most (16 Dec 2026: European
Council back to 30 May 2022, Eurogroup to 13 March 2023, Euro Summit all 23 since 2015). Three requests a run.

Each item carries the Council's page id (guid), which stays when a meeting moves: the European Council of
17-18 December 2026 became 16 December under the same id. So the row is keyed on (body, guid), and a move
updates it. A meeting the feed stops listing inside the span it still covers was cancelled or replaced: its
row is marked removed (removed_at), never deleted. One older than the feed's oldest item only fell off the
end of the list and stays as it is.

The first run also gives each meeting the id it had in council_register_items, the table the routes read
until now, so an id a client kept still opens the same meeting (old_ids).

Usage (from backend/):
    python3.12 scripts/sync_council_meeting_feeds.py              # dry run: read the feeds, print the plan
    python3.12 scripts/sync_council_meeting_feeds.py --apply
    python3.12 scripts/sync_council_meeting_feeds.py --files DIR  # read euco.xml, euros.xml, eurog.xml from DIR
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.ingest_transparency_meetings import get_env  # noqa: E402
from services.retention import FLOOR  # noqa: E402

FEED_URL = "https://www.consilium.europa.eu/en/rss/meetings.ashx?cat={cat}"
USER_AGENT = "Mozilla/5.0 (compatible; Brubru/1.0; +https://brubru.beresol.eu)"
# body -> (feed category, the path segment of its meeting pages, the content type its old rows carry)
BODIES: Dict[str, tuple] = {
    "european_council": ("euco", "european-council", "euco_meeting"),
    "euro_summit": ("euros", "euro-summit", None),
    "eurogroup": ("eurog", "eurogroup", "eurogroup_meeting"),
}
_LINK_RE = re.compile(r"^https://www\.consilium\.europa\.eu/en/meetings/([a-z-]+)/(\d{4})/(\d{2})/(\d{2})(?:-(\d{2}))?/$")
_ATOM_UPDATED = "{http://www.w3.org/2005/Atom}updated"
FIELDS = ("title", "summary", "start_date", "end_date", "public_url", "feed_url")
# A feed listing fewer items than this is read as cut short, not as meetings cancelled.
MIN_ITEMS = 10
# Old rows are matched to a meeting of the same body this many days away at most (a meeting moved).
OLD_ROW_DAYS = 3


def span(year: int, month: int, day: int, last: Optional[str]) -> tuple:
    """(first day, last day or None) from a meeting address. '30-01' runs into the next month."""
    start = dt.date(year, month, day)
    if not last:
        return start, None
    end = dt.date(year, month, int(last))
    if end < start:
        y, m = (year + 1, 1) if month == 12 else (year, month + 1)
        end = dt.date(y, m, int(last))
    return start, (end if end != start else None)


def parse_feed(data: bytes, body: str) -> List[dict]:
    """The feed's meetings as rows. Raises ValueError on anything that is not this feed."""
    cat, segment, _ = BODIES[body]
    root = ET.fromstring(data)
    if root.tag != "rss":
        raise ValueError(f"{cat}: not an RSS document (<{root.tag}>)")
    rows, seen = [], set()
    for item in root.iter("item"):
        guid_text = (item.findtext("guid") or "").strip()
        link = (item.findtext("link") or "").strip()
        m = _LINK_RE.match(link)
        if not guid_text.isdigit() or not m or m.group(1) != segment:
            raise ValueError(f"{cat}: an item this job cannot read (guid {guid_text!r}, link {link!r})")
        guid = int(guid_text)
        if guid in seen:
            raise ValueError(f"{cat}: guid {guid} listed twice")
        seen.add(guid)
        start, end = span(int(m.group(2)), int(m.group(3)), int(m.group(4)), m.group(5))
        stamp = (item.findtext(_ATOM_UPDATED) or "")[:10]
        if stamp and stamp != start.isoformat():
            # They agreed on all 123 items on 16 Dec 2026. The address wins: it is the meeting's page.
            print(f"[WARN] {cat}: guid {guid} dated {stamp} in the feed but {start} in its address; the address kept")
        title = " ".join((item.findtext("title") or "").split())
        if not title:
            raise ValueError(f"{cat}: guid {guid} has no title")
        rows.append({"body": body, "guid": guid, "title": title,
                     "summary": " ".join((item.findtext("description") or "").split()) or None,
                     "start_date": start, "end_date": end, "public_url": link,
                     "feed_url": FEED_URL.format(cat=cat)})
    return rows


def plan_changes(fresh: Dict[str, List[dict]], held: Dict[str, Dict[int, dict]]) -> dict:
    """What to write, per body read this run. `held` maps body -> guid -> stored row."""
    plan = {"inserts": [], "updates": [], "removed": [], "restored": 0, "unchanged": 0, "fell_off": 0}
    for body, rows in fresh.items():
        stored = held.get(body, {})
        listed = {r["guid"] for r in rows}
        oldest = min(r["start_date"] for r in rows)
        for r in rows:
            old = stored.get(r["guid"])
            if old is None:
                plan["inserts"].append(r)
                continue
            changes = {f: r[f] for f in FIELDS if old.get(f) != r[f]}
            if old.get("removed_at") is not None:
                changes["removed_at"] = None
                plan["restored"] += 1
            if changes:
                plan["updates"].append((old["id"], changes))
            else:
                plan["unchanged"] += 1
        for guid, old in stored.items():
            if guid in listed or old.get("removed_at") is not None:
                continue
            if old["start_date"] >= oldest:
                plan["removed"].append(old["id"])
            else:
                plan["fell_off"] += 1
    return plan


def match_old_rows(old_rows: List[dict], meetings: List[dict]) -> Dict[str, str]:
    """old row id -> meeting id: the meeting at the same address, else the meeting of the same body
    nearest the old date, within OLD_ROW_DAYS (the European Council stored on 17 December is the one
    held on the 16th; the one stored on 15 October is the 15-16 October summit, not the Tripartite
    Social Summit of the 14th). An old row with no such meeting, or two equally near, is left unmatched."""
    out = {}
    for o in old_rows:
        same_body = [m for m in meetings if m["body"] == o["body"]]
        exact = [m for m in same_body if m["public_url"] == o["public_url"]]
        if len(exact) == 1:
            out[o["id"]] = exact[0]["id"]
            continue
        if o["document_date"] is None:
            continue
        near = [m for m in same_body if abs((m["start_date"] - o["document_date"]).days) <= OLD_ROW_DAYS]
        if not near:
            continue
        best = min(abs((m["start_date"] - o["document_date"]).days) for m in near)
        nearest = [m for m in near if abs((m["start_date"] - o["document_date"]).days) == best]
        if len(nearest) == 1:
            out[o["id"]] = nearest[0]["id"]
    return out


def _get(url: str, timeout: int = 60) -> bytes:
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001 - retried, then raised
            last = e
            time.sleep(5 * (attempt + 1))
    raise last


def read_held(conn) -> Dict[str, Dict[int, dict]]:
    with conn.cursor() as cur:
        cur.execute(f"SELECT id::text, body, guid, removed_at, {', '.join(FIELDS)} FROM council_feed_meetings")
        cols = [d[0] for d in cur.description]
        held: Dict[str, Dict[int, dict]] = {}
        for row in cur.fetchall():
            r = dict(zip(cols, row))
            held.setdefault(r["body"], {})[r["guid"]] = r
    return held


def unmatched_old_rows(conn) -> List[dict]:
    """council_register_items meeting rows whose id no meeting carries yet."""
    types = {ct: body for body, (_, _, ct) in BODIES.items() if ct}
    with conn.cursor() as cur:
        cur.execute("""SELECT c.id::text, c.content_type, c.document_date, c.public_url FROM council_register_items c
                       WHERE c.content_type = ANY(%s)
                         AND NOT EXISTS (SELECT 1 FROM council_feed_meetings f WHERE c.id = ANY(f.old_ids))""",
                    (list(types),))
        return [{"id": i, "body": types[ct], "document_date": d, "public_url": u} for i, ct, d, u in cur.fetchall()]


def apply_plan(conn, plan: dict) -> dict:
    with conn.cursor() as cur:
        for r in plan["inserts"]:
            cur.execute(f"""INSERT INTO council_feed_meetings (body, guid, {', '.join(FIELDS)})
                            VALUES (%s, %s, {', '.join(['%s'] * len(FIELDS))})""",
                        (r["body"], r["guid"], *(r[f] for f in FIELDS)))
        for row_id, changes in plan["updates"]:
            sets = ", ".join(f"{k} = %s" for k in changes)
            cur.execute(f"UPDATE council_feed_meetings SET {sets}, scraped_at = now() WHERE id = %s",
                        (*changes.values(), row_id))
        if plan["removed"]:
            cur.execute("UPDATE council_feed_meetings SET removed_at = now() WHERE id = ANY(%s::uuid[])",
                        (plan["removed"],))
    return {"inserted": len(plan["inserts"]), "updated": len(plan["updates"]), "removed": len(plan["removed"])}


def link_old_rows(conn) -> int:
    old = unmatched_old_rows(conn)
    if not old:
        return 0
    with conn.cursor() as cur:
        cur.execute("SELECT id::text, body, start_date, public_url FROM council_feed_meetings WHERE removed_at IS NULL")
        meetings = [dict(zip(("id", "body", "start_date", "public_url"), r)) for r in cur.fetchall()]
        pairs = match_old_rows(old, meetings)
        for old_id, meeting_id in pairs.items():
            cur.execute("UPDATE council_feed_meetings SET old_ids = array_append(old_ids, %s::uuid) WHERE id = %s",
                        (old_id, meeting_id))
    left = len(old) - len(pairs)
    if left:
        print(f"[WARN] {left} of {len(old)} old meeting rows match no meeting: their ids will answer 404")
    return len(pairs)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--files", help="read euco.xml, euros.xml and eurog.xml from this folder instead of downloading")
    ap.add_argument("--max-removed", type=int, default=5,
                    help="stop if more meetings would be marked removed than this (a feed gone wrong)")
    args = ap.parse_args(argv)

    fresh: Dict[str, List[dict]] = {}
    for body, (cat, _, _) in BODIES.items():
        data = (Path(args.files) / f"{cat}.xml").read_bytes() if args.files else _get(FEED_URL.format(cat=cat))
        try:
            rows = parse_feed(data, body)
        except (ValueError, ET.ParseError) as e:
            print(f"[FATAL] {e}")
            return 1
        if len(rows) < MIN_ITEMS:
            print(f"[FATAL] {cat}: {len(rows)} meetings listed (at least {MIN_ITEMS} expected): a feed cut short?")
            return 1
        # Brubru keeps nothing before the retention floor (services/retention.py deletes it): a meeting the
        # feed still lists from before then (the Euro Summits of 2015-2018) is not written, or it would be
        # written and deleted again every day.
        kept = [r for r in rows if r["start_date"] >= dt.date.fromisoformat(FLOOR)]
        print(f"[INFO] {cat}: {len(rows)} meetings, {min(r['start_date'] for r in rows)} to "
              f"{max(r['start_date'] for r in rows)}; {len(rows) - len(kept)} before {FLOOR} not kept")
        fresh[body] = kept

    import psycopg2
    db_url = get_env("DATABASE_URL")
    if not db_url:
        print("[FATAL] DATABASE_URL missing")
        return 1
    conn = psycopg2.connect(db_url.replace("postgresql+psycopg2://", "postgresql://", 1))
    conn.autocommit = False
    try:
        plan = plan_changes(fresh, read_held(conn))
        print(f"[INFO] plan: insert {len(plan['inserts'])}, update {len(plan['updates'])} "
              f"(of which {plan['restored']} listed again), unchanged {plan['unchanged']}, "
              f"marked removed {len(plan['removed'])}, older than the feeds reach {plan['fell_off']}")
        if len(plan["removed"]) > args.max_removed:
            print(f"[FATAL] {len(plan['removed'])} meetings would be marked removed (limit {args.max_removed})")
            return 1
        if not args.apply:
            print("[DRY RUN] nothing written")
            return 0
        done = apply_plan(conn, plan)
        done["old_ids_linked"] = link_old_rows(conn)
        conn.commit()
        print(f"[OK] written: {done}")
        return 0
    finally:
        conn.rollback()
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
