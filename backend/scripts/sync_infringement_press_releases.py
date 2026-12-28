#!/usr/bin/env python3.12
"""The press releases the Commission's infringement register names, into infringement_procedures
(/commission/infringements/press-releases), with their full text from the press corner API.

Why (27 Dec 2026): the collection stopped on 29 April at 169 rows from a scan of press corner
numbers; the register (synced daily) names over 700 releases it does not hold.

Each run takes the references the register names and Brubru lacks, newest decision first, one a
second until the time budget ends; the next run goes on. Held rows are left as they are.

    python3.12 scripts/sync_infringement_press_releases.py                  # dry run, 3 read
    python3.12 scripts/sync_infringement_press_releases.py --apply --max-seconds 300
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402

from scripts.ingest_infringements_bulk import detect_member_state, detect_stage  # noqa: E402
from services.sync import register_writer as rw  # noqa: E402

API = "https://ec.europa.eu/commission/presscorner/api/documents"
PAGE = "https://ec.europa.eu/commission/presscorner/detail/en/{ref}"
UA = {"User-Agent": "Brubru/1.0 (+https://brubru.beresol.eu)"}
_REF_RE = re.compile(r"(?<![a-z])(ip|inf|mex)[_/-](\d{2})[_/-](\d{1,6})", re.IGNORECASE)


def ref_of(value: str | None) -> str | None:
    """"IP-12-1017", "ip_26_2843", "IP/21/224" -> the form held rows use, "IP_12_1017"."""
    found = _REF_RE.search(value or "")
    return f"{found.group(1).upper()}_{found.group(2)}_{found.group(3)}" if found else None


def read_wanted(conn) -> tuple[dict, set]:
    """(ref -> {day, states}) named by the register, refs held."""
    wanted: dict = {}
    with conn.cursor() as cur:
        cur.execute("SELECT coalesce(press_release, press_release_url), member_state, decision_date "
                    "FROM infringement_decisions WHERE press_release_url IS NOT NULL")
        for value, state, day in cur.fetchall():
            ref = ref_of(value)
            if not ref:
                continue
            w = wanted.setdefault(ref, {"day": date.min, "states": set()})
            w["day"] = max(w["day"], day or date.min)
            if state:
                w["states"].add(state)
        cur.execute("SELECT inf_reference FROM infringement_procedures")
        held = {ref_of(r[0]) for r in cur.fetchall()}
    conn.rollback()
    return wanted, held


def read_release(ref: str, states: set) -> dict | None:
    """The row of one release; None when the press corner has no such document."""
    r = requests.get(API, params={"reference": ref.replace("_", "/"), "language": "en"}, headers=UA, timeout=60)
    r.raise_for_status()
    if not r.content:
        return None
    doc = r.json()
    res = doc.get("docuLanguageResource") or {}
    title, html = (res.get("title") or "").strip(), res.get("htmlContent") or ""
    words = BeautifulSoup(html, "lxml").get_text("\n", strip=True)
    if not title or not words:
        return None
    day = (doc.get("eventDate") or "")[:10]
    return {"inf_reference": ref, "title": " ".join(title.split()), "summary": words,
            "decision_date": date.fromisoformat(day) if day else None,
            "member_state": next(iter(states)) if len(states) == 1 else None,
            # A monthly package holds many stages: only a release of its own states one.
            "procedure_stage": None if ref.startswith(("INF", "MEX")) else detect_stage(title, ""),
            "source_url": PAGE.format(ref=ref)}


def store(rows: list) -> None:
    conn = rw.connect()
    with conn.cursor() as cur:
        for row in rows:
            cur.execute("""INSERT INTO infringement_procedures (id, inf_reference, member_state, procedure_stage,
                    title, summary, decision_date, source_url, related_celex, policy_areas, is_test)
                VALUES (gen_random_uuid(), %(inf_reference)s, %(member_state)s, %(procedure_stage)s, %(title)s,
                    %(summary)s, %(decision_date)s, %(source_url)s, '{}', '{}', FALSE)
                ON CONFLICT (inf_reference) DO NOTHING""", row)
    conn.commit()
    conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-seconds", type=int, default=300, help="time budget; 0 = none")
    args = ap.parse_args(argv)
    conn = rw.connect()
    wanted, held = read_wanted(conn)
    conn.close()
    if not wanted:
        print("[ERROR] the register names no press release; nothing written")
        return 1
    todo = sorted(set(wanted) - held, key=lambda ref: (wanted[ref]["day"], ref), reverse=True)
    print(f"[INFO] the register names {len(wanted)} releases; held {len(set(wanted) & held)}; to read {len(todo)}")
    if not args.apply:
        todo = todo[:3]
    deadline = time.monotonic() + (args.max_seconds or 10 ** 9)
    read, absent, failed, left, batch = 0, [], [], 0, []
    for i, ref in enumerate(todo):
        if time.monotonic() > deadline:
            left = len(todo) - i
            break
        try:
            row = read_release(ref, wanted[ref]["states"])
        except (requests.RequestException, ValueError) as exc:
            failed.append(f"{ref}: {exc}")
            if len(failed) >= 10 and not read:
                break
            continue
        finally:
            time.sleep(1.0)
        if row is None:
            absent.append(ref)
            continue
        read += 1
        batch.append(row)
        if not args.apply:
            print(f"  {ref} {row['decision_date']} {row['member_state']} {row['procedure_stage']} "
                  f"{len(row['summary'])} characters: {row['title'][:60]}")
        elif len(batch) >= 25:
            store(batch)
            batch = []
    if args.apply and batch:
        store(batch)
    print(f"[{'APPLIED' if args.apply else 'DRY-RUN'}] read {read}, no such document {len(absent)}, "
          f"failed {len(failed)}, left for the next run {left}")
    if failed and not read:
        print(f"[ERROR] the press corner answered nothing: {failed[0]}")
        return 1
    why = []
    if failed:
        why.append(f"{len(failed)} releases unanswered, e.g. {failed[0][:160]}")
    if left:
        why.append(f"{left} releases left for the next run")
    if why:
        print("[SYNC_STATUS] degraded: " + "; ".join(why))
    return 0


if __name__ == "__main__":
    sys.exit(main())
