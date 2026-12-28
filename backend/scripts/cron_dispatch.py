#!/usr/bin/env python3
"""
Railway Cron Dispatcher (single-service pattern, set 14 May 2026).

Replaces the per-tier Railway cron services with ONE service that wakes up every
hour (CRON_SCHEDULE = "0 * * * *") and decides which tier(s) to fire based on
the current UTC time.

Why a single dispatcher: Railway bills per service. Five tier services = five
service minimums. One dispatcher service that wakes hourly = one minimum.

Schedule (from backend/config/sync_cadence.json):

    hot_6h    → 02, 08, 14, 20 Brussels time (DST-aware)   (every 6h)
    warm_12h  → 04, 13 Brussels time                      (twice a day)
    fast      → 01, 09, 15, 21 Brussels time
    economy   → 05/06/07 and 11/12/13 Brussels time (3 batches, twice a day)
    (the five above are aligned to GovClipping's 10:00 / 16:00 Brussels pulls)
    daily     → 03 Brussels time                          (every day)
    weekly    → Sunday hour 05 UTC                        (once per week)
    monthly   → 1st of month hour 02 UTC                  (once per month)
    daily-brief         → 10 Brussels time                (saves the day's headlines)
    cellar-reconcile    → Saturday 23 Brussels time               (once per week)
    authority-labels    → hour 17 UTC                     (NAL sync)
    journey-precompute  → hours 01, 09, 17 UTC            (legislative-journey AI, limit=8)

Each fire is a POST to the main backend (BACKEND_URL) at
    /api/cron/sync/<tier>
or
    /api/cron/<dedicated-endpoint>
with `Authorization: Bearer $CRON_SECRET`. The backend runs the sync and
returns a JSON summary.

Fail-soft EXECUTION, honest REPORTING (changed 22 September 2026). One tier
failing still does not stop the next. But the exit code is now 1 whenever any
tier, or any job inside a tier, failed -- so the Railway job goes red.

It used to exit 0 unconditionally, "the operator reads the log". No operator
reads a green log: ingestion was dead from 19 to 22 September 2026 and this
service reported success every hour throughout.

A job recorded as `degraded` does NOT make the run red. That status belongs to
an AUDIT source (SourceSpec.is_audit), which exits non-zero to report gaps it
found -- that is the auditor working. Counting it would paint every run red for
ever and the signal would die again, the other way round.

A source's SINGLE failure does not make the run red either (14 October 2026). In the
7 days to 14 Oct the run went red in 35 hours, and 16 of those were one failure that the
same source's next run did not repeat: a page that hung once (EIT, EEAS, EU GovTech), an
EU site briefly down (EP Open Data, eMeeting, the RegDel and COM registers). Red now means the
same source failed twice in a row, or failed with no good run for NO_GOOD_RUN_HOURS (a
weekly source, whose next try is days away). A first failure is printed on its own line
and stays in sync_runs and /api/sync/health. The facts come from the backend
(`previous_problem`, `last_good_at` on each ledger row); a row without them (an older
backend) is judged the old way, so a deploy order can never hide a failure.

Usage:
    BACKEND_URL=https://brubru-production.up.railway.app \\
    CRON_SECRET=... \\
    python scripts/cron_dispatch.py
"""

import datetime
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

# GovClipping pulls at 10:00 and 16:00 Brussels time (Jordi, 6 Oct 2026). The tiers
# that feed his calls are scheduled in Brussels LOCAL time so they finish before each
# pull, and the summer/winter switch (25 Oct, 29 Mar) moves them with it. Everything
# else stays on UTC.
try:
    BRUSSELS = ZoneInfo("Europe/Brussels")
except Exception:  # noqa: BLE001  no tz database in the image: never stop every sync over it
    BRUSSELS = None


def _brussels_hour(utc: datetime.datetime) -> int:
    """Brussels local hour. Falls back to the EU rule (summer time from the last Sunday
    of March to the last Sunday of October, switching at 01:00 UTC) without tzdata."""
    if BRUSSELS is not None:
        return utc.astimezone(BRUSSELS).hour

    def last_sunday(year: int, month: int) -> datetime.datetime:
        d = datetime.datetime(year, month, 31, 1, tzinfo=datetime.timezone.utc)
        return d - datetime.timedelta(days=(d.weekday() + 1) % 7)

    summer = last_sunday(utc.year, 3) <= utc < last_sunday(utc.year, 10)
    return (utc.hour + (2 if summer else 1)) % 24


