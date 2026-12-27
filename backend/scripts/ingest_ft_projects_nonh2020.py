"""
Ingest EU F&T Portal NON-H2020 funded projects (SEDIA_NONH2020_PROD).

The F&T projects-results page (.../opportunities/projects-results) is backed by
a dedicated index, apiKey=SEDIA_NONH2020_PROD, holding funded projects from the
NON-research programmes (CEF, LIFE, Digital, AMIF/ISF, external action, etc.):
data our CORDIS ingest (H2020/FP7/Horizon) does NOT have. It is read directly
over HTTPS, one request a second, with our own User-Agent.

Stored in ft_funded_projects (framework_programme = the programme abbreviation,
e.g. CEF / LIFE / NDICI) so /api/v2/funding/ft-funded-projects?framework_programme=
returns them alongside the CORDIS rows. Upsert on project_id.

Run:
    python3.12 backend/scripts/ingest_ft_projects_nonh2020.py --probe
    python3.12 backend/scripts/ingest_ft_projects_nonh2020.py            # dry run
    python3.12 backend/scripts/ingest_ft_projects_nonh2020.py --apply

Weekly tier since 23 Oct 2026 (api/cron.py), followed by the status rule
(services/funding/project_status.py). A run that writes nothing exits 1; a slice
not read in full (refused, over the paging cap, or not reached within --budget)
is reported as degraded, so a partial read is never recorded as a full one.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from typing import Any, Dict, List, Optional

import psycopg2
from urllib import error, request

from ingest_funding_sedia import USER_AGENT, _multipart, get_env

# backend/ on the path so the shared country normaliser is importable from a
# scripts/-relative run (same convention as the other cron scripts).
from pathlib import Path as _Path  # noqa: E402
sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
from services.tenders.country_codes import normalise_country  # noqa: E402
from services.sql_upsert_guard import only_if_changed  # noqa: E402
from services import retention  # noqa: E402

PROJECT_URL = ("https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/"
               "opportunities/projects-details/{pid}")
APIKEY = "SEDIA_NONH2020_PROD"
SEARCH_URL = ("https://api.tech.ec.europa.eu/search-api/prod/rest/search"
              f"?apiKey={APIKEY}&text=***&pageSize={{size}}&pageNumber={{page}}")

# Research programmes we already hold (CORDIS): excluded so we ingest only the
# genuinely-new non-research projects (Erasmus, Creative Europe, CEF, LIFE,
# AMIF/ISF, external action, ...).
RESEARCH = ["H2020", "FP7", "HORIZON", "HORIZON2027", "EURATOM", "FP6", "FP5"]
FIELDS = ["title", "projectId", "acronym", "participants", "programAbbreviation", "programmes",
          "status", "objective", "startDate", "endDate", "ecMaxContribution", "totalCost",
          "frameworkProgramme"]
# The index caps paging at offset 10,000, so the corpus is read in startDate slices.
RETRY_STATUSES = (429, 500, 502, 503, 504)
DOWN_AFTER = 3          # this many slices in a row that fail on page 1: the index is down, stop


def _year_range(year: int, upto: Optional[int] = None) -> Dict[str, Any]:
    gte = int(dt.datetime(year, 1, 1).timestamp() * 1000)
    lte = int(dt.datetime(upto or year, 12, 31, 23, 59, 59).timestamp() * 1000)
    return {"range": {"startDate": {"gte": gte, "lte": lte}}}


def _year_query(year: Optional[int], outside: Optional[tuple] = None):
    """Non-research projects of one startDate year, or (`outside`) those no year
    slice holds: no startDate, or one outside the sliced years.

    startDate (the real project start) partitions the corpus evenly: every year
    is well under the API's 10k pagination cap (es_SortDate clusters everything
    in 2024-26 and overflows the cap, so it is NOT used for slicing).
    """
    must = [{"terms": {"language": ["en"]}}]
    must_not = [{"terms": {"programAbbreviation": RESEARCH}}]
    if year is not None:
        must.append(_year_range(year))
    if outside is not None:
        must_not.append(_year_range(outside[0], outside[1]))
    return {"bool": {"must": must, "must_not": must_not}}


def _first(v):
    if isinstance(v, list):
        return v[0] if v else None
    return v


def _num(v) -> Optional[float]:
    v = _first(v)
    if v in (None, ""):
        return None
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def _date(v) -> Optional[dt.datetime]:
    v = _first(v)
    if not v:
        return None
    try:
        return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return None


def _coordinator(participants: Any) -> Dict[str, Optional[str]]:
    """Pull the coordinator's name, PIC and country out of SEDIA's participants.

    SEDIA returns `participants` as a JSON STRING holding an array of
    participant objects, not as structured data:

        '[{"role":"coordinator","pic":910827867,
           "legalName":"INSTITUTO NACIONAL DE ESTADISTICA",
           "postalAddress":{...,"countryCode":{"abbreviation":"ES"}}}, ...]'

    This used to be stored with `str(coordinator)[:300]`, which put the raw
    JSON into a column called coordinator_name and cut it 300 characters in,
    mid-string. All 28,125 rows carrying it are EXACTLY 300 characters long and
    none is parseable. Two consequences that reached users: the Tenderator had
    to grow `_clean_coordinator` to stop the feed rendering JSON at people, and
    ft_participants could only be rebuilt by regex-scraping the surviving head
    of each string.

    Returns the fields we actually want. Anything unreadable comes back None
    rather than as a blob.
    """
    out: Dict[str, Optional[str]] = {"name": None, "pic": None, "country": None}
    if not participants:
        return out

    # Unwrap ONLY the SEDIA wrapper: a list whose single element is the JSON
    # string. A list of participant DICTS must survive intact, or taking [0]
    # here picks whichever participant SEDIA happened to list first and the
    # role preference below never gets to choose the coordinator.
    candidate = participants
    if isinstance(candidate, list) and candidate and isinstance(candidate[0], str):
        candidate = candidate[0]
    if isinstance(candidate, str):
        text_value = candidate.strip()
        if text_value.startswith("[") or text_value.startswith("{"):
            try:
                candidate = json.loads(text_value)
            except (ValueError, TypeError):
                # Not parseable (e.g. an already-truncated legacy value). A
                # plain name is still worth keeping; a JSON fragment is not.
                return {"name": None, "pic": None, "country": None}
        else:
            return {"name": text_value[:500] or None, "pic": None, "country": None}

    entries = candidate if isinstance(candidate, list) else [candidate]
    entries = [e for e in entries if isinstance(e, dict)]
    if not entries:
        return out

    # Prefer the entry that says it coordinates; fall back to the first.
    chosen = next(
        (e for e in entries if str(e.get("role", "")).lower() == "coordinator"),
        entries[0],
    )

    name = chosen.get("legalName") or chosen.get("shortName")
    out["name"] = str(name).strip()[:500] if name else None
    pic = chosen.get("pic")
    out["pic"] = str(pic).strip() if pic else None

    postal = chosen.get("postalAddress")
    country_raw = chosen.get("country")
    if not country_raw and isinstance(postal, dict):
        code = postal.get("countryCode")
        if isinstance(code, dict):
            country_raw = code.get("abbreviation")
        elif code:
            country_raw = code
    out["country"] = normalise_country(country_raw)
    return out


def normalise(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    md = result.get("metadata") or {}
    pid = _first(md.get("projectId")) or _first(md.get("identifier")) or result.get("reference")
    title = _first(md.get("title")) or result.get("title")
    if not pid or not title:
        return None
    programme = (_first(md.get("programAbbreviation")) or _first(md.get("programmes"))
                 or _first(md.get("frameworkProgramme")))
    coordinator = _coordinator(md.get("participants"))
    return {
        "project_id": str(pid),
        "project_acronym": _first(md.get("acronym")),
        "title": title,
        "objective": _first(md.get("objective")),
        "framework_programme": str(programme) if programme else "NON-H2020",
        "coordinator_name": coordinator["name"],
        "coordinator_country": coordinator["country"],
        # The PIC is the F&T Portal's stable key for an organisation and the
        # join to ft_participants. It used to survive only inside the truncated
        # blob; migration 212 gives it a column.
        "coordinator_pic": coordinator["pic"],
        "source_status": _first(md.get("status")),
        "start_date": _date(md.get("startDate")),
        "end_date": _date(md.get("endDate")),
        "eu_contribution": _num(md.get("ecMaxContribution")),
        "total_cost": _num(md.get("totalCost")),
        "source_url": PROJECT_URL.format(pid=pid),
        "published_at": _date(md.get("startDate")) or _date(md.get("es_SortDate")),
    }


# Skip a project this read would not change (O237, 9 Nov 2026): every run rewrote every project it
# read (560,344 updates on 115,437 rows since 18 Oct), which kept the table's visibility map
# stale, so the awards total's index-only count fetched 26,383 heap rows (5.5 s). Built from the
# SET list itself (services/sql_upsert_guard.py). scraped_at and last_updated always differ
# (NOW()); nothing reads scraped_at, and the touch trigger owns last_updated.
_PROJECT_SET = """
    title=EXCLUDED.title, objective=EXCLUDED.objective,
    framework_programme=EXCLUDED.framework_programme,
    -- The source word only; the served status is services/funding/project_status.py's (23 Oct 2026).
    source_status=EXCLUDED.source_status,
    start_date=COALESCE(EXCLUDED.start_date, ft_funded_projects.start_date),
    end_date=COALESCE(EXCLUDED.end_date, ft_funded_projects.end_date),
    eu_contribution=EXCLUDED.eu_contribution, total_cost=EXCLUDED.total_cost,
    -- Only overwrite the coordinator when the new read actually has one, so a
    -- re-run that hits a sparse payload cannot blank a name we already hold.
    coordinator_name=COALESCE(EXCLUDED.coordinator_name, ft_funded_projects.coordinator_name),
    coordinator_country=COALESCE(EXCLUDED.coordinator_country, ft_funded_projects.coordinator_country),
    coordinator_pic=COALESCE(EXCLUDED.coordinator_pic, ft_funded_projects.coordinator_pic),
    scraped_at=NOW(),
    last_updated=NOW()"""

UPSERT = """
INSERT INTO ft_funded_projects
    (project_id, project_acronym, title, objective, framework_programme,
     coordinator_name, coordinator_country, coordinator_pic, status, source_status, start_date, end_date,
     eu_contribution, total_cost,
     cost_currency, source_url, is_test, published_at, scraped_at, last_updated)
