"""Sync Who is Who (who_is_who_departments + who_is_who_officials). Daily cron job.

Runs the EU Whoiswho SPARQL query and bulk-upserts departments + officials.

Since 22 Sep 2026 (migration 234) it also:
* refreshes `fetched_at` on every row it sees (it was set once, on 5 June, and never again);
* marks officials who are no longer in the directory (`removed_at`) and clears the mark if
  they come back, so /who-is-who/officials can tell an incremental sync about departures.
  It refuses to mark more than MAX_REMOVED_SHARE of the listed officials in one run: a
  truncated SPARQL answer must not read as a mass departure;
* records a sync_runs row (`who_is_who`), failed runs included.

Usage:
    cd backend
    python3.12 scripts/sync_who_is_who.py
    python3.12 scripts/sync_who_is_who.py --dry-run
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sqlalchemy import String, case, func, literal, literal_column, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from core.database import engine
from models.who_is_who import WhoIsWhoDepartment, WhoIsWhoOfficial
from services.scrapers import who_is_who_ingest as wi

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("sync_who_is_who")


def _bulk(table, rows, conflict_col, batch=500) -> int:
    if not rows:
        return 0
    # content_updated_at is the trigger's (migration 234); removed_at is written by
    # _mark_departures, except that a row seen again is no longer removed.
    # url_status and url_checked_at belong to verify_who_is_who_urls.py; they are not on
    # the ORM model, and are listed here so a later model change cannot start nulling them.
    managed = ("id", "first_seen", "fetched_at", "content_updated_at", "removed_at",
               "url_status", "url_checked_at", "parent_id", "department_id")   # the last two: _link()
    cols = [c.name for c in table.columns if c.name not in managed]
    has_removed = "removed_at" in table.columns
    done = 0
    for i in range(0, len(rows), batch):
        chunk = [{k: r.get(k) for k in cols} for r in rows[i:i + batch]]
        stmt = pg_insert(table).values(chunk)
        set_ = {c: getattr(stmt.excluded, c) for c in cols if c != conflict_col}
        if table.name == "who_is_who_officials" and "public_url" in set_:
            # Once a page has been ASKED, its verdict owns public_url: the sync's derived
            # URL would otherwise put back, every night, a link verified to be a 404.
            # url_checked_at is not on the ORM model (the verifier added it), so it is
            # named as a column of the existing row directly.
            set_["public_url"] = case(
                (literal_column("who_is_who_officials.url_checked_at").is_(None),
                 stmt.excluded.public_url),
                else_=table.c.public_url)
            # The incoming body links the DERIVED url too: once verified, its link is
            # rebuilt from the kept public_url, or dropped when there is no page. Without
            # this, 237 bodies linked a page other than public_url (6 Oct 2026).
            link = literal('<p><a href="', String) + table.c.public_url + literal(
                '">View on EU Who is Who</a></p>', String)
            set_["body_html"] = case(
                (literal_column("who_is_who_officials.url_checked_at").is_(None),
                 stmt.excluded.body_html),
                else_=func.regexp_replace(
                    stmt.excluded.body_html,
                    '<p><a href="[^"]*">View on EU Who is Who</a></p>',
                    func.coalesce(link, literal("", String))))
        set_["fetched_at"] = func.now()
        if has_removed:
            set_["removed_at"] = None
            if table.name == "who_is_who_officials":
                # Still listed, but its page was verified gone: it stays removed (7 Oct 2026).
                set_["removed_at"] = case(
                    (literal_column("who_is_who_officials.url_status") == 404,
                     func.coalesce(table.c.removed_at, func.now())),
                    else_=None)
        stmt = stmt.on_conflict_do_update(index_elements=[conflict_col], set_=set_)
        with engine.begin() as conn:
            conn.execute(stmt)
        done += len(chunk)
    return done


MAX_REMOVED_SHARE = 0.10


def _departures(listed: list, seen_keys: set, seen_institutions: set, max_share: float) -> tuple:
    """(keys to mark removed, {institution: officials kept}) from `listed`, the (key, institution)
    pairs of the officials not removed. Pure: unit-tested.

    Within the limit, every listed official absent from the run is a departure. Over it, an
    institution the directory returned NO official for is set aside and its officials are kept:
    from 2 Dec 2026 the directory held 4 units and no member for the European Parliament (6,622
    officials the day before), the run refused all 6,734 absences and failed every night, so the
    112 departures of the other institutions were never marked either. What is left is judged
    by the same limit, and still refused when it is over."""
    gone = [(k, i) for k, i in listed if k not in seen_keys]
    if not listed or len(gone) <= max_share * len(listed):
        return [k for k, _ in gone], {}
    absent = {i for _, i in listed if i} - {i for i in seen_institutions if i}
    kept: dict = {}
    for _, i in gone:
        if i in absent:
            kept[i] = kept.get(i, 0) + 1
    rest_listed = [(k, i) for k, i in listed if i not in absent]
    rest_gone = [k for k, i in gone if i not in absent]
    if len(rest_gone) > max_share * len(rest_listed):
        raise RuntimeError(
            f"{len(rest_gone)} of {len(rest_listed)} listed officials are missing from this run "
            f"(> {max_share:.0%}); refusing to mark them removed. A partial "
            f"directory answer is the likelier cause than a mass departure.")
    return rest_gone, kept


def _mark_departures(seen_keys: set[str], max_share: float = MAX_REMOVED_SHARE,
                     seen_institutions: set | None = None) -> tuple:
    """Mark listed officials absent from this run as removed. Returns (how many, {institution:
    officials kept because the directory returned none for it})."""
    with engine.begin() as conn:
        listed = [tuple(r) for r in conn.execute(text(
            "SELECT official_key, institution_uri FROM who_is_who_officials WHERE removed_at IS NULL"))]
        gone, kept = _departures(listed, seen_keys, seen_institutions or set(), max_share)
        for i in range(0, len(gone), 1000):
            conn.execute(text(
                "UPDATE who_is_who_officials SET removed_at = now() "
                "WHERE removed_at IS NULL AND official_key = ANY(:keys)"), {"keys": gone[i:i + 1000]})
    return len(gone), kept


def _kept_note(kept: dict) -> str | None:
    """The run's `degraded` reason when institutions were set aside, None otherwise."""
    if not kept:
        return None
    names = ", ".join(f"{str(i).rstrip('/').rsplit('/', 1)[-1]} ({n})"
                      for i, n in sorted(kept.items(), key=lambda kv: -kv[1]))
    return (f"the directory returned no official for: {names}; they are kept as listed, not marked "
            f"removed, and are no longer confirmed by the source")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-removed-share", type=float, default=MAX_REMOVED_SHARE,
                    help="Only for a catch-up after a long gap. An official is keyed by person + "
                         "department + position, so a job change retires one record and adds another.")
    args = ap.parse_args()
    if args.dry_run:
        return _run(dry_run=True)
    started = datetime.now(timezone.utc)
    error, upserted, note = None, None, None
    try:
        upserted, note = _run(dry_run=False, max_share=args.max_removed_share)
    except Exception as e:  # recorded, then a failing exit
        error = f"{type(e).__name__}: {e}"
        log.error("[who-is-who] [ERROR] %s", error)
    finally:
        try:
            from core.database import SessionLocal
            from services.sync.freshness import record_run
            s = SessionLocal()
            status = "failed" if error else ("degraded" if note else "success")
            record_run(s, source_key="who_is_who", tier="daily", status=status,
                       items_added=upserted, error=error or note, started_at=started,
                       finished_at=datetime.now(timezone.utc))
            s.close()
        except Exception as e:  # noqa: BLE001
            log.warning("[who-is-who] [WARN] could not record the run: %s: %s", type(e).__name__, e)
    if note and not error:
        print(f"[SYNC_STATUS] degraded: {note}", flush=True)   # the cron runner's word for it
    return 1 if error else 0


