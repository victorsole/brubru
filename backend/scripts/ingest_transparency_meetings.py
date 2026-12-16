"""
BACKUP, UNSCHEDULED since 16 Dec 2026 (O275): transparency_meetings is filled from the Commission's own
exports by scripts/sync_commission_meetings_exports.py. This page scraper stays as the way to fetch the
meetings again from the site's pages if the exports ever fall short. The 1,383 pages it last read, and the
31,853 rows it had built, are backed up as CSV (docs/data_quality/backups/commission_meetings_pages_2026_12_16/).
A row it adds is a 'page' row; the exports job folds it into its meeting when a file carries it.

Ingest Commission Transparency Initiative meetings register into
transparency_meetings.

The /api/v1/meetings endpoint surfaces these — they're meetings between
Commission officials (Commissioners, cabinet members, DG/EA directors)
and external interest representatives, with the lobbyist's Transparency
Register ID. Distinct from the public commissioner agenda (#6) which is
the daily schedule.

Source (HTML pages, no JSON API):
  https://ec.europa.eu/transparency-initiative/meetings/listcommissioners?collegeid=0
  https://ec.europa.eu/transparency-initiative/meetings/listdg
  https://ec.europa.eu/transparency-initiative/meetings/listea
  https://ec.europa.eu/transparency-initiative/meetings/meeting/{type}?id={uuid}&page={N}
    type ∈ {commissioner, cabinet, dg, ea}

Each meeting page renders a table with: Commission Representative(s),
Date (DD/MM/YYYY), Location, Interest representative(s), Subject matter,
Minutes link.

Run:
    python3.12 backend/scripts/ingest_transparency_meetings.py            # dry-run, 5 hosts
    python3.12 backend/scripts/ingest_transparency_meetings.py --apply
    python3.12 backend/scripts/ingest_transparency_meetings.py --apply --type dg --limit 50
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import psycopg2
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[2]
ENV = ROOT / ".env"
USER_AGENT = "Mozilla/5.0 (compatible; BrubruIngest/1.0) Chrome/151.0.0.0"
BASE = "https://ec.europa.eu/transparency-initiative/meetings"

# The register's link text is boilerplate plus the department's own name:
# "Information on meetings held by Directorate-General for Trade". The name is what the
# source says; the ACRONYM is not on the page at all, so it is resolved against the
# curated map and left NULL when that map does not carry the spelling. Deriving an
# acronym from a name we have not matched would be inventing an identifier.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from knowledge_base.eu_calendar_institutions import COMMISSION_DG_NAME  # noqa: E402

_HOST_PREFIX_RE = re.compile(r"^\s*information on meetings held by\s+", re.I)
_DG_PREFIX_RE = re.compile(r"^\s*directorate[-\s]general for\s+", re.I)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


_DG_BY_NAME = {_norm(v): k for k, v in COMMISSION_DG_NAME.items()}


def department_name(raw_host_name: str) -> Optional[str]:
    """The department as the source names it, boilerplate prefix removed."""
    core = _HOST_PREFIX_RE.sub("", raw_host_name or "").strip()
    return core[:255] or None


_ROLE_PREFIX_RE = re.compile(
    r"^\s*(?:the\s+)?(?:president|executive vice-president|vice-president|high representative"
    r"(?: of the union for foreign affairs and security policy)?(?:\s*(?:/|and)\s*vice-president)?"
    r"|commissioner)\s+", re.I)


def member_name(raw_host_name: str) -> Optional[str]:
    """'Information on meetings held by Commissioner Jessika Roswall' -> 'Jessika Roswall'."""
    core = department_name(raw_host_name) or ""
    return _ROLE_PREFIX_RE.sub("", core).strip() or core or None


def cabinet_name(raw_host_name: str) -> Optional[str]:
    """'Information on meetings held by Executive Vice-President Raffaele Fitto' (a cabinet
    page) -> 'Cabinet of Executive Vice-President Raffaele Fitto'."""
    core = department_name(raw_host_name) or ""
    if not core:
        return None
    # The link text reads "... Stéphane Séjourné's cabinet".
    core = re.sub(r"[’']s cabinet$", "", core, flags=re.I).strip()
    # The High Representative's full title would not fit the column (100 characters).
    core = re.sub(r"^High Representative of the Union for Foreign Affairs and Security Policy and Vice-President",
                  "High Representative and Vice-President", core, flags=re.I)
    return (core if core.lower().startswith("cabinet") else f"Cabinet of {core}")[:100]


def dg_acronym(raw_host_name: str) -> Optional[str]:
    """The DG acronym when the curated map carries this exact name, else None.

    37 of the register's 52 DG hosts resolve. The 15 that do not are services, offices
    and task forces that are not DGs, plus naming drift ("Trade" vs "Trade and Economic
    Security"). They store NULL, which reads as not-resolved, never as a wrong DG.
    """
    core = department_name(raw_host_name) or ""
    return _DG_BY_NAME.get(_norm(_DG_PREFIX_RE.sub("", core)))



def get_env(k: str) -> str:
    """The value from the process environment, else from the repo-root .env.

    The environment comes FIRST because that is the only one that exists where this
    runs in production: the Railway container has no .env file, so a .env-only reader
    returns "" and the job dies with "DATABASE_URL missing". Three jobs scheduled on
    28 Sep 2026 failed every run that way while working perfectly on a laptop.
    """
    import os
    value = os.environ.get(k)
    if value:
        return value
    if not ENV.exists():
        return ""
    for line in ENV.read_text().splitlines():
        if line.startswith(f"{k}="):
            return line.split("=", 1)[1].strip()
    return ""


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="replace")


_UUID_RE = re.compile(r"id=([0-9a-f-]{36})")


def list_hosts(host_type: str) -> List[Dict[str, str]]:
    """Return a list of {'uuid': ..., 'name': ..., 'kind': ...}."""
    if host_type == "commissioner":
        url = f"{BASE}/listcommissioners?collegeid=0"
    elif host_type == "dg":
        url = f"{BASE}/listdg"
    elif host_type == "ea":
        url = f"{BASE}/listea"
    else:
        raise ValueError(host_type)

    soup = BeautifulSoup(fetch(url), "html.parser")
    hosts: List[Dict[str, str]] = []
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "meeting/" not in href:
            continue
        m = _UUID_RE.search(href)
        if not m:
            continue
        u = m.group(1)
        if u in seen:
            continue
        seen.add(u)
        kind = ("commissioner" if "meeting/commissioner" in href
                else "cabinet" if "meeting/cabinet" in href
                else "dg" if "meeting/dg" in href
                else "ea" if "meeting/ea" in href
                else host_type)
        name = a.get_text(" ", strip=True) or "?"
        hosts.append({"uuid": u, "name": name[:200], "kind": kind})
    return hosts


def parse_date(s: str) -> Optional[datetime]:
    s = (s or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def parse_meetings_page(host: Dict[str, str], page: int) -> List[Dict[str, object]]:
    url = f"{BASE}/meeting/{host['kind']}?id={host['uuid']}&page={page}"
    try:
        html = fetch(url)
    except Exception:
        return []
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table")
    if not table:
        return []
    # Read the column order from the HEADER instead of assuming it.
    #
    # The two tables are NOT the same shape (measured 22 September 2026):
    #   cabinet      -> Commission Representative(s) | Date | Location |
    #                   Interest representative(s) | Subject matter
    #   commissioner -> Date | Location | Interest representative(s) |
    #                   Subject matter | Minutes        (no representative column)
    #
    # The old code hardcoded the cabinet order, so on a commissioner page
    # cells[1] was Location, `parse_date` returned None and EVERY row hit the
    # `continue`. The run then printed "0 meetings" per host and moved on, which
    # is why `transparency_meetings` held 17,188 CABINET rows and not one
    # COMMISSIONER row -- including none for the Commission President -- while
    # the scraper reported success for all 54 hosts.
    # Collapse whitespace: the live header cells carry embedded newlines and tabs
    # ("interest\n\t\t\trepresentative(s)"), so a contiguous-substring match on the
    # raw text finds nothing.
    header_cells = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)).strip().lower()
                    for c in table.find_all("tr")[0].find_all(["th", "td"])]

    def col(*needles: str) -> Optional[int]:
        for i, h in enumerate(header_cells):
            if any(n in h for n in needles):
                return i
        return None

    i_date = col("date")
    i_loc = col("location")
    i_org = col("interest representative")
    i_subj = col("subject")
    i_rep = col("commission representative")

    if i_date is None or i_org is None:
        # An unrecognised header is a PARSER failure, not an empty agenda.
        print(f"    [WARN] {host['kind']} {host['uuid'][:8]}: unrecognised table header "
              f"{header_cells}; skipping rather than silently returning 0 rows")
        return []

    rows = []
    for tr in table.find_all("tr")[1:]:
        cells = tr.find_all(["td", "th"])
        needed = max(x for x in (i_date, i_loc, i_org, i_subj, i_rep) if x is not None)
        if len(cells) <= needed:
            continue

        def cell(i: Optional[int], sep: str = " ") -> str:
            return cells[i].get_text(sep, strip=True) if i is not None else ""

        rep = cell(i_rep, "\n")
        date_text = cell(i_date)
        location = cell(i_loc)
        organisation = cell(i_org)
        subject = cell(i_subj)

        meeting_date = parse_date(date_text)
        if not meeting_date:
            continue

        rep_lines = [l.strip() for l in rep.splitlines() if l.strip()]
        # A Commissioner's page has no "Commission representative" column: the host is the
        # Commissioner, named in the page's link text. That text went in whole, so 612
        # meetings were hosted by "Information on meetings held by Commissioner Jessika
        # Roswall" (16 Oct 2026).
        host_name = rep_lines[0] if rep_lines else member_name(host["name"])
        representatives = "; ".join(rep_lines[1:]) if len(rep_lines) > 1 else None

        rows.append({
            "id": str(uuid.uuid4()),
            "host_uuid": host["uuid"],
            "host_name": host_name[:200],
            "host_role": host["kind"].upper(),
            # host_dg is a VARCHAR(20) ACRONYM column that the API maps back to a name.
            # Writing host["name"] here put a 45-121 character sentence in it, so every
            # insert for every DG host raised "value too long" and not one DG meeting was
            # ever stored (migration 253).
            "host_dg": dg_acronym(host["name"]) if host["kind"] == "dg" else None,
            "host_department": department_name(host["name"]),
            # "Cabinet of Executive Vice-President Raffaele Fitto", not the page's link text.
            "host_cabinet": cabinet_name(host["name"]) if host["kind"] == "cabinet" else None,
            "meeting_date": meeting_date.date(),
            "location": location[:200] if location else None,
            "subject": (subject or organisation)[:1000],
            "organisation_met": organisation[:500] if organisation else "(unknown)",
            "transparency_register_id": None,
            "organisation_type": None,
            "representatives": representatives,
            "source_url": url,
            "policy_areas": [],
            "related_celex": [],
        })
    return rows


def fetch_all_meetings_for_host(host: Dict[str, str], max_pages: int = 50) -> List[Dict[str, object]]:
    all_rows: List[Dict[str, object]] = []
    for page in range(1, max_pages + 1):
        rows = parse_meetings_page(host, page)
        if not rows:
            break
        all_rows.extend(rows)
        time.sleep(0.15)
    return all_rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--type", choices=("commissioner", "dg", "ea", "all"), default="all")
    ap.add_argument("--limit", type=int, default=5,
                    help="Cap number of hosts processed (per type)")
    ap.add_argument("--max-pages", type=int, default=50)
    ap.add_argument("--max-seconds", type=int, default=0,
                    help="Stop cleanly after this many seconds (0 = no budget). The warm "
                         "tier passes one below its own timeout so the run ends itself "
                         "rather than being killed mid-host.")
    args = ap.parse_args()

    db_url = get_env("DATABASE_URL")
    if not db_url:
        print("[FATAL] DATABASE_URL missing")
        sys.exit(1)

    types = ("commissioner", "dg", "ea") if args.type == "all" else (args.type,)
    all_hosts: List[Dict[str, str]] = []
    for t in types:
        hosts = list_hosts(t)
        print(f"[INFO] {t}: {len(hosts)} hosts found")
        if args.limit:
            hosts = hosts[: args.limit]
        all_hosts.extend(hosts)

    inserted = already_held = total_meetings = rejected = 0
    conn = psycopg2.connect(db_url) if args.apply else None
    cur = conn.cursor() if conn else None

    started = time.time()
    budget_hit = False
    host_i = 0
    for host in all_hosts:
        # The tier kills this at 1800s. A full pass over 112 hosts takes longer than
        # that, so without a budget of its own the run was killed mid-host every time
        # and always covered the same prefix of the list. It now stops cleanly and the
        # next run resumes from where the register's own ordering leaves it.
        if args.max_seconds and time.time() - started > args.max_seconds:
            budget_hit = True
            print(f"  [BUDGET] {args.max_seconds}s reached after {host_i} host(s); stopping cleanly")
            break
        host_i += 1
        meetings = fetch_all_meetings_for_host(host, max_pages=args.max_pages)
        total_meetings += len(meetings)
        print(f"  [{host['kind']:12s}] {host['name'][:60]:60s} → {len(meetings):4d} meetings")
        if not args.apply or not meetings:
            continue
        for m in meetings:
            attempt = 0
            while attempt < 3:
                try:
                    # One SAVEPOINT per row. Without it a single rejected row (a value
                    # too long, a bad date) rolled back the open transaction and took
                    # every row already inserted for this host with it, so one bad row
                    # emptied a whole host's batch.
                    cur.execute("SAVEPOINT row_sp")
                    cur.execute(
                        """
                        INSERT INTO transparency_meetings
                          (id, host_uuid, host_name, host_role, host_dg, host_department,
                           host_cabinet,
                           meeting_date, location, subject, organisation_met,
                           transparency_register_id, organisation_type, representatives,
                           source_url, policy_areas, related_celex,
                           scraped_at, first_seen, last_updated)
                        VALUES
                          (%(id)s, %(host_uuid)s, %(host_name)s, %(host_role)s, %(host_dg)s,
                           %(host_department)s,
                           %(host_cabinet)s, %(meeting_date)s, %(location)s, %(subject)s,
                           %(organisation_met)s, %(transparency_register_id)s, %(organisation_type)s,
                           %(representatives)s, %(source_url)s, %(policy_areas)s, %(related_celex)s,
                           NOW(), NOW(), NOW())
                        ON CONFLICT (meeting_key) WHERE source = 'page' DO NOTHING
                        RETURNING id
                        """,
                        m,
                    )
                    # A meeting already held keeps its row and its id: the conflict is
                    # on meeting_key (migration 283), the register row's content. Until
                    # 8 Oct 2026 the only unique key was the random id, so this inserted
                    # every meeting again on every run (475,782 rows for 30,155 meetings)
                    # and counted each as "inserted".
                    if cur.fetchone():
                        inserted += 1
                    else:
                        already_held += 1
                    cur.execute("RELEASE SAVEPOINT row_sp")
                    break
                except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
                    print(f"    [RECONNECT] {exc}")
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = psycopg2.connect(db_url)
                    cur = conn.cursor()
                    attempt += 1
                except Exception as exc:
                    print(f"    [ERR] {m['meeting_date']}: {exc}")
                    rejected += 1
                    try:
                        # Roll back THIS ROW only; the host's other rows stay staged.
                        cur.execute("ROLLBACK TO SAVEPOINT row_sp")
                    except Exception:
                        try:
                            conn.rollback()
                        except Exception:
                            pass
                    break
        try:
            conn.commit()
        except Exception:
            conn = psycopg2.connect(db_url)
            cur = conn.cursor()

    if conn:
        try:
            conn.close()
        except Exception:
            pass

    print(f"[DONE] hosts={host_i}/{len(all_hosts)} meetings_parsed={total_meetings} "
          f"inserted={inserted} already_held={already_held} rejected={rejected}"
          f"{' (budget reached)' if budget_hit else ''}"
          f"{' (applied)' if args.apply else ' (dry-run)'}")

    # A rejected row is data the source gave us and we dropped. 16,504 DG meetings were
    # lost this way for months while the run still exited 0, so it is a failure now.
    if args.apply and rejected:
        print(f"[ERROR] {rejected} row(s) rejected by the database and lost")
        sys.exit(1)


if __name__ == "__main__":
    main()
