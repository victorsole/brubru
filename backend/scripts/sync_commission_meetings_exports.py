"""
Commission meetings with interest representatives, from the Commission's own exports (O275, 16 Dec 2026).

Source: the EU Open Data portal record "European Commission - Meetings with interest representatives"
(european-commission-meetings-with-interest-representatives, CC BY 4.0), four files the Commission regenerates:

    meetingscommissionrepresentatives1419   Commissioners and cabinets, Juncker Commission (2014-19)
    meetingscommissionrepresentatives1924   Commissioners and cabinets, von der Leyen I (2019-24)
    meetingscommissionrepresentatives2429   Commissioners and cabinets, von der Leyen II (2024-29)
    meetingsdirectorgenerals                Directors-General and their services, from Dec 2014

    https://ec.europa.eu/transparency-initiative/meetings/data/meetings/dataxml?name=<file>

Each meeting gives its date, location, subject, every organisation met WITH its Transparency Register id, and
every Commission person present with their title. One row per meeting, from 2019 (services.retention.FLOOR).
This replaces scripts/ingest_transparency_meetings.py, which read 1,383 listing pages three times a day and
stored a meeting once per host page that listed it. That script stays as the backup way to fetch: a row it adds
is a 'page' row, and this job folds it into its meeting when a file carries it (the page row's id is kept in
merged_ids, so its link still works).

Each host is tied to its page on the Transparency Initiative site (the lists of the three Colleges, the DGs and
the executive agencies), which gives host_uuid and source_url. A cabinet meeting a Member of the College attended
is hosted by that Member's page (host_role COMMISSIONER), otherwise by the cabinet's (CABINET); host_dg is the
Member's lead DG for the 2024-29 College (knowledge_base COMMISSIONER_DG_2024), none for earlier Colleges.

The files give no ETag or Last-Modified. A file whose size and fingerprint match the last one read in full
(job_cursors, commission_meetings_<file>) is skipped, so a quiet day reads nothing from the database.

Run:
    python3.12 scripts/sync_commission_meetings_exports.py                 # dry run: download, compare, print the plan
    python3.12 scripts/sync_commission_meetings_exports.py --apply
    python3.12 scripts/sync_commission_meetings_exports.py --files DIR     # read the XML files from DIR
    python3.12 scripts/sync_commission_meetings_exports.py --force         # read every file even if unchanged

Exits 1 when a file yields no meeting, a host list is empty, a file shrank by more than 2% since it was last read
in full, or more export rows would be removed than --max-removed allows.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import re
import sys
import time
import unicodedata
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from knowledge_base.eu_calendar_institutions import COMMISSIONER_DG_2024  # noqa: E402
from scripts.ingest_transparency_meetings import (  # noqa: E402
    _ROLE_PREFIX_RE, cabinet_name, department_name, get_env,
)
from services.retention import FLOOR  # noqa: E402

BASE = "https://ec.europa.eu/transparency-initiative/meetings"
EXPORT_URL = BASE + "/data/meetings/dataxml?name={name}"
DATASET_PAGE = "https://data.europa.eu/data/datasets/european-commission-meetings-with-interest-representatives"
USER_AGENT = "Mozilla/5.0 (compatible; BrubruData/1.0)"

# file -> (family, College on the site: 0 = von der Leyen II, 1 = von der Leyen I, 2 = Juncker; None for the DGs)
FILES: Dict[str, Tuple[str, Optional[int]]] = {
    "meetingscommissionrepresentatives1419": ("cab", 2),
    "meetingscommissionrepresentatives1924": ("cab", 1),
    "meetingscommissionrepresentatives2429": ("cab", 0),
    "meetingsdirectorgenerals": ("dg", None),
}
CURRENT_COLLEGE = 0
# Each file keys its own meetings: the 2014-19 and 2019-24 files both cover October to December 2019 for Members who
# served in both Colleges, and a key shared across files would make two of their meetings one.
FILE_CODE = {"meetingscommissionrepresentatives1419": "c1419", "meetingscommissionrepresentatives1924": "c1924",
             "meetingscommissionrepresentatives2429": "c2429", "meetingsdirectorgenerals": "dg"}
# Titles of Members of the College as the exports write them ("Cabinet member" and the DG ranks are not).
_COLLEGE_TITLE_RE = re.compile(r"^(president|first vice-president|executive vice-president|vice-president|"
                               r"commissioner|high representative\b.*)$", re.I)
_HR_LONG_RE = re.compile(r"^High Representative of the Union for Foreign Affairs and Security Policy and Vice-President\s+", re.I)
_DG_PREFIX_RE = re.compile(r"^\s*directorate[-\s]general for\s+", re.I)
_TRAILING_ACRONYM_RE = re.compile(r"\s*\([A-Z0-9-]+\)\s*$")
_HOST_LINK_RE = re.compile(r"meeting/(\w+)\?id=([0-9a-f-]{36})")
MAX_SHRINK = 0.02

# The columns this job writes, in the order the SQL below uses.
COLUMNS = ("host_uuid", "host_name", "host_role", "host_dg", "host_cabinet", "host_department", "meeting_date",
           "location", "subject", "organisation_met", "transparency_register_id", "representatives", "source_url",
           "organisations", "register_ids", "staff", "source", "source_file", "export_key", "content_hash")


# ---------------------------------------------------------------- names and keys

def clean(s: Optional[str]) -> str:
    return " ".join((s or "").split())


def norm(s: Optional[str]) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def slug(s: Optional[str]) -> str:
    return norm(s).replace(" ", "-")


def person_name(text: Optional[str]) -> str:
    """The person in a cabinet or Member label: 'Cabinet of Executive Vice-President Teresa Ribera Rodríguez',
    'Information on meetings held by Commissioner Jessika Roswall's cabinet' -> 'Teresa Ribera Rodríguez' / 'Jessika Roswall'."""
    s = department_name(text or "") or ""
    s = re.sub(r"^\s*cabinet of\s+", "", s, flags=re.I)
    s = re.sub(r"[’']s cabinet$", "", s, flags=re.I).strip()
    s = _HR_LONG_RE.sub("", s)
    return _ROLE_PREFIX_RE.sub("", s).strip()