BACKEND_URL = os.environ.get("BACKEND_URL", "https://brubru-production.up.railway.app")
CRON_SECRET = os.environ.get("CRON_SECRET", "")


# Railway's edge closes a request at ~300 seconds, and every real tier runs longer
# (fast 1,317s, warm 728s, daily 1,242s, economy 1,778s, measured 23 Sep 2026). The
# backend keeps working after the caller goes away, so a cut connection means "still
# running", not "failed". Fire, let go, then read what the container recorded.
EDGE_TIMEOUT = 280
DETACHED = "detached"
POLL_SECONDS = 60
MAX_WAIT_SECONDS = 50 * 60

# A tier may outlive one dispatcher run: the warm tier needs 60-79 minutes (32 sources,
# measured 9 Oct 2026) against the 50-minute wait, and calling that a failure mailed
# "Deploy crashed" after every warm run while no source had failed. So "still working at
# the deadline" is not a verdict. Every run judges the ledger rows that FINISHED since the
# previous run's verdict, which is recorded as a `cron_judged` mark at the database's own
# clock: the tail of a long tier is judged, exactly once, by the next run. A call in
# flight for longer than HUNG_SECONDS is the failure that remains.
HUNG_SECONDS = 3 * 3600
LEDGER_MINUTES = 360
FIRST_LOOKBACK_MINUTES = 70
JUDGED_KEY = "cron_judged"
OK_STATUSES = ("success", "ok", "skipped", "degraded")
# A failed source with no good run for this long is red on its first failure. A day and
# a half: every source that runs at least daily has had its retry by then, and a weekly
# or monthly one would otherwise wait days for its second failure. Not the registry's
# `stale_after_hours`: the news feeds' 7 hours is shorter than the 8-hour gap between
# their own runs, so it would make every single failure red again.
NO_GOOD_RUN_HOURS = 36
# Ledger rows that name items a source refused (services/news/write_guard.py: a NEW news item
# nobody could date is not written). They are written only when something is refused, so
# "no good run for 36 h" is true of every one after a quiet spell, and two sources' pages
# printing no date on consecutive runs is not a job that broke. A gap in a source's page,
# never red: listed as a first failure, in the ledger and on /api/sync/health (20 Oct 2026).
NEVER_RED_SUFFIXES = ("_undated_refused",)


