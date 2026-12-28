"""Topic pages that moved or are gone (28 Dec 2026).

The topic lists are curated addresses read every day. A page that answers 404 is skipped by the
reader, so its old row was served for ever; a page that moved kept its old address. This script
asks each stored address once: gone (404, 410, or a redirect to a search listing) marks the row
removed; moved on the same site changes the row's address, keeping its id, or, when another row
already holds the new address, marks this one replaced by it. A redirect to a child of the same
address (a yearly page) is left alone. A 202, 403, 429 or challenge is a wall: that body stops and
is named. Nothing is deleted. The readers' curated lists carry the new addresses.

Dry run by default; `--apply` writes. One request a second per host.

    python3.12 -m scripts.reconcile_agency_topics [--apply] [--body cepol]
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402

from scripts.backfill_agency_news_history import paced_get  # noqa: E402
from services.scrapers.economy_common import SourceBlocked  # noqa: E402

BODIES = ("acer", "berec", "cedefop", "cepol", "cert_eu", "easa", "eccc", "efca", "eige", "emsa", "enisa",
          "era", "eu_lisa", "euaa", "eugovtech", "eurojust", "euspa", "frontex")
_ROWS = ("SELECT id, body_code, public_url FROM economy_items WHERE item_type = 'topic' AND body_code = ANY(%s) "
         "AND removed_at IS NULL AND superseded_by IS NULL ORDER BY body_code, id")


def ask(url: str, *, session=requests, sleep=time.sleep):
    """'gone', ('moved', new_url), 'same' or 'unread'; a wall raises SourceBlocked."""
    seen = {}

    class Recording:
        @staticmethod
        def get(u, **kw):
            seen["r"] = session.get(u, **kw)
            return seen["r"]

    r = paced_get(url, session=Recording, sleep=sleep)
    status = seen["r"].status_code if "r" in seen else 0
    if status in (404, 410):
        return "gone"
    if r is None:
        return "unread"
    old, new = urlsplit(url), urlsplit(r.url)
    a, b = old.path.rstrip("/"), new.path.rstrip("/")
    same_host = old.netloc.lower().removeprefix("www.") == new.netloc.lower().removeprefix("www.")
    if not same_host or a == b or b.startswith(a + "/"):
        return "same"
    if "search_api_fulltext" in new.query:
        return "gone"
    return ("moved", r.url)


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def main(argv=None, *, conn=None, asker=ask) -> int:
    ap = argparse.ArgumentParser(description="Agency topic pages that moved or are gone.")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--body", action="append", choices=BODIES, help="repeatable; default all")
    args = ap.parse_args(argv)
    opener = (lambda: conn) if conn is not None else connect
    db = opener()
    cur = db.cursor()
    if not args.apply:
        cur.execute("SET TRANSACTION READ ONLY")
    cur.execute(_ROWS, (list(args.body or BODIES),))
    rows = cur.fetchall()
    db.rollback()
    db.close()   # no database session is held while pages are asked for
    held = {(b, u.rstrip("/")): i for i, b, u in rows}
    walled: dict[str, str] = {}
    gone, moved, replaced, unread = [], [], [], []
    last = None
    for item_id, body, url in rows:
        if body != last:
            last = body
            print(f"[INFO] asking {body}", flush=True)
        if body in walled:
            continue
        try:
            what = asker(url)
        except SourceBlocked as exc:
            walled[body] = str(exc)
            continue
        if what == "gone":
            gone.append((item_id, url))
        elif what == "unread":
            unread.append(url)
        elif isinstance(what, tuple):
            new = what[1]
            owner = held.get((body, new.rstrip("/")))
            if owner is not None and owner != item_id:
                replaced.append((item_id, owner, url))
            else:
                held[(body, new.rstrip("/"))] = item_id
                moved.append((item_id, new, url))
    print(f"[INFO] topic rows={len(rows)} gone={len(gone)} moved={len(moved)} replaced={len(replaced)} "
          f"unread={len(unread)} walled_bodies={sorted(walled)}")
    for item_id, url in gone:
        print(f"[INFO] gone {item_id} {url}")
    for item_id, new, url in moved:
        print(f"[INFO] moved {item_id} {url} -> {new}")
    for item_id, owner, url in replaced:
        print(f"[INFO] replaced {item_id} by {owner} ({url})")
    if args.apply:
        db = opener()
        cur = db.cursor()
        for item_id, _ in gone:
            cur.execute("UPDATE economy_items SET removed_at = now(), updated_at = now() WHERE id = %s", (item_id,))
        for item_id, new, _ in moved:
            cur.execute("UPDATE economy_items SET public_url = %s, guid = %s, updated_at = now() WHERE id = %s",
                        (new, new, item_id))
        for item_id, owner, _ in replaced:
            cur.execute("UPDATE economy_items SET superseded_by = %s, updated_at = now() WHERE id = %s",
                        (owner, item_id))
        db.commit()
        db.close()
        print("[OK] written")
    else:
        print("[INFO] dry run: nothing written (--apply to write)")
    debts = [f"{b}: {why}" for b, why in walled.items()] + ([f"{len(unread)} page(s) not read"] if unread else [])
    if debts:
        print(f"[SYNC_STATUS] degraded: {'; '.join(debts)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