def person_key(text: Optional[str]) -> str:
    return norm(person_name(text))


def service_key(text: Optional[str]) -> str:
    """'Information on meetings held by Directorate-General for Budget' / 'Budget' -> 'budget';
    'European Research Council Executive Agency (ERCEA)' -> 'european research council executive agency'."""
    s = department_name(text or "") or ""
    return norm(_TRAILING_ACRONYM_RE.sub("", _DG_PREFIX_RE.sub("", s)))


def is_college_member(title: Optional[str]) -> bool:
    return bool(_COLLEGE_TITLE_RE.match(clean(title)))


# ---------------------------------------------------------------- parsing

def parse_export(data: bytes, name: str) -> Tuple[Optional[str], List[dict]]:
    """(file_generated_on, meetings) of one export. Refuses a document that declares a DTD or an entity: the
    Commission's files declare none, and the standard parser would expand them."""
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in data.lower():
        raise ValueError(f"{name}: the file declares a DTD or an entity; refused")
    root = ET.fromstring(data)
    family = FILES[name][0]
    meetings = []
    for m in root.findall("meeting"):
        meetings.append({
            "file": name, "family": family,
            "date": clean(m.findtext("date")),
            "cabinet": clean(m.findtext("cabinet")) or None,
            "dgname": clean(m.findtext("dgname")) or None,
            "dgacronym": clean(m.findtext("dgacronym")) or None,
            "location": clean(m.findtext("location")) or None,
            "subject": clean(m.findtext("subject")),
            # In a fixed order: each regeneration of a file lists a meeting's organisations in a new order
            # (13 of 19,115 meetings between the 14 and 16 Dec files), which would rewrite rows that did not change.
            "organisations": sorted(({"name": clean(e.findtext("name")), "register_id": clean(e.findtext("id")) or None}
                                     for e in m.findall("entities/entity")),
                                    key=lambda o: (o["name"].casefold(), o["register_id"] or "")),
            "staff": [{"name": clean(r.findtext("name")), "title": clean(r.findtext("title")) or None}
                      for r in m.findall("representatives/representative")],
        })
    return root.get("file_generated_on"), meetings