def _fire(endpoint_path: str, timeout: int = 1800) -> dict:
    """POST to a backend cron endpoint with the Bearer token. Returns response dict or error."""
    url = f"{BACKEND_URL}{endpoint_path}"
    headers = {"Authorization": f"Bearer {CRON_SECRET}"}
    print(f"[FIRE] {url}", flush=True)
    try:
        req = urllib.request.Request(url, method="POST", headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode()
            try:
                data = json.loads(body)
                print(f"[OK]   {endpoint_path} → status={data.get('status', '?')}", flush=True)
                return data
            except json.JSONDecodeError:
                print(f"[OK]   {endpoint_path} → non-JSON response (len={len(body)})", flush=True)
                return {"status": "success", "raw": body[:500]}
    except urllib.error.HTTPError as e:
        # 502/504 from the edge = our connection was cut while the backend works on.
        if e.code in (502, 503, 504):
            print(f"[WAIT] {endpoint_path} → HTTP {e.code} from the edge; the tier runs on", flush=True)
            return {"status": DETACHED, "http_code": e.code}
        print(f"[ERR]  {endpoint_path} → HTTP {e.code}: {e.reason}", flush=True)
        return {"status": "failed", "http_code": e.code, "reason": str(e.reason)}
    except urllib.error.URLError as e:
        print(f"[WAIT] {endpoint_path} → connection dropped ({e.reason}); the tier runs on", flush=True)
        return {"status": DETACHED, "error": str(e.reason)}
    except TimeoutError as e:
        print(f"[WAIT] {endpoint_path} → read timed out; the tier runs on", flush=True)
        return {"status": DETACHED, "error": str(e)}
    # The edge cut the connection while the response was being read: `getresponse()` and `read()`
    # raise outside urlopen's URLError wrapping, so this used to fall into `failed` (27 Oct 2026:
    # precompute-journeys, RemoteDisconnected at 09:03:40; the backend finished it at 09:09:54).
    except (ConnectionResetError, ConnectionAbortedError, http.client.IncompleteRead) as e:
        print(f"[WAIT] {endpoint_path} → connection cut while reading ({type(e).__name__}); the tier runs on", flush=True)
        return {"status": DETACHED, "error": f"{type(e).__name__}: {e}"}
    except Exception as e:
        print(f"[ERR]  {endpoint_path} → {type(e).__name__}: {e}", flush=True)
        return {"status": "failed", "error": str(e)}


def _status_since(minutes: int) -> dict | None:
    """What the container has recorded, and what it is still working on (None if unreadable)."""
    url = f"{BACKEND_URL}/api/cron/runs-since?minutes={minutes}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {CRON_SECRET}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode()) or {}
    except Exception as e:  # noqa: BLE001
        print(f"[ERR]  runs-since → {type(e).__name__}: {e}", flush=True)
        return None


def _endpoint_path(endpoint: str) -> str:
    return endpoint.split("?")[0]


def _wait_for_detached(started: float, endpoints: list[str] | None = None) -> tuple[list[dict] | None, list[str]]:
    """Wait until the container is no longer working, then return what it recorded.

    Not "no new rows for a while": a row is written when a source FINISHES, and one
    source can work for seven minutes (votes_ep, 418s on 23 Sep) or, in the daily tier,
    for half an hour. A quiet ledger is a slow job as often as a finished tier, so the
    backend is asked what is in flight instead.
    """
    wanted = [_endpoint_path(e) for e in (endpoints or [])]
    last = None
    last_status = None
    while time.time() - started < MAX_WAIT_SECONDS:
        time.sleep(POLL_SECONDS)
        status = _status_since(int((time.time() - started) / 60) + 2)
        if status is None:
            continue
        last_status = status
        last = status.get("runs") or []
        in_flight = status.get("in_flight") or []
        if not in_flight:
            # Nothing in flight is not enough: a deploy replaces the container mid-tier
            # and the work simply stops. Only the backend's own record of reaching the
            # end counts, and that record dies with the process, which is what we want.
            completed = status.get("completed") or {}
            unfinished = [p for p in wanted
                          if float((completed.get(p) or {}).get("seconds_ago", 1e9)) > time.time() - started]
            return last, unfinished
        print(f"[WAIT] still running: {', '.join(in_flight)} ({len(last)} recorded)", flush=True)
    in_flight = (last_status or {}).get("in_flight") or []
    print(f"[WAIT] still working after {MAX_WAIT_SECONDS // 60} minutes: {', '.join(in_flight) or '?'}; "
          "what finishes later is judged by the next run", flush=True)
    # Not in flight and never reached its end in this process: the container was replaced.
    completed = (last_status or {}).get("completed") or {}
    unfinished = [p for p in wanted if p not in in_flight
                  and float((completed.get(p) or {}).get("seconds_ago", 1e9)) > time.time() - started]
    return last, unfinished


def _ts(value):
    """An ISO timestamp from the backend as an aware UTC datetime (None when absent)."""
    if not value:
        return None
    d = datetime.datetime.fromisoformat(value)
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)


def _judged_rows(status: dict | None) -> list[dict]:
    """The ledger rows that finished since the previous run's verdict (the cursor) and
    before this read. Pure: unit-tested."""
    if not status:
        return []
    runs = status.get("runs") or []
    now = _ts(status.get("now"))
    marks = [m for m in (_ts(r.get("finished_at")) for r in runs if r.get("source_key") == JUDGED_KEY) if m]
    if marks:
        cursor = max(marks)
    else:  # first run with this rule, or no mark within LEDGER_MINUTES
        cursor = (now or datetime.datetime.now(datetime.timezone.utc)) - datetime.timedelta(minutes=FIRST_LOOKBACK_MINUTES)
    out = []
    for r in runs:
        if r.get("source_key") in (JUDGED_KEY, "cron_dispatch"):
            continue
        fin = _ts(r.get("finished_at"))
        if fin is None or fin <= cursor or (now is not None and fin > now):
            continue
        out.append(r)
    return out