def _existing_departments() -> list:
    """(dept_key, org_uri, name) of every stored department: a unit keeps the row (and id) it owns."""
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text("SELECT dept_key, org_uri, name FROM who_is_who_departments"))]


def _link() -> tuple:
    """parent_id and department_id from the URIs, once every unit has its row. Returns the rows set."""
    with engine.begin() as conn:
        p = conn.execute(text(
            "UPDATE who_is_who_departments d SET parent_id = p.id FROM who_is_who_departments p "
            "WHERE p.org_uri = d.parent_uri AND d.parent_id IS DISTINCT FROM p.id")).rowcount
        conn.execute(text("UPDATE who_is_who_departments SET parent_id = NULL "
                          "WHERE parent_id IS NOT NULL AND (parent_uri IS NULL OR parent_uri NOT IN "
                          "(SELECT org_uri FROM who_is_who_departments WHERE org_uri IS NOT NULL))"))
        o = conn.execute(text(
            "UPDATE who_is_who_officials o SET department_id = d.id FROM who_is_who_departments d "
            "WHERE d.org_uri = o.org_uri AND o.department_id IS DISTINCT FROM d.id")).rowcount
    return p, o


def _mark_departed_units(seen_keys: set, max_share: float = MAX_REMOVED_SHARE) -> int:
    """A stored unit absent from this run left the directory (or was one of the merged rows of the old
    keys that no unit claims). Refused over the same share as officials: a partial answer is likelier."""
    with engine.begin() as conn:
        listed = [r[0] for r in conn.execute(text(
            "SELECT dept_key FROM who_is_who_departments WHERE removed_at IS NULL"))]
        gone = [k for k in listed if k not in seen_keys]
        if listed and len(gone) > max_share * len(listed):
            raise RuntimeError(f"{len(gone)} of {len(listed)} listed units are missing from this run "
                               f"(> {max_share:.0%}); refusing to mark them removed")
        for i in range(0, len(gone), 1000):
            conn.execute(text("UPDATE who_is_who_departments SET removed_at = now() "
                              "WHERE removed_at IS NULL AND dept_key = ANY(:k)"), {"k": gone[i:i + 1000]})
    return len(gone)