def parse_host_list(html: str) -> List[Tuple[str, str, str]]:
    """(kind, uuid, link text) of every host page linked from one of the site's lists, in page order, once each."""
    from bs4 import BeautifulSoup
    out, seen = [], set()
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        m = _HOST_LINK_RE.search(a["href"])
        if m and m.group(2) not in seen:
            seen.add(m.group(2))
            out.append((m.group(1), m.group(2), clean(a.get_text(" ", strip=True))))
    return out


def host_pages(lists: Dict[str, str]) -> dict:
    """Maps from the site's lists: per College, person -> {'cabinet'|'commissioner': (uuid, text)};
    services (DGs and agencies) -> (kind, uuid, text). `lists` holds the html of listcommissioners?collegeid=0..2,
    listdg and listea. Raises when any list yields no host: a host map built from an error page would send every
    meeting to the dataset page."""
    pages = {"colleges": {}, "services": {}}
    for college in (0, 1, 2):
        hosts = parse_host_list(lists[f"college{college}"])
        if not hosts:
            raise ValueError(f"the College {college} list names no host")
        by_person: Dict[str, dict] = collections.defaultdict(dict)
        for kind, u, text in hosts:
            if kind in ("cabinet", "commissioner"):
                by_person[person_key(text)][kind] = (u, text)
        pages["colleges"][college] = dict(by_person)
    for lst in ("listdg", "listea"):
        hosts = parse_host_list(lists[lst])
        if not hosts:
            raise ValueError(f"{lst} names no host")
        for kind, u, text in hosts:
            pages["services"][service_key(text)] = (kind, u, text)
    return pages


# ---------------------------------------------------------------- rows

def _host_url(kind: str, host_uuid: str) -> str:
    return f"{BASE}/meeting/{kind}?id={host_uuid}"


def build_row(m: dict, pages: dict) -> dict:
    """One meeting as a transparency_meetings row (export_key and content_hash are added by build_rows)."""
    family, college = FILES[m["file"]]
    staff = m["staff"]
    orgs = m["organisations"]
    if family == "cab":
        person = person_key(m["cabinet"])
        found = pages["colleges"][college].get(person, {})
        members = [s for s in staff if is_college_member(s["title"])]
        role = "COMMISSIONER" if members else "CABINET"
        host_name = (members[0]["name"] if members else (staff[0]["name"] if staff else None)) or None
        page = found.get("commissioner") if role == "COMMISSIONER" and found.get("commissioner") else found.get("cabinet")
        kind = "commissioner" if page is not None and page is found.get("commissioner") else "cabinet"
        cab_core = re.sub(r"^\s*cabinet of\s+", "", m["cabinet"] or "", flags=re.I)
        host_cabinet = cabinet_name(cab_core) if cab_core else None
        host_dg = COMMISSIONER_DG_2024.get(slug(person_name(m["cabinet"]))) if college == CURRENT_COLLEGE else None
        host_department = department_name(page[1]) if page else None
        match_key = ("cab", person)
    else:
        svc = pages["services"].get(service_key(m["dgname"]))
        page = (svc[1], svc[2]) if svc else None
        kind = svc[0] if svc else "dg"
        role = "EA" if kind == "ea" else "DG"
        host_name = (staff[0]["name"] if staff else None) or None
        host_cabinet = None
        host_dg = (m["dgacronym"] or None)
        host_department = (department_name(page[1]) if page else m["dgname"]) or None
        match_key = ("dg", host_dg or service_key(m["dgname"]))
    names = [o["name"] for o in orgs if o["name"]]
    ids = list(dict.fromkeys(o["register_id"] for o in orgs if o["register_id"]))
    others = [s["name"] for s in staff if s["name"] and s["name"] != host_name]
    return {
        "host_uuid": page[0] if page else None,
        "host_name": (host_name or "")[:255] or None,
        "host_role": role,
        "host_dg": (host_dg or "")[:20] or None,
        "host_cabinet": host_cabinet,
        "host_department": (host_department or "")[:255] or None,
        "meeting_date": m["date"],
        "location": (m["location"] or "")[:255] or None,
        "subject": (m["subject"] or "; ".join(names) or "(no subject)")[:1000],
        "organisation_met": ("; ".join(names) or "(unknown)")[:500],
        "transparency_register_id": ids[0] if ids else None,
        "representatives": "; ".join(others) or None,
        "source_url": _host_url(kind, page[0]) if page else DATASET_PAGE,
        "organisations": orgs,
        "register_ids": ids,
        "staff": staff,
        "source": "commission_export",
        "source_file": m["file"],
        "_match": match_key,
    }