def _judge_row(r: dict, now: datetime.datetime | None) -> tuple[str, str] | None:
    """(verdict, label) for one ledger row: verdict 'red' or 'first', None when fine.

    A row carrying the backend's facts (`previous_problem`, `last_good_at`) is red only
    when the same source's previous run was also a problem, or it failed with no good run
    for NO_GOOD_RUN_HOURS. `problem` is a failure, or a run stopped at its time budget
    (a `degraded` that is not fine twice). A row without the facts is red when it failed:
    the rule before 14 Oct 2026."""
    label = f"{r.get('source_key')}={r.get('status')}"
    if "previous_problem" not in r:
        return ("red", label) if r.get("status") not in OK_STATUSES else None
    if not r.get("problem"):
        return None
    if str(r.get("source_key") or "").endswith(NEVER_RED_SUFFIXES):
        return "first", label
    if r.get("previous_problem"):
        return "red", f"{label} (twice in a row)"
    if r.get("status") not in OK_STATUSES:
        good = _ts(r.get("last_good_at"))
        if good is None:
            return "red", f"{label} (no good run on record)"
        hours = ((now or datetime.datetime.now(datetime.timezone.utc)) - good).total_seconds() / 3600
        if hours > NO_GOOD_RUN_HOURS:
            return "red", f"{label} (no good run for {hours:.0f}h)"
    return "first", label


def _judge_ledger(status: dict | None, first: list[str] | None = None) -> tuple[list[str], str | None]:
    """Failures among the sources that finished since the previous run's verdict, plus the
    instant (the database's clock) to record as this run's verdict. A source's first
    failure is not among them: it goes into `first` when a list is given. Pure: unit-tested."""
    if status is None:
        return ["runs-since=unreadable"], None
    now_s = status.get("now")
    now = _ts(now_s)
    failures = []
    for r in _judged_rows(status):
        verdict = _judge_row(r, now)
        if verdict and verdict[0] == "red":
            failures.append(verdict[1])
        elif verdict and first is not None:
            first.append(verdict[1])
    for path, age in sorted((status.get("in_flight_seconds") or {}).items()):
        if float(age) > HUNG_SECONDS:
            failures.append(f"{path}=in flight for {float(age) / 3600:.1f}h (hung)")
    return failures, now_s


def _print_first_failures(first: list[str]) -> None:
    if first:
        print(f"[CRON-DISPATCH] FIRST FAILURES (recorded, not red; red if the source's next run "
              f"fails too): {', '.join(first[:40])}", flush=True)


def _mark_judged(at: str | None) -> None:
    """Record where this run's verdict stopped; the next run judges what finishes after it."""
    if at:
        _fire("/api/cron/heartbeat?judged_at=" + urllib.parse.quote(at), timeout=60)


def _iter_job_statuses(payload) -> list[tuple[str, str]]:
    """Yield (job_name, status) for every per-job result inside a tier response.

    The cron endpoints do not share one response shape, and the differences are
    exactly what hid the September 2026 outage:

      * `/api/cron/sync/tier/{tier}` -> {"tier":..., "ran": {"oj": "failed", ...}}
        (no top-level "status" at all)
      * economy batches              -> {"ok": 0, "failures": ["eea: ...", ...]}
      * simple endpoints             -> {"status": "success"}

    Pure function, no I/O -- unit-tested in tests/test_cron_dispatch_exit_code.py.
    """
    out: list[tuple[str, str]] = []
    if not isinstance(payload, dict):
        return out

    ran = payload.get("ran")
    if isinstance(ran, dict):
        for job, status in ran.items():
            if isinstance(status, str):
                out.append((str(job), status))
            elif isinstance(status, dict) and isinstance(status.get("status"), str):
                out.append((str(job), status["status"]))

    failures = payload.get("failures")
    if isinstance(failures, list):
        for item in failures:
            text = str(item)
            out.append((text.split(":", 1)[0].strip() or "?", "failed"))

    results = payload.get("results")
    if isinstance(results, dict) and isinstance(results.get("status"), str):
        # One script's own result ({"status": ..., "stdout_tail": ...}) from a route
        # that runs a single script, not a map of jobs. Walking its keys read the
        # stdout tail as a job status and failed every clean transcribe run (8 Oct 2026).
        out.append(("script", results["status"]))
    elif isinstance(results, dict):
        for job, status in results.items():
            if isinstance(status, str):
                out.append((str(job), status))
            elif isinstance(status, dict) and isinstance(status.get("status"), str):
                out.append((str(job), status["status"]))

    return out


