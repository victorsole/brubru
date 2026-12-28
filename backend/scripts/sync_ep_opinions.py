#!/usr/bin/env python3.12
"""Committee opinions (AD) and draft opinions (PA) from the EP Open Data API into amendment_documents,
which /parliament/opinions and /parliament/ep-documents read.

Why (27 Dec 2026): Parliament lists 852 opinions and 860 draft opinions; Brubru held 14 opinions and
no draft. The rows had come from OEIL procedure pages, one procedure at a time, by hand.

Each run lists both types and reads the record of every document not held yet, newest PE number
first, until the time budget ends; the next run goes on from there. Held rows are not re-read and
nothing is removed. Texts are filled by the amendment document text job (rows carry ep_identifier).

    python3.12 scripts/sync_ep_opinions.py                       # dry run: counts, 5 records read
    python3.12 scripts/sync_ep_opinions.py --apply --max-seconds 420
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import uuid
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.backfill_texts_adopted_procedures import _get  # noqa: E402 - paced, retried
from services.api_clients.ep_open_data_client import EPOpenDataClient  # noqa: E402
from services.sync import register_writer as rw  # noqa: E402

TYPES = {"AD": "OPINION_PARLIAMENTARY_COMMITTEE", "PA": "OPINION_PARLIAMENTARY_COMMITTEE_DRAFT"}
FLOOR = 700          # each list held more than 850 documents on 27 Dec 2026
BATCH = 25
_ID_RE = re.compile(r"^[A-Z0-9]{3,6}-(AD|PA)-(\d{3})(\d{3})$")
_RAPPORTEUR_RE = re.compile(r"Rapporteur(?:\s+for\s+(?:the\s+)?opinion)?\s*(?:\([^)]*\)\s*)?:\s*"
                            r"([^()]+?)\s*(?:\)|\(|\s[-–]\s|$)", re.IGNORECASE)


class Unanswered(Exception):
    pass


def listed() -> dict:
    """identifier -> "AD"/"PA". Raises Unanswered when a list is not the whole one."""
    out = {}
    for kind, work_type in TYPES.items():
        body = _get(f"committee-documents?work-type={work_type}&limit=10000")
        ids = [d.get("identifier") for d in (body or {}).get("data") or []]
        ids = [i for i in ids if i and _ID_RE.match(i)]
        if len(ids) < FLOOR:
            raise Unanswered(f"the {kind} list holds {len(ids)} documents, under {FLOOR}")
        out.update({i: kind for i in ids})
    return out


def member_names() -> dict:
    """"person/197529" -> "Monika Hohlmeier", every member Parliament has had. {} if unanswered:
    the name the title states is then used."""
    try:
        body = _get("meps?limit=20000")
    except RuntimeError as exc:
        print(f"[INFO] member list unanswered ({exc}); rapporteurs are read from the titles")
        return {}
    return {f"person/{m.get('identifier')}": " ".join(x for x in (m.get("givenName"), m.get("familyName")) if x)
            or m.get("label") for m in (body or {}).get("data") or []}


def _rapporteur(record: dict, title: str, names: dict) -> str | None:
    for part in record.get("workHadParticipation") or []:
        if str(part.get("participation_role") or "").endswith("/RAPPORTEUR_OPINION"):
            for person in part.get("had_participant_person") or []:
                if names.get(person):
                    return names[person][:200]
    found = _RAPPORTEUR_RE.search(title)
    return found.group(1).strip()[:200] if found else None


def row_of(identifier: str, kind: str, body: dict, names: dict | None = None) -> dict:
    """The amendment_documents row of one EP Open Data record."""
    parsed = EPOpenDataClient()._parse_document_detail(body, identifier)
    record = (body.get("data") or [{}])[0]
    number = _ID_RE.match(identifier)
    day = str(parsed.get("date") or "")[:10]
    files = parsed.get("files") or {}
    url = parsed["doceo_url"]
    if files and "docx" not in files:                      # published as PDF only
        url = url[: -len(".docx")] + ".pdf"
    return {
        "procedure_reference": parsed.get("procedure_reference") or "",
        "committee_code": parsed.get("committee_code") or identifier.split("-")[0],
        "pe_reference": record.get("epNumber") or f"PE{number.group(2)}.{number.group(3)}",
        "document_type": kind,
        "document_date": date.fromisoformat(day) if day else None,
        "doceo_url": url,
        "rapporteur_name": _rapporteur(record, parsed.get("title") or "", names or {}),
        "ep_identifier": identifier,
    }


def read_held(conn) -> tuple[set, dict, bool]:
    """(identifiers held, (pe, type) -> id of rows without one, whether migration 380 is applied)."""
    with conn.cursor() as cur:
        cur.execute("SELECT id, ep_identifier, pe_reference, document_type FROM amendment_documents "
                    "WHERE document_type IN ('AD', 'PA')")
        rows = cur.fetchall()
        cur.execute("SELECT 1 FROM pg_constraint WHERE conname = 'amendment_documents_pe_reference_key'")
        migrated = cur.fetchone() is None
    conn.rollback()
    return ({r[1] for r in rows if r[1]}, {(r[2], r[3]): r[0] for r in rows if not r[1]}, migrated)


def store(rows: list, unnamed: dict) -> None:
    conn = rw.connect()
    with conn.cursor() as cur:
        for row in rows:
            old = unnamed.get((row["pe_reference"], row["document_type"]))
            if old:                        # held from OEIL: give it its identifier, change nothing else
                cur.execute("UPDATE amendment_documents SET ep_identifier = %s WHERE id = %s",
                            (row["ep_identifier"], old))
                continue
            cur.execute("""
                INSERT INTO amendment_documents (id, procedure_reference, committee_code, pe_reference,
                    document_type, document_date, doceo_url, rapporteur_name, ep_identifier,
                    total_amendments, status, scraped_at, updated_at)
                VALUES (%(id)s, %(procedure_reference)s, %(committee_code)s, %(pe_reference)s,
                    %(document_type)s, %(document_date)s, %(doceo_url)s, %(rapporteur_name)s,
                    %(ep_identifier)s, 0, 'parsed', now(), now())
                ON CONFLICT DO NOTHING""", {**row, "id": str(uuid.uuid4())})
    conn.commit()
    conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write (default: dry run)")
    mode.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-seconds", type=int, default=420, help="time budget for records; 0 = none")
    ap.add_argument("--limit", type=int, default=0, help="at most N records (dry run: 5)")
    args = ap.parse_args(argv)
    try:
        wanted = listed()
    except (Unanswered, RuntimeError) as exc:
        print(f"[ERROR] {exc}; nothing written")
        return 1
    conn = rw.connect()
    held, unnamed, migrated = read_held(conn)
    conn.close()
    if args.apply and not migrated:
        print("[ERROR] migration 380 is not applied: a draft and its opinion share a PE number; nothing written")
        return 1
    todo = sorted(set(wanted) - held, key=lambda i: (i.rsplit("-", 1)[-1], i), reverse=True)
    print(f"[INFO] listed {len(wanted)} (AD {sum(v == 'AD' for v in wanted.values())}, "
          f"PA {sum(v == 'PA' for v in wanted.values())}); held {len(held)} by identifier and "
          f"{len(unnamed)} without one; to read {len(todo)}")
    limit = args.limit or (0 if args.apply else 5)
    if limit:
        todo = todo[:limit]
    names = member_names() if todo else {}
    deadline = time.monotonic() + (args.max_seconds or 10 ** 9)
    batch, stored, read, unanswered, no_record, left = [], 0, 0, [], [], 0
    for n, identifier in enumerate(todo):
        if time.monotonic() > deadline:
            left = len(todo) - n
            break
        if len(unanswered) >= 5 and not read:
            break
        try:
            body = _get(f"committee-documents/{identifier}?language=en")
        except RuntimeError as exc:
            unanswered.append(f"{identifier}: {exc}")
            continue
        if not (body or {}).get("data"):
            no_record.append(identifier)
            continue
        read += 1
        batch.append(row_of(identifier, wanted[identifier], body, names))
        if not args.apply:
            r = batch[-1]
            print(f"  {r['ep_identifier']} {r['pe_reference']} {r['document_date']} "
                  f"{r['procedure_reference'] or '(no procedure)'} {r['rapporteur_name']}")
        elif len(batch) >= BATCH:
            store(batch, unnamed)
            stored, batch = stored + len(batch), []
    if args.apply and batch:
        store(batch, unnamed)
        stored += len(batch)
    print(f"[{'APPLIED' if args.apply else 'DRY-RUN'}] records read {read}, stored {stored}, "
          f"without a record {len(no_record)}, unanswered {len(unanswered)}, left for the next run {left}")
    if unanswered and not read:
        print(f"[ERROR] EP Open Data answered no record: {unanswered[0]}")
        return 1
    why = []
    if unanswered:
        why.append(f"{len(unanswered)} records unanswered, e.g. {unanswered[0][:160]}")
    if left:
        why.append(f"{left} documents left for the next run")
    if why:
        print("[SYNC_STATUS] degraded: " + "; ".join(why))
    return 0


if __name__ == "__main__":
    sys.exit(main())