def build_rows(meetings: Iterable[dict], pages: dict, floor: str = FLOOR) -> Tuple[List[dict], int]:
    """(rows from the floor on, meetings refused for an unreadable date). The key: the files give no meeting id,
    so it is built from what identifies a meeting and does not get corrected (family, host, day, organisations,
    people present), plus its rank among meetings that share all of these (by subject, then location). A
    corrected subject or location then updates the row in place."""
    rows, refused, seen = [], 0, set()
    for m in meetings:
        try:
            dt.date.fromisoformat(m["date"])
        except ValueError:
            refused += 1
            continue
        if m["date"] >= floor:
            r = build_row(m, pages)
            # A meeting a file lists twice, identical in every field, is one meeting: kept once.
            same = json.dumps({c: r[c] for c in COLUMNS if c not in ("export_key", "content_hash")},
                              sort_keys=True, ensure_ascii=False, default=str)
            if same not in seen:
                seen.add(same)
                rows.append(r)
    groups: Dict[str, List[dict]] = collections.defaultdict(list)
    for r in rows:
        ident = "|".join([FILE_CODE[r["source_file"]], r["_match"][1] or "", r["meeting_date"],
                          ",".join(sorted(o["register_id"] or norm(o["name"]) for o in r["organisations"])),
                          ",".join(sorted(norm(s["name"]) for s in r["staff"]))])
        groups[hashlib.sha1(ident.encode()).hexdigest()[:24]].append(r)
    for h, group in groups.items():
        group.sort(key=lambda r: (r["subject"], r["location"] or "", json.dumps(r["organisations"], sort_keys=True)))
        for i, r in enumerate(group):
            r["export_key"] = f"{FILE_CODE[r['source_file']]}-{h}-{i}"
    for r in rows:
        r["content_hash"] = hashlib.sha1(json.dumps({c: r[c] for c in COLUMNS if c not in ("export_key", "content_hash")},
                                                    sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    return rows, refused


# ---------------------------------------------------------------- plan

def page_row_fits(page: dict, row: dict) -> bool:
    """Is this row read from a host's page the same meeting as this export row? Same day, same subject (letters and
    digits), and a host the export row's host can be: the cabinet or its Member for a cabinet meeting, the same
    DG or service for a DG meeting."""
    if str(page["meeting_date"]) != row["meeting_date"] or norm(page["subject"]) != norm(row["subject"]):
        return False
    family, key = row["_match"]
    role = (page.get("host_role") or "").upper()
    if family == "cab":
        if role not in ("CABINET", "COMMISSIONER"):
            return False
        return key in {person_key(page.get("host_cabinet")), person_key(page.get("host_department")),
                       norm(_ROLE_PREFIX_RE.sub("", page.get("host_name") or ""))} - {""}
    if role not in ("DG", "EA"):
        return False
    return bool((page.get("host_dg") and page["host_dg"] == row["host_dg"])
                or (service_key(page.get("host_department")) and service_key(page.get("host_department")) == service_key(row["host_department"])))


def plan_changes(rows: List[dict], held: Dict[str, dict], page_rows: List[dict], files: Iterable[str]) -> dict:
    """What a run changes. `rows` are built from the files read this run (`files`); `held` maps export_key ->
    {id, content_hash, source_file, merged_ids} for export rows of those files; `page_rows` are the rows still
    from pages ({id, meeting_date, subject, host_*, first_seen, merged_ids}).

    - a row whose key is held and whose content differs is updated in place;
    - a new row adopts the oldest page row that is the same meeting (keeps its id: an update, not an insert);
      the meeting's other page rows are removed and their ids kept in the survivor's merged_ids;
    - page rows that are a meeting already held are removed into that row's merged_ids;
    - held export rows of the files read whose key no longer appears are removed (the file no longer lists them).
    """
    files = set(files)
    keys = [r["export_key"] for r in rows]
    if len(keys) != len(set(keys)):
        raise ValueError("two built rows share a key")
    by_day_subject: Dict[Tuple[str, str], List[dict]] = collections.defaultdict(list)
    for r in rows:
        by_day_subject[(r["meeting_date"], norm(r["subject"]))].append(r)
    claimed: Dict[str, List[dict]] = collections.defaultdict(list)  # export_key -> page rows that are this meeting
    for p in page_rows:
        fits = [r for r in by_day_subject.get((str(p["meeting_date"]), norm(p["subject"])), []) if page_row_fits(p, r)]
        if fits:
            target = min(fits, key=lambda r: (len(claimed[r["export_key"]]), r["export_key"]))
            claimed[target["export_key"]].append(p)

    updates, inserts, merges, removed_pages = [], [], [], []
    unchanged = adopted = 0
    for r in rows:
        k = r["export_key"]
        pages_here = sorted(claimed.get(k, []), key=lambda p: (str(p.get("first_seen") or ""), str(p["id"])))
        if k in held:
            h = held[k]
            if h["content_hash"] != r["content_hash"]:
                updates.append((h["id"], r))
            else:
                unchanged += 1
            if pages_here:
                merges.append((h["id"], [x for p in pages_here for x in [p["id"], *(p.get("merged_ids") or [])]]))
                removed_pages += [p["id"] for p in pages_here]
        elif pages_here:
            keep, rest = pages_here[0], pages_here[1:]
            updates.append((keep["id"], r))
            adopted += 1
            if rest:
                merges.append((keep["id"], [x for p in rest for x in [p["id"], *(p.get("merged_ids") or [])]]))
            removed_pages += [p["id"] for p in rest]
        else:
            inserts.append(r)
    built_keys = set(keys)
    removed_exports = [h["id"] for k, h in held.items() if h["source_file"] in files and k not in built_keys]
    return {"updates": updates, "inserts": inserts, "merges": merges, "removed_pages": removed_pages,
            "removed_exports": removed_exports, "unchanged": unchanged, "adopted": adopted,
            "pages_kept": len(page_rows) - sum(len(v) for v in claimed.values())}


# ---------------------------------------------------------------- database

def _values(r: dict) -> tuple:
    return tuple(json.dumps(r[c], ensure_ascii=False) if c in ("organisations", "staff") else r[c] for c in COLUMNS)


_TEMPLATE = "(" + ", ".join(
    "%s::jsonb" if c in ("organisations", "staff") else "%s::text[]" if c == "register_ids"
    else "%s::date" if c == "meeting_date" else "%s" for c in COLUMNS) + ")"


def apply_plan(conn, plan: dict, table: str = "transparency_meetings") -> dict:
    """Writes a plan in the caller's transaction. Returns what each statement touched."""
    from psycopg2.extras import execute_values
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", table):
        raise ValueError(table)
    done = {}
    with conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '180s'; SET LOCAL lock_timeout = '10s'")
        gone = list({*plan["removed_pages"], *plan["removed_exports"]})
        if gone:
            cur.execute(f"DELETE FROM {table} WHERE id = ANY(%s::uuid[])", ([str(x) for x in gone],))
            done["deleted"] = cur.rowcount
        if plan["updates"]:
            sets = ", ".join(f"{c} = v.{c}" for c in COLUMNS)
            execute_values(cur, f"""UPDATE {table} t SET {sets}, scraped_at = now()
                                    FROM (VALUES %s) AS v(id, {', '.join(COLUMNS)})
                                    WHERE t.id = v.id::uuid""",
                           [(str(i), *_values(r)) for i, r in plan["updates"]],
                           template="(%s, " + _TEMPLATE[1:], page_size=500)
            done["updated"] = len(plan["updates"])
        if plan["inserts"]:
            execute_values(cur, f"""INSERT INTO {table} (id, {', '.join(COLUMNS)}, scraped_at, first_seen, last_updated,
                                                         policy_areas, related_celex)
                                    VALUES %s""",
                           [(str(uuid.uuid4()), *_values(r)) for r in plan["inserts"]],
                           template="(%s, " + _TEMPLATE[1:-1] + ", now(), now(), now(), '{}'::text[], '{}'::text[])",
                           page_size=500)
            done["inserted"] = len(plan["inserts"])
        merges = [(i, ids) for i, ids in plan["merges"] if ids]
        if merges:
            execute_values(cur, f"""UPDATE {table} t
                                       SET merged_ids = (SELECT coalesce(array_agg(DISTINCT x), '{{}}')
                                                           FROM unnest(t.merged_ids || v.ids::uuid[]) x)
                                      FROM (VALUES %s) AS v(id, ids) WHERE t.id = v.id::uuid""",
                           [(str(i), [str(x) for x in ids]) for i, ids in merges], page_size=500)
            done["merged_into"] = len(merges)
    return done


def read_held(conn, files: Iterable[str], table: str = "transparency_meetings") -> Tuple[Dict[str, dict], List[dict]]:
    """Export rows of these files (key, id, hash: small) and every row still from pages."""
    with conn.cursor() as cur:
        cur.execute(f"""SELECT export_key, id, content_hash, source_file FROM {table}
                        WHERE source = 'commission_export' AND source_file = ANY(%s)""", (list(files),))
        held = {k: {"id": i, "content_hash": h, "source_file": f} for k, i, h, f in cur.fetchall()}
        cur.execute(f"""SELECT id, meeting_date, subject, host_role, host_name, host_cabinet, host_department, host_dg,
                               first_seen, merged_ids FROM {table} WHERE source = 'page'""")
        cols = [d[0] for d in cur.description]
        pages = [dict(zip(cols, r)) for r in cur.fetchall()]
    return held, pages


# ---------------------------------------------------------------- network and cursors

def _get(url: str, method: str = "GET", timeout: int = 180) -> Tuple[bytes, dict]:
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return (r.read() if method == "GET" else b""), dict(r.headers)
        except Exception as e:  # noqa: BLE001 - retried, then raised
            last = e
            time.sleep(5 * (attempt + 1))
    raise last


def read_cursor(conn, name: str) -> Optional[dict]:
    with conn.cursor() as cur:
        cur.execute("SELECT cursor_value, updated_at FROM job_cursors WHERE job_key = %s", (f"commission_meetings_{name}",))
        row = cur.fetchone()
    if not row:
        return None
    value = json.loads(row[0])
    value["updated_at"] = row[1]
    return value


def save_cursor(conn, name: str, value: dict, note: str) -> None:
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO job_cursors (job_key, cursor_value, note, updated_at) VALUES (%s, %s, %s, now())
                       ON CONFLICT (job_key) DO UPDATE SET cursor_value = EXCLUDED.cursor_value,
                           note = EXCLUDED.note, updated_at = now()""",
                    (f"commission_meetings_{name}", json.dumps(value), note))


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--files", help="read the XML files from this folder instead of downloading them")
    ap.add_argument("--force", action="store_true", help="read every file even when it has not changed")
    ap.add_argument("--max-removed", type=int, default=200,
                    help="stop if more export rows would be removed than this (a file the Commission cut short)")
    args = ap.parse_args(argv)

    import psycopg2
    db_url = get_env("DATABASE_URL")
    if not db_url:
        print("[FATAL] DATABASE_URL missing")
        return 1
    import psycopg2.extras
    psycopg2.extras.register_uuid()  # uuid and uuid[] come back as UUID objects, not as the text '{...}'
    conn = psycopg2.connect(db_url.replace("postgresql+psycopg2://", "postgresql://", 1))
    conn.autocommit = False

    to_read: Dict[str, bytes] = {}
    fingerprints: Dict[str, dict] = {}
    for name in FILES:
        cursor = read_cursor(conn, name)
        if args.files:
            data = (Path(args.files) / f"{name}.xml").read_bytes()
        else:
            if cursor and not args.force:
                _, headers = _get(EXPORT_URL.format(name=name), method="HEAD", timeout=60)
                size = int(headers.get("Content-Length") or -1)
                age = dt.datetime.now(dt.timezone.utc) - cursor["updated_at"]
                if size == cursor.get("length") and age < dt.timedelta(days=7):
                    print(f"[INFO] {name}: same size as the copy read in full {age.days} days ago; skipped")
                    continue
            data, _ = _get(EXPORT_URL.format(name=name))
        sha = hashlib.sha256(data).hexdigest()
        if cursor and cursor.get("sha256") == sha and not args.force:
            print(f"[INFO] {name}: unchanged since it was last read in full; skipped")
            if args.apply:
                save_cursor(conn, name, {k: v for k, v in cursor.items() if k != "updated_at"},
                            f"unchanged (checked {dt.date.today()})")
            continue
        to_read[name] = data
        fingerprints[name] = {"sha256": sha, "length": len(data), "previous": cursor}
    conn.commit()
    if not to_read:
        print("[OK] no file changed: nothing to do")
        return 0

    lists = {f"college{c}": _get(f"{BASE}/listcommissioners?collegeid={c}", timeout=60)[0].decode("utf-8", "replace")
             for c in (0, 1, 2)}
    for lst in ("listdg", "listea"):
        lists[lst] = _get(f"{BASE}/{lst}", timeout=60)[0].decode("utf-8", "replace")
    pages = host_pages(lists)

    rows: List[dict] = []
    for name, data in to_read.items():
        generated, meetings = parse_export(data, name)
        if not meetings:
            print(f"[FATAL] {name}: the file holds no meeting")
            return 1
        built, refused = build_rows(meetings, pages)
        prev = (fingerprints[name]["previous"] or {}).get("meetings_from_floor")
        if prev and len(built) < prev * (1 - MAX_SHRINK) and not args.force:
            print(f"[FATAL] {name}: {len(built)} meetings from {FLOOR}, {prev} last time: a file cut short? (--force reads it)")
            return 1
        no_page = sum(1 for r in built if r["source_url"] == DATASET_PAGE)
        print(f"[INFO] {name}: generated {generated}, {len(meetings)} meetings, {len(built)} from {FLOOR}, "
              f"{refused} with an unreadable date, {no_page} without a host page")
        fingerprints[name].update({"generated_on": generated, "meetings_from_floor": len(built)})
        rows += built

    held, page_rows = read_held(conn, to_read)
    plan = plan_changes(rows, held, page_rows, to_read)
    print(f"[INFO] plan: insert {len(plan['inserts'])}, update {len(plan['updates'])} (of which {plan['adopted']} page rows "
          f"become their meeting), unchanged {plan['unchanged']}, page rows folded {len(plan['removed_pages'])}, "
          f"page rows kept {plan['pages_kept']}, export rows no longer listed {len(plan['removed_exports'])}")
    if len(plan["removed_exports"]) > args.max_removed:
        print(f"[FATAL] {len(plan['removed_exports'])} export rows would be removed (limit {args.max_removed})")
        return 1
    if not args.apply:
        conn.rollback()
        print("[DRY RUN] nothing written")
        return 0
    done = apply_plan(conn, plan)
    for name, fp in fingerprints.items():
        save_cursor(conn, name, {k: v for k, v in fp.items() if k != "previous"},
                    f"read in full: generated {fp['generated_on']}, {fp['meetings_from_floor']} meetings from {FLOOR}")
    conn.commit()
    print(f"[OK] written: {done}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