def decide_tiers(now: datetime.datetime) -> list[tuple[str, str]]:
    """
    Given a UTC timestamp, return the list of (label, endpoint_path) to fire.

    Pure function — easy to unit-test.
    """
    fires: list[tuple[str, str]] = []
    hour = now.hour
    weekday = now.weekday()  # Mon=0 ... Sun=6
    day = now.day
    utc = now if now.tzinfo else now.replace(tzinfo=datetime.timezone.utc)
    lh = _brussels_hour(utc)  # Brussels local hour, DST-aware

    # Hot tier: every 6 hours, Brussels 02/08/14/20 (calendar, OEIL, EUR-Lex, plenary):
    # done before the 10:00 and 16:00 GovClipping pulls.
    if lh in (2, 8, 14, 20):
        fires.append(("hot_6h", "/api/cron/sync/hot-6h"))

    # Warm tier: Brussels 04 + 13 (committees, EPRS). Was 02/14 UTC = 16:00 Brussels,
    # exactly on a GovClipping pull.
    if lh in (4, 13):
        fires.append(("warm_12h", "/api/cron/sync/warm-12h"))

    # Registry FAST tier — the MEUB feeds the EU publishes intraday: News
    # (DG/EP/bespoke), My OJ, Votes (EP/Council). Runs sync_*_news.py etc. and
    # records freshness. ~every 6h on otherwise-light hours (no other tier fires
    # at 07/13/19/23). This is what keeps eu_news_items current.
    # Brussels 01/09/15/21: the 09 and 15 runs (~22 min) land before each pull.
    if lh in (1, 9, 15, 21):
        fires.append(("registry_fast", "/api/cron/sync/tier/fast"))

    # EP eMeeting committee documents: daily 08:00 UTC, alongside registry_warm.
    # 10:00 CEST, so the morning's EP publications are up, and clear of the
    # economy batches at 10/15/21. Added 26 Aug 2026: this sync had NO schedule
    # at all and had been frozen since mid-July while the EP published 17 new
    # agendas, six of them for the committee week starting 31 August.
    # Brussels 08 + 14 since 6 Oct 2026 (was 10:00 Brussels, on the pull itself). A ~10
    # min tier, so it shares the hour with hot_6h; registry_warm moved off it on 7 Oct.
    # Sunday 08:00 also re-reads every agenda of the last 540 days (O282, 16 Dec 2026): minutes and
    # late language versions reach older agendas weeks after the newest-first window has passed them.
    if lh in (8, 14):
        if lh == 8 and weekday == 6:  # 06 or 07 UTC: the same day in Brussels and UTC
            fires.append(("ep_emeeting", "/api/cron/sync/ep-emeeting?reread_days=540"))
        else:
            fires.append(("ep_emeeting", "/api/cron/sync/ep-emeeting"))

    # Registry WARM tier — slower MEUB feeds: My EU Calendar, Transcripts,
    # Lobby Meetings, Parliamentary Questions. Twice a day on light hours.
    # Brussels 09/15/21 since 7 Oct 2026, beside registry_fast (the lightest tier) and
    # clear of hot_6h at 08/14/20; done by ~:45, before the 10:00 and 16:00 pulls.
    if lh in (9, 15, 21):
        fires.append(("registry_warm", "/api/cron/sync/tier/warm"))

    # Legislative-journey AI precompute: 3x/day (01, 09, 17 UTC), throttled per
    # run (limit=8) so it backfills tracked dossiers gradually without a burst.
    if hour in (1, 9, 17):
        fires.append(("journey_precompute", "/api/cron/precompute-journeys?limit=8"))

    # Committee-transcript precompute: 2x/day (16, 22 UTC — otherwise-quiet
    # hours), free via Groq whisper-large-v3, tracked/PI committees first,
    # throttled (limit=3/run) so each run stays bounded.
    if hour in (16, 22):
        fires.append(("transcribe_precompute", "/api/cron/transcribe-pending?limit=3"))

    # Authority labels: 17:00 UTC daily, a free hour. At 03:00 UTC it ran beside the daily tier, and
    # the backend restarted 2 to 9 minutes after it began on five nights (21 to 27 Dec 2026).
    if hour == 17:
        fires.append(("authority_labels", "/api/cron/sync/authority-labels"))

    # Daily tier: 03:00 Brussels (was 04:00 UTC, which now landed on an economy batch
    # in both seasons; consultations here feed a GovClipping call, done long before 10:00).
    if lh == 3:
        fires.append(("daily", "/api/cron/sync/daily"))

    # Procedure-snapshot cube: 05:00 UTC daily. Builds one row per carriage (slow state +
    # 5 fast-signal counts) so the predictors gain count-trajectory features. Quiet hour
    # (only collides with the Sunday weekly tier, which uses a separate endpoint).
    if hour == 5:
        fires.append(("procedure_snapshots", "/api/cron/build-procedure-snapshots"))

    # Social posts — open tier (Bluesky/Mastodon/YouTube), TWICE daily, oldest-checked
    # first so it drips through the set. Robust keyless APIs.
    #
    # Raised from 150 once a day on 24 Aug 2026. Measured that morning: of 1,676
    # fetch-enabled accounts only 349 (21%) had been checked within two days and
    # 292 had not been checked for over a FORTNIGHT, the oldest frontier being 17
    # days. A feed described as "today's EU social pulse" was true of a fifth of
    # it. 510 open-tier accounts at 300 x 2 clears the set inside a day, and a
    # manual run of 200 accounts took about two minutes, so the cost is small.
    if hour in (6, 18):
        fires.append(("social_open", "/api/cron/fetch-social-posts?mode=open&limit=300"))

    # Social posts — X drip (paced, throttle-stop) every 4 hours. The public
    # syndication endpoint rate-limits, so the batch stays SMALL and slow and we
    # add slots rather than size: 6 x 40 = 240/day against 1,166 X accounts is
    # about five days per cycle, down from ten. Never add proxies or evasion to
    # beat the throttle.
    if hour in (1, 5, 9, 13, 17, 21):
        fires.append(("social_x_drip", "/api/cron/fetch-social-posts?mode=x&limit=40"))

    # Social posts — X TAIL window, once a day at 03:00 UTC (a quiet hour). Added 15 Sep 2026. The 4-hourly drip above
    # orders verified accounts first, and because every run hits the syndication
    # throttle within a handful of accounts it never reaches the unverified group:
    # 618 of 1,155 fetch-enabled X accounts (all unverified) were stale beyond 7
    # days, oldest last checked 12 Aug. This window reads the queue purely
    # oldest-checked-first, so it works that backlog. Same polite parameters as the
    # drip -- slower pace, smaller per-account pull, the same throttle-stop -- and a
    # larger cap that only matters on a night the endpoint is not throttling.
    # Worst case ~150 x (4s + fetch) is well inside the 1800s fire timeout. No
    # proxies, no evasion: when X throttles, the run stops.
    if hour == 3:
        fires.append(("social_x_tail",
                      "/api/cron/fetch-social-posts?mode=x&order=oldest&limit=150"
                      "&per_account=5&pace=4&empty_streak_stop=10"))

    # Economy folders (v2 institutional/agency/database endpoints backed by
    # economy_items: per-body news, events, publications, databases, tenders,
    # grants, calls, consultations). Daily, split into three batches on quiet
    # hours so ~34 EU sites aren't all scraped at once. Twice a day since 6 Oct 2026,
    # Brussels 05/06/07 and 11/12/13 (~30 min each): every body is synced before the
    # 10:00 and the 16:00 GovClipping pulls. It was once a day at 12/17/23 Brussels, so
    # a morning agency item missed the 10:00 pull and an afternoon one the 16:00.
    for batch, hours in ((0, (5, 11)), (1, (6, 12)), (2, (7, 13))):
        if lh in hours:
            fires.append((f"economy_b{batch}", f"/api/cron/sync/economy?batch={batch}"))

    # Brubru Brief: 11:00 UTC daily
    # Brussels 10:00 since 6 Oct 2026 (was 11:00 UTC). At 13:00 Brussels it now shared
    # the backend with warm_12h and an economy batch, and its 180-second news scrape
    # failed (the dispatcher then exits 1, which Railway reports as a crash). 10:00 is
    # free in the GovClipping-aligned schedule. The emails stopped in May (Brubru Brief
    # replaced them); the job only saves the day's headlines.
    if lh == 10:
        fires.append(("daily_brief", "/api/cron/daily-brief"))

    # Weekly tier: Sunday 05:00 UTC
    if weekday == 6 and hour == 5:
        fires.append(("weekly", "/api/cron/sync/weekly"))

    # Weekly Cellar reconciles: Saturday 23:00 Brussels time, after the last warm run (21:00) and
    # before the Sunday tiers; one job at a time inside, at worst 2 h 40.
    if weekday == 5 and lh == 23:
        fires.append(("cellar_reconcile", "/api/cron/sync/cellar-reconcile"))

    # Commission heavy bulk datasets: Sunday 07:00 UTC. The 5 large commission
    # sub-types (CORDIS research / RASFF alerts / DG COMP state-aid / EBTI tariff
    # rulings / TARIC codes / FTS recipients) that no other tier covers -- bulk
    # reference universes that move slowly. Separate weekly slot so they never
    # collide with the daily economy batches (10/15/21) on the single worker.
    if weekday == 6 and hour == 7:
        fires.append(("commission_heavy", "/api/cron/sync/commission-heavy"))

    # Scraper-health detector: 23:00 UTC daily, after the last economy batch (21:00)
    # so freshly-synced bodies aren't flagged stale. Confirm mode (fetched_at scan +
    # live-confirm candidates); alerts only on 2 consecutive BROKEN runs.
    if hour == 23:
        fires.append(("scraper_health", "/api/cron/scraper-health"))

    # Monthly tier: 1st of month 02:00 UTC (offset to 02:30 conceptually but we wake on minute 0)
    # Avoid collision with warm-12h (also at 02:00) by using a different hour for monthly: 01.
    # Actually keep at 02 — let both fire in sequence. They use separate endpoints anyway.
    if day == 1 and hour == 2:
        fires.append(("monthly", "/api/cron/sync/monthly"))

    return fires