VALUES (%(project_id)s, %(project_acronym)s, %(title)s, %(objective)s,
        %(framework_programme)s, %(coordinator_name)s, %(coordinator_country)s,
        %(coordinator_pic)s, 'unknown', %(source_status)s, %(start_date)s,
        %(end_date)s, %(eu_contribution)s, %(total_cost)s, 'EUR', %(source_url)s,
        false, %(published_at)s, NOW(), NOW())
ON CONFLICT (project_id) DO UPDATE SET
""" + _PROJECT_SET + only_if_changed(
    _PROJECT_SET, "ft_funded_projects", skip=("scraped_at", "last_updated")) + "\n"



def _search(query: Dict[str, Any], page: int, size: int, *, sleep=None) -> Optional[Dict[str, Any]]:
    """One page of the index, or None when it could not be read after three tries.

    Plain HTTPS with our own User-Agent: until 27 Dec 2026 this ran inside a
    headless Chromium posing as a Mac Chrome, which hung the weekly run to its
    3,600 s kill. The index answers our own client (200 in 0.2 to 2.4 s)."""
    # projectId is a total order. Sorted by startDate, pages shared start days and the
    # index repeated some projects and never served others (737 of 31,838 on 27 Dec 2026).
    body, ctype = _multipart({"sort": {"order": "ASC", "field": "projectId"}, "query": query,
                              "languages": ["en"], "displayFields": FIELDS})
    req = request.Request(SEARCH_URL.format(size=size, page=page), data=body, method="POST",
                          headers={"Content-Type": ctype, "Accept": "application/json",
                                   "User-Agent": USER_AGENT})
    for attempt in range(3):
        try:
            with request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except error.HTTPError as e:
            print(f"    [HTTP {e.code}] page {page}")
            if e.code not in RETRY_STATUSES:
                return None
        except (OSError, ValueError) as e:   # URLError, timeouts, an unparseable body
            print(f"    [{type(e).__name__}] page {page}: {str(e)[:80]}")
        if attempt < 2:
            (sleep or time.sleep)(5 * (attempt + 1))   # looked up late, so a test can stop the waiting
    return None


def crawl(*, apply: bool, max_pages: int, size: int, probe: bool,
          year_from: int, year_to: int, budget: float = 2700.0, pause: float = 1.0):
    """(written, problems) or None for a probe. `problems` names every slice not
    read in full: refused, short of the index's own total, or not reached before
    the time budget."""
    if probe:
        data = _search(_year_query(None), 1, size) or {}
        print(f"[PROBE] non-research total={data.get('totalResults')}")
        import collections
        prog = collections.Counter()
        for r in data.get("results") or []:
            row = normalise(r)
            if row:
                prog[row["framework_programme"]] += 1
        print("  programmes (page1):", dict(prog.most_common(15)))
        return None

    conn = psycopg2.connect(get_env("DATABASE_URL")) if apply else None
    cur = conn.cursor() if conn else None
    held = _held_ids()
    left_out = 0
    written = 0
    new_ids: List[str] = []
    seen: set = set()
    problems: List[str] = []
    started = time.monotonic()
    slices = [(str(y), _year_query(y)) for y in range(year_to, year_from - 1, -1)]
    slices.append(("outside", _year_query(None, outside=(year_from, year_to))))
    down = 0
    for n, (label, query) in enumerate(slices):
        if down >= DOWN_AFTER:
            problems.append(f"index down, not read: {', '.join(x for x, _ in slices[n:])}")
            break
        if time.monotonic() - started > budget:
            problems.append(f"time budget of {budget:.0f}s reached, not read: "
                            f"{', '.join(x for x, _ in slices[n:])}")
            break
        pnum, total, records, year_written = 1, 0, 0, 0
        in_slice: set = set()
        refused = False
        while pnum <= max_pages:
            data = _search(query, pnum, size)
            sleep_after = pause
            if data is None:
                problems.append(f"{label} p{pnum} refused")
                refused = True
                down = down + 1 if pnum == 1 else 0
                break
            down = 0
            total = int(data.get("totalResults") or 0)
            results = data.get("results") or []
            for r in results:
                row = normalise(r)
                if not row:
                    continue
                records += 1
                in_slice.add(row["project_id"])
                fresh = row["project_id"] not in seen
                seen.add(row["project_id"])
                if not fresh:
                    continue
                if row["project_id"] not in held and retention.expired_project(row["end_date"]):
                    left_out += 1   # retention deletes it; writing it would bring it back weekly
                    continue
                if cur:
                    try:
                        cur.execute(UPSERT, row); written += 1; year_written += 1
                    except Exception as exc:  # noqa: BLE001
                        conn.rollback(); problems.append(f"{label} {row['project_id']} not written")
                        print(f"    [DB ERR] {row['project_id']}: {str(exc)[:80]}")
                elif row["project_id"] not in held:
                    new_ids.append(row["project_id"])
            if conn:
                conn.commit()
            if not results or len(results) < size or pnum * size >= total or pnum * size >= 10000:
                break
            if time.monotonic() - started > budget:
                problems.append(f"{label} stopped at p{pnum} by the time budget")
                break
            pnum += 1
            time.sleep(sleep_after)
        if total > 10000 and pnum * size >= 10000:
            problems.append(f"{label} holds {total}, over the 10,000 paging cap")
        elif not refused and len(in_slice) < total:
            problems.append(f"{label} short: {len(in_slice)} distinct projects of {total}")
        print(f"[{label}] index {total}, records {records}, distinct {len(in_slice)}, written {year_written}")
        time.sleep(pause)
    if conn:
        conn.close()
    if left_out:
        print(f"[retention] {left_out} project(s) ended before 2019 and not held: not written")
    if not apply:
        print(f"[DRY-RUN] {len(seen)} project(s) read, {len(new_ids)} not held yet, "
              f"e.g. {', '.join(new_ids[:5]) or 'none'}. Nothing written.")
    else:
        print(f"\n[DONE] read={len(seen)} written={written}")
    return written, problems


def _held_ids() -> set:
    conn = psycopg2.connect(get_env("DATABASE_URL"))
    try:
        conn.set_session(readonly=True)
        with conn.cursor() as cur:
            cur.execute("SELECT project_id FROM ft_funded_projects")
            return {r[0] for r in cur.fetchall()}
    finally:
        conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true", help="Fetch page 1 only, print, no DB read or write.")
    ap.add_argument("--apply", action="store_true", help="Write to DB (default: dry run, reads only).")
    ap.add_argument("--max-pages", type=int, default=100)
    ap.add_argument("--page-size", type=int, default=100)
    ap.add_argument("--year-from", type=int, default=2014)
    ap.add_argument("--year-to", type=int, default=2027)
    ap.add_argument("--budget", type=float, default=2700.0,
                    help="Stop cleanly after this many seconds and report the run degraded "
                         "(the cron kills it at 3600).")
    args = ap.parse_args(argv)
    out = crawl(apply=args.apply, max_pages=args.max_pages, size=args.page_size, probe=args.probe,
                year_from=args.year_from, year_to=args.year_to, budget=args.budget)
    if out is None:                      # --probe
        return 0
    written, problems = out
    if args.apply and not written:
        print(f"[ERROR] no project written ({'; '.join(problems) or 'the index listed none'})")
        return 1
    if problems:
        print(f"[SYNC_STATUS] degraded: the index was not read in full: {'; '.join(problems)[:600]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