def _run(dry_run: bool, max_share: float = MAX_REMOVED_SHARE):
    existing = _existing_departments()
    depts, officials = wi.build(existing)
    if not officials:
        raise RuntimeError("the directory returned no officials")
    no_body = sum(1 for r in depts + officials if not (r["body_txt"] or "").strip())
    if no_body:
        log.warning("[who-is-who] [WARN] %d rows missing body_txt", no_body)
    else:
        log.info("[who-is-who] [OK] every department + official has body_txt")

    keys = {d["dept_key"] for d in depts}
    stored = {k for k, _, _ in existing}
    kept = len(keys & stored)
    log.info("[who-is-who] units: %d (%d keep their stored row, %d new); stored rows no unit claims: %d",
             len(depts), kept, len(keys) - kept, len(stored - keys))
    log.info("[who-is-who] units with parent %d, type %d, contacts %d; posts with contacts %d, start date %d, "
             "description %d, role %d", sum(1 for d in depts if d.get("parent_uri")),
             sum(1 for d in depts if d.get("unit_type_code")), sum(1 for d in depts if d.get("contact")),
             sum(1 for o in officials if o.get("contact")), sum(1 for o in officials if o.get("start_date")),
             sum(1 for o in officials if o.get("description")), sum(1 for o in officials if o.get("role")))
    if dry_run:
        log.info("[who-is-who] dry-run: %d departments + %d officials (nothing written)", len(depts), len(officials))
        for o in officials[:4]:
            log.info("    %s | %s | %s", o["name"], o.get("position"), o.get("department"))
        return

    gone_units = _mark_departed_units(keys, max_share)
    nd = _bulk(WhoIsWhoDepartment.__table__, depts, "dept_key")
    no = _bulk(WhoIsWhoOfficial.__table__, officials, "official_key")
    removed, kept = _mark_departures({o["official_key"] for o in officials}, max_share,
                                     {o.get("institution_uri") for o in officials})
    parents, members = _link()
    log.info("[who-is-who] DONE: %d departments + %d officials upserted, %d officials and %d units marked removed; "
             "%d parent links and %d department links set", nd, no, removed, gone_units, parents, members)
    return no, _kept_note(kept)


if __name__ == "__main__":
    sys.exit(main())