def main():
    if not CRON_SECRET:
        print("[ERROR] CRON_SECRET environment variable not set", flush=True)
        sys.exit(1)
    if not BACKEND_URL:
        print("[ERROR] BACKEND_URL environment variable not set", flush=True)
        sys.exit(1)

    now = datetime.datetime.utcnow()
    weekday_name = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][now.weekday()]
    print(
        f"[CRON-DISPATCH] {now.isoformat()}Z ({weekday_name} hour={now.hour:02d} day={now.day:02d})",
        flush=True,
    )

    # Liveness heartbeat — fire EVERY hour, before the no-tiers early-exit, so
    # /api/sync/health can confirm the hourly dispatcher itself is alive (vs the
    # app being up but the Railway cron not scheduled).
    _fire("/api/cron/heartbeat", timeout=60)

    fires = decide_tiers(now)
    if not fires:
        # Nothing to fire, but a tier fired earlier may have finished since the last
        # verdict: judge it now, or a failure in its tail would never be reported.
        first: list[str] = []
        failures, at = _judge_ledger(_status_since(LEDGER_MINUTES), first)
        _mark_judged(at)
        print(f"[CRON-DISPATCH] No tiers due at hour {now.hour:02d} UTC. "
              f"Ledger since the last verdict: {len(failures)} failed.", flush=True)
        _print_first_failures(first)
        if failures:
            print(f"[CRON-DISPATCH] FAILED JOBS: {', '.join(failures[:40])}", flush=True)
            sys.exit(1)
        sys.exit(0)

    print(f"[CRON-DISPATCH] Firing {len(fires)} tier(s): {[label for label, _ in fires]}", flush=True)

    fired_at = time.time()
    results = {}
    for label, endpoint in fires:
        results[label] = _fire(endpoint, timeout=EDGE_TIMEOUT)

    # Summary line for log scraping
    succeeded = sum(1 for r in results.values() if r.get("status") == "success")
    failed = sum(1 for r in results.values() if r.get("status") == "failed")
    detached = [label for label, r in results.items() if r.get("status") == DETACHED]

    # Per-job failures INSIDE a 200 response. The top-level count above is not
    # enough: `/api/cron/sync/tier/{tier}` returns {"tier":..., "ran": {...}} with
    # NO top-level "status" key at all, so a tier in which every single job failed
    # scored neither `succeeded` nor `failed` and the dispatcher printed a clean
    # summary. That is why the 19-22 September 2026 outage ran for 3.5 days with a
    # green Railway job every hour: the ingestion was dead and nothing here could
    # say so. Walk the payload.
    job_failures: list[str] = []
    # A tier whose connection was cut is judged from the ledger the container writes,
    # not from a response we never got.
    if detached:
        print(f"[CRON-DISPATCH] Detached: {detached}. Reading the ledger instead.", flush=True)
        detached_endpoints = [e for label, e in fires if results[label].get("status") == DETACHED]
        runs, unfinished = _wait_for_detached(fired_at, detached_endpoints)
        for path in unfinished:
            # The container was replaced (a deploy) or the work vanished: whatever was
            # recorded is a PART of the tier, never the tier.
            job_failures.append(f"{path}=did not reach its end")
        if runs is None:
            job_failures.append("runs-since=unreadable")
        elif not runs:
            job_failures.append(f"{','.join(detached)}=no runs recorded")
        else:
            print(f"[CRON-DISPATCH] Ledger: {len(runs)} run(s) recorded by this run's tiers so far", flush=True)
    # Every source that finished since the previous verdict, this run's and the tail of
    # earlier ones alike. Read before the payloads: a job the ledger judges with its
    # history is left to that verdict, or its first failure would be red here anyway.
    ledger = _status_since(LEDGER_MINUTES)
    first: list[str] = []
    ledger_failures, at = _judge_ledger(ledger, first)
    judged = {r.get("source_key") for r in _judged_rows(ledger) if "previous_problem" in r}
    for label, payload in results.items():
        for job, status in _iter_job_statuses(payload):
            # "degraded" = an AUDIT source found gaps (it exits non-zero to say
            # so). That is the auditor working, not a broken job, and counting it
            # would make the Railway job red on every single run for ever -- which
            # is how a red build stops meaning anything. It stays visible in
            # sync_runs and /api/sync/health.
            if status not in ("success", "ok", "skipped", "degraded"):
                if job in judged or f"economy_{job}" in judged:
                    continue
                job_failures.append(f"{label}/{job}={status}")

    job_failures.extend(ledger_failures)
    # The mark the next run starts from.
    _mark_judged(at)
    _print_first_failures(first)

    print(
        f"[CRON-DISPATCH] Done. fired={len(fires)} succeeded={succeeded} failed={failed} "
        f"detached={len(detached)} job_failures={len(job_failures)}",
        flush=True,
    )
    if job_failures:
        print(f"[CRON-DISPATCH] FAILED JOBS: {', '.join(job_failures[:40])}", flush=True)

    # Exit NON-ZERO when anything failed, so Railway shows the job red.
    #
    # This used to be a hard `sys.exit(0)` with the comment "operator reads the
    # log". No operator reads a green log. Execution stays fail-soft -- one tier
    # failing still does not stop the next, which is what matters -- but the
    # REPORT is now honest. Set 22 September 2026.
    #
    # 23 September 2026: red also has to MEAN something. Every tier outlives
    # Railway's 300s edge timeout, so the cut connection was counted as a failed
    # tier and every single run went red and mailed a crash. A cut connection is
    # now `detached` and the verdict comes from the ledger the container writes.
    if failed or job_failures:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
