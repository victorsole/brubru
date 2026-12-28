"""
MEUB sync source registry.

ONE place that declares every auto-synced MEUB feed: which CLI runs it, on
which cadence tier, and how to label it. The cron tier endpoints loop over
this by tier; the freshness API labels chips from it. Adding a source later
is a single line here, not new plumbing.

Tiers (cadence is set on the Railway cron schedule, not here):
  - "fast" (~3h): intraday newswires, the Official Journal, votes
  - "warm" (~6h): calendar, transcripts (metadata), lobby meetings, questions

Already-scheduled feeds (OEIL/Tracked Files, Texts Adopted, Commission docs,
Committee Work, Consultations) keep running via their existing cron endpoints
and are intentionally NOT duplicated here.
"""

from dataclasses import dataclass, field
from typing import List, Tuple


@dataclass(frozen=True)
class SourceSpec:
    key: str                       # stable id, used as sync_runs.source_key + chip key
    label: str                     # human label for the freshness chip
    tier: str                      # 'fast' | 'warm'
    script: str                    # relpath under backend/ (run as a subprocess)
    args: Tuple[str, ...] = field(default_factory=tuple)
    timeout: int = 900             # seconds
    # Hours after which a missed refresh is considered "stale" (drives the
    # staleness email for fast feeds and the amber chip in the UI).
    stale_after_hours: int = 7
    # True for a source that AUDITS rather than ingests. An auditor exits
    # non-zero to mean "I found gaps", which is it working, not it breaking.
    # `ep_council_gaps` runs ep_council_completeness.py, which by design exits 1
    # whenever any of its ten checks reports a gap; the tier runner mapped that
    # to `failed`, so it has been recorded as a failure on every run since
    # 7 September 2026 while doing its job correctly.
    #
    # It matters now because the cron dispatcher went honest on 22 September and
    # exits non-zero when a child fails. Leaving an auditor in the failure set
    # makes the Railway job red on EVERY run for ever, which is precisely how a
    # red build stops meaning anything. Auditors record `degraded`: visible in
    # /api/sync/health and in sync_runs, but not counted as a broken job.
    is_audit: bool = False
    # A tier fires several times a day. These narrow a source to some of those runs, by
    # the Brussels hour the tier run starts and the weekday (Monday 0). Empty = every run.
    hours: Tuple[int, ...] = ()
    weekdays: Tuple[int, ...] = ()

    def due(self, at) -> bool:
        """Whether a tier run starting at `at` (Brussels time) includes this source."""
        return (not self.hours or at.hour in self.hours) and (not self.weekdays or at.weekday() in self.weekdays)


# The one warm run of the day that takes the daily and weekly sources: it ends before the
# 21:00 run starts, and well before the Saturday 23:00 Cellar reconcile.
_ONCE_A_DAY: Tuple[int, ...] = (15,)


# fmt: off
MEUB_SOURCES: List[SourceSpec] = [
    # ---- FAST (~3h): things the EU publishes intraday ---------------------
    SourceSpec("news_dg",      "News - Commission & EU bodies", "fast", "scripts/sync_dg_news.py",       timeout=900),
    SourceSpec("news_ep",      "News - Parliament",             "fast", "scripts/sync_ep_news.py",        timeout=900),
    SourceSpec("news_bespoke", "News - other bodies",           "fast", "scripts/sync_bespoke_news.py",   timeout=900),
    SourceSpec("news_ft",      "News - Funding & Tenders",      "fast", "scripts/sync_ft_news.py",         timeout=600),
    # Council documents (D1, 27 Aug 2026). `/api/v1/council-documents` served a
    # CALENDAR because its documents branch had zero rows since it shipped. A
    # corpus that is filled once and never refreshed becomes the same defect
    # again, quietly, so it is on the warm tier. `--window-days 7` keeps each
    # window well under the register's 1,000-document cap; bodies are fetched so
    # `q` can find documents whose bureaucratic subject line omits the topic.
    # New Council register documents discovered BY REFERENCE on data.consilium, which
    # Railway can reach (28 Sep 2026). The search/listing route above is answered with
    # a browser challenge from Railway's address and has failed every run since
    # 22 Sep; references are sequential (CM notices, ST documents, WK), so asking for
    # the numbers after the highest held finds what is new. Feeds Council Watch.
    SourceSpec("council_register_discovery", "Documents - Council register (by reference)", "warm",
               "scripts/discover_council_documents.py", ("--apply", "--max-seconds", "420"),
               timeout=600, stale_after_hours=14),
    # Council press releases from the Council's RSS feed. Written on 14 Oct 2026 and never
    # scheduled: nothing arrived after 15 Oct. The feed holds four or five days.
    SourceSpec("council_press", "Council press releases", "warm",
               "scripts/sync_council_press_releases.py", ("--apply",),
               timeout=300, stale_after_hours=24),
    # European Council conclusions by reference (27 Dec 2026): the route was written once on 5 June.
    # About 120 requests at 1 a second for this year and last.
    SourceSpec("euco_conclusions", "European Council conclusions", "warm",
               "scripts/sync_euco_conclusions.py", ("--apply", "--max-seconds", "360"),
               timeout=480, stale_after_hours=48),
    # Two complete official lists whose readers were never scheduled (27 Dec 2026).
    SourceSpec("financial_sanctions", "EU consolidated financial sanctions list", "warm",
               "scripts/sync_financial_sanctions.py", ("--apply",), timeout=600, stale_after_hours=48),
    SourceSpec("trade_defence_cases", "Trade defence cases (TRON)", "warm",
               "scripts/sync_trade_defence.py", ("--apply",), timeout=300, stale_after_hours=48),
    # Committee opinions and draft opinions from EP Open Data; needs migration 380.
    SourceSpec("ep_opinions", "Committee opinions (EP Open Data)", "warm",
               "scripts/sync_ep_opinions.py", ("--apply", "--max-seconds", "420"), timeout=600,
               stale_after_hours=48),
    # Summaries of EU legislation from Cellar; needs migration 381.
    SourceSpec("legissum", "Summaries of EU legislation (Cellar)", "warm",
               "scripts/sync_legissum_cellar.py", ("--apply", "--max-seconds", "420"), timeout=700,
               stale_after_hours=48),
    # EU international agreements from Cellar sector 2.
    SourceSpec("treaties", "EU international agreements (Cellar)", "warm",
               "scripts/sync_treaties.py", ("--apply", "--max-seconds", "420"), timeout=700,
               stale_after_hours=48),
    # The press releases the infringement register names, with their text.
    SourceSpec("infringement_releases", "Infringement press releases (press corner)", "warm",
               "scripts/sync_infringement_press_releases.py", ("--apply", "--max-seconds", "300"), timeout=480,
               stale_after_hours=48),
    # The Commission's agenda feed holds only the latest items: unread ones are lost.
    SourceSpec("commission_calendar_urls", "Commissioners' agenda links", "warm",
               "scripts/sync_commission_calendar_urls_all.py", (), timeout=600,
               stale_after_hours=48),
    # ingest_council_documents.py is NOT scheduled. It reads the register's search and
    # listing pages on www.consilium.europa.eu, which answer 403 to the Railway
    # container: 13 of 13 container runs failed in the week to 28 Sep 2026 and the only
    # success was a local one. A job that can only fail where it runs turns the health
    # count into noise, and a failure that always fires tells you nothing when it fires.
    # council_register_discovery above covers the same documents from inside the
    # container, by reference against data.consilium.europa.eu, writing through the same
    # upsert, so nothing is lost. The script stays for local backfills.

    # ---- EP texts pipeline (registered 27 Aug 2026) ----------------------
    # The tier runner executes THIS LIST IN ORDER, sequentially and fail-soft,
    # so the order below IS the dependency chain: fetch texts -> fetch their
    # bodies -> parse OEIL roles -> read OEIL procedure files -> grow the resolutions
    # corpus -> date the resolutions and set their status -> fill the joined columns ->
    # check for gaps.
    #
    # Every one of these was a manual command on 27 Aug. `sync_texts_adopted`
    # had NEVER been scheduled at all, which is why the corpus sat frozen at 251
    # rows opening on 20 January 2026 and the EP's November 2025 resolution on
    # protecting minors online was invisible to every search.
    #
    # All are idempotent: existing rows are skipped or COALESCE-guarded, so a run
    # that overlaps the previous one is harmless.
    SourceSpec("texts_adopted", "Texts adopted - Parliament", "warm",
               "scripts/sync_texts_adopted.py", ("--recent-days", "30"),
               timeout=1800, stale_after_hours=48),
    SourceSpec("texts_adopted_bodies", "Texts adopted - full text", "warm",
               # EP Open Data XML, not the doceo page (27 Dec 2026): the page says "still being
               # processed" for weeks and that sentence was stored as the text.
               "scripts/sync_adopted_texts_epod.py", ("--apply", "--limit", "150"),
               timeout=1800, stale_after_hours=48),
    # CELEX numbers for adopted texts, read from Cellar (8 Oct 2026). 97 rows held
    # a 5YYYYAT type Cellar never issued and others a CITED act's number. Cellar
    # links the text (immc:P10_TA(...)) to its own CELEX once it reaches the OJ C
    # series, months after the vote, so this must run on a schedule to pick each
    # one up. One SPARQL query per 100 texts; aborts before writing on any failure.
    SourceSpec("texts_adopted_celex", "Texts adopted - CELEX (Cellar)", "warm",
               "scripts/backfill_texts_adopted_celex.py", ("--apply",),
               timeout=600, stale_after_hours=48),
    # The final plenary vote on each adopted text, from EP Open Data (8 Oct 2026):
    # adopted-text -> tabled document -> the sitting's vote item -> its ADOPTED
    # final-vote decision, with counts, method and time. 202 resolutions had no
    # count from the title-matched doceo scrape. Only texts still without one are
    # read, so a run is cheap. An unreachable text is skipped and the run exits 1;
    # five failures in a row stop it as an outage. It only adds validated votes.
    SourceSpec("texts_adopted_final_votes", "Texts adopted - final votes (EP Open Data)", "warm",
               # Recent texts every run, every unresolved one on Sunday morning (9 Oct 2026):
               # re-reading ~100 old texts that never resolve cost ~10 min of every warm run.
               "scripts/sync_texts_adopted_final_votes.py",
               ("--apply", "--deadline-seconds", "1200", "--recent-days", "45", "--all-on-weekday", "6"),
               timeout=1500, stale_after_hours=48),
    # EuroVoc for resolutions, read from Cellar once their CELEX is known (8 Oct
    # 2026; was empty on all 353). After texts_adopted_celex on purpose.
    SourceSpec("resolution_eurovoc", "Resolutions - EuroVoc (Cellar)", "warm",
               "scripts/sync_resolution_eurovoc.py", ("--apply",),
               timeout=600, stale_after_hours=48),
    # Procedure refs for adopted texts, from the EP Open Data API (23 Sep 2026).
    # Before resolution_dates and resolutions_corpus on purpose: the corpus only
    # admits texts WITH a procedure, and 495 of 750 had none, so it reported
    # success daily while it had not grown since 27 August. Newest first, 60 per
    # run, which covers a plenary week with room to spare.
    SourceSpec("texts_adopted_procedures", "Texts adopted - procedure refs", "warm",
               "scripts/backfill_texts_adopted_procedures.py", ("--apply", "--limit", "60", "--budget", "1300"),
               timeout=1500, stale_after_hours=48),
    # Live OEIL pages for the Legislative Train (24 Sep 2026). Nothing refreshed
    # an EXISTING carriage's OEIL page on a schedule: the OEIL feed sync runs
    # with skip_existing=True, so it only adds new procedures, and this script
    # was a manual /carriages step. 398 live files had a page older than 7 days
    # and 19 had never been fetched, so rapporteur appointments, draft reports
    # and status changes waited for a human. Stalest page first, so the budget
    # walks the whole Train over a few runs; BEFORE oeil_roles so the role
    # parse reads today's pages. A procedure OEIL has not created yet (404) is
    # reported by name, not counted as an error.
    SourceSpec("oeil_carriages", "Carriages - OEIL pages and status", "warm",
               "scripts/update_carriage_statuses_from_oeil.py",
               # 500, not 80 (25 Sep 2026): 80 a run, twice a day, over 1,663 live
               # files is a 10.4-day cycle, so 1,123 files always had a page older
               # than 7 days. Measured 2.3 s a file on Railway (0 errors at 3.5 s
               # locally over 600), so the 1,300 s budget, not the cap, ends a run:
               # ~1,000 files a day, the whole Train about every 1.7 days.
               ("--stalest-first", "--limit", "500", "--budget", "1300"),
               timeout=1500, stale_after_hours=48),
    # OEIL procedure files (9 Oct 2026): the only writer of oeil_procedures (migration 288),
    # which /resolution-procedures needs to hold EVERY INI/RSP/INL procedure, debate-only RSPs
    # included (Victor, 9 Oct). Carriages cannot say which procedures exist: they missed all of
    # 2026/2560-2576. Re-reads unfinished procedures stalest first, then probes numbers no
    # Brubru table holds (services/scrapers/oeil_probe.py). Before the resolutions jobs, which
    # read it. 300s, not more: this tier already runs 53-60 min against the dispatcher's
    # 50-min wait (measured 8-9 Oct); ~360 requests at 0.35s pace fit.
    SourceSpec("oeil_procedures", "OEIL - procedure files", "warm",
               "scripts/sync_oeil_procedures.py",
               ("--apply", "--refresh-limit", "120", "--discover-requests", "240", "--budget", "300"),
               timeout=480, stale_after_hours=48),
    # A carriage for each legislative procedure OEIL has and the Train never listed, so
    # /legislative/oeil answers for it. After oeil_procedures (it reads those rows), before
    # oeil_roles. Database only: the EP Open Data label list stays a hand run.
    SourceSpec("oeil_stand_ins", "OEIL - procedures without a carriage", "warm",
               "scripts/sync_oeil_carriages_from_procedures.py", ("--apply", "--no-ep-list"),
               timeout=300, stale_after_hours=48, hours=_ONCE_A_DAY),
    SourceSpec("oeil_roles", "Carriages - committee roles", "warm",
               "scripts/backfill_oeil_committee_roles.py", ("--apply",),
               timeout=900, stale_after_hours=48),
    # Corpus BEFORE dates (9 Oct 2026): the corpus now also adds every INI/RSP/INL procedure
    # OEIL serves, with status NULL, and resolution_dates (the only writer of status) sets it
    # in the same run. In the old order a new row waited a whole run with no status.
    SourceSpec("resolutions_corpus", "Resolutions - corpus", "warm",
               "scripts/backfill_ep_resolutions_corpus.py", ("--apply",),
               timeout=600, stale_after_hours=48),
    SourceSpec("resolution_dates", "Resolutions - adoption dates", "warm",
               "scripts/backfill_resolution_dates.py", ("--apply",),
               timeout=600, stale_after_hours=48),
    SourceSpec("ep_enrich", "EP texts - joined columns", "warm",
               "scripts/enrich_ep_texts_and_resolutions.py", ("--apply",),
               timeout=600, stale_after_hours=48),
    # LAST on purpose: it asks what is still missing AFTER everything above ran,
    # and exits non-zero on a real gap so the run is recorded as failed rather
    # than passing quietly. A backfill that reports success over its own range
    # proves nothing about whether the range was right.
    # Draft agendas: the endpoint promises body_txt/body_html on every row, and
    # served NULL on all 226 from the day it shipped. doceo answers urllib with
    # HTTP 202 + zero bytes, which raises nothing, so the request path cached
    # nothing and nothing complained. Chromium clears the WAF; this fills the
    # cache out of band because the list endpoint fetches one body PER ROW and
    # must never launch a browser. --limit 40 keeps a run inside the timeout;
    # already-cached agendas are skipped, so steady state is a near no-op.
    SourceSpec("committee_agenda_bodies", "Committee agendas - full text", "warm",
               "scripts/backfill_committee_agenda_bodies.py", ("--apply", "--limit", "40"),
               timeout=1800, stale_after_hours=48),
    # OEIL probe audit (9 Oct 2026). Nothing asked OEIL itself "what do you have that
    # Brubru does not": the feeds see only OEIL's "latest" lists and what carriages already
    # point at. A probe of every 2026 reference number found 518 procedure pages; 11 were not
    # held (10 debate-only resolutions and one censure motion) and nothing had said so. A gap
    # counts only for a type some Brubru procedure table holds, so the censure motion (INS,
    # which no table is meant to hold) is listed apart and never degrades the run.
    # This asks, per run, for the numbers just above what Brubru holds in each number series
    # plus a window over the numbers it does not hold (advancing per six-hour slot), reads
    # legislative_carriages and ep_resolutions READ ONLY, and writes nothing. It is an AUDIT:
    # exit 1 means "OEIL serves procedures Brubru lacks", recorded as `degraded`, with the
    # names as the stderr tail in sync_runs.error. Expect `degraded` until those procedures
    # are ingested (the resolution-procedures work); that is the job working. Exit 2 (a wall,
    # an outage, nothing probed) is a real failure. --max-seconds 420 + the DB read stays
    # inside the 600s timeout. ~2.5 requests/s at 800 requests is about 6 minutes.
    SourceSpec("oeil_probe_audit", "OEIL - probe against Brubru", "warm",
               "scripts/oeil_probe_scan.py", ("--mode", "audit", "--max-requests", "800", "--max-seconds", "420"),
               timeout=600, stale_after_hours=48, is_audit=True),
    SourceSpec("ep_council_gaps", "EP + Council completeness", "warm",
               "scripts/ep_council_completeness.py", (),
               timeout=300, stale_after_hours=48, is_audit=True),
    SourceSpec("oj",           "My OJ (Official Journal)",      "fast", "scripts/sync_oj.py",             ("--apply", "--explain"), timeout=900),
    # Must stay directly after "oj": the tier runs sources in list order, so the
    # ingest lands the day's entries and this translates them in the same pass.
    # Softcatala NMT (local CTranslate2, free) writes oj_entry_translations, which
    # api/oj.py reads straight from the DB, so unlike the acquis corpus there is
    # no deploy step to mirror. Per-entry cost swings with explanation length
    # (~1.5s typical, ~12s worst seen), so --limit 60 keeps one run inside the
    # timeout while still clearing a normal OJ day (10-72 entries) in one go;
    # the ~3h tier gives 8 passes/day, so any backlog drains within a day.
    SourceSpec("oj_catalan",   "My OJ - Catalan translations",  "fast", "scripts/backfill_oj_translations.py", ("--limit", "60"), timeout=1200),
    # --max-sittings caps the work per run. Without it this script walks EVERY
    # sitting day, each behind a JS challenge at 9s settle + up to 20s
    # networkidle, so it is unbounded work inside a bounded window: it failed
    # 49 of 49 runs over 14 days, 43 of them on the 1200s timeout, and never
    # once succeeded. Sittings are processed NEWEST FIRST, so a cap still
    # captures the votes that matter and the tail catches up across runs.
    # 20 was a GUESS and it was wrong: both runs on 24-25 Aug still hit
    # timeout_1200s. The arithmetic nobody did first: each sitting tries up to
    # THREE candidate dates (the sitting, +1, -1) and each fetch costs 9s settle
    # plus up to 20s networkidle, so worst case is 20 x 3 x 29s = ~1,740s against
    # a 1,200s budget. 6 sittings is 6 x 3 x 29 = ~520s, comfortably under half.
    # Newest-first, so the tail still catches up across runs.
    SourceSpec("votes_ep",     "Votes - Parliament",            "fast", "scripts/sync_ep_votes.py",       ("--apply", "--max-sittings", "6", "--deadline-seconds", "900"), timeout=1200),
    SourceSpec("votes_council","Votes - Council",               "fast", "scripts/sync_council_votes.py",  ("--apply", "--max", "20"), timeout=900),

    # ---- WARM (~6h): slower-moving institutional feeds --------------------
    SourceSpec("calendar",          "My EU Calendar",            "warm", "scripts/sync_eu_calendar.py",          timeout=1200, stale_after_hours=14),
    SourceSpec("calendar_dg_events","Calendar - DG events",      "warm", "scripts/sync_dg_events.py",            timeout=900,  stale_after_hours=14),
    SourceSpec("calendar_ft_events","Calendar - Funding & Tenders","warm","scripts/sync_ft_events.py",           timeout=600,  stale_after_hours=14),
    SourceSpec("transcripts",       "Transcripts (committee)",   "warm", "scripts/sync_committee_transcripts.py", ("--max", "10", "--days", "7"), timeout=1200, stale_after_hours=14),
    SourceSpec("lobby_meetings",    "Lobby Meetings",            "warm", "scripts/sync_mep_lobby_meetings.py",    ("--procedures", "20", "--profiles", "10"), timeout=1200, stale_after_hours=14),
    # Minutes eMeeting lists that the committee pages never gave (newest held: 16 July).
    # Rows only; the committee_minutes job reads the PDF text through the browser.
    SourceSpec("committee_minutes_emeeting", "Committee minutes (eMeeting)", "warm",
               "scripts/sync_committee_minutes_emeeting.py", ("--apply",),
               timeout=300, stale_after_hours=48),
    # MEP declarations: conflict-of-interest PDFs (EP Open Data) and financial-interest PDFs
    # (a rotating 30 Member
    # pages a day, stopped at the first check)
    SourceSpec("mep_declaration_documents", "MEP declaration documents", "warm",
               "scripts/sync_mep_declarations_documents.py", ("--apply", "--meps", "30"),
               timeout=600, stale_after_hours=72),
    # Read-only completeness check against EP Open Data (27 Dec 2026).
    SourceSpec("check_meps_reports", "MEPs and draft reports - completeness", "warm",
               "scripts/check_meps_reports_against_epod.py", timeout=300, stale_after_hours=48,
               is_audit=True),
    # Budgets keep the warm tier near its usual length: until 25 Sep 2026 this
    # job took seconds because it stored nothing (a walled HTML page); on EP
    # Open Data it paces ~0.5 questions/s. Then one job per field: the text job
    # fills text_question, the answers job fills text_answer. They were one job
    # until 28 Sep 2026, and that job's answer resolver was a stub returning None,
    # so text_answer went unfilled from 7 May while every run reported success and
    # 1,563 answered rows were re-read every night to fill nothing.
    SourceSpec("parl_questions",    "Parliamentary Questions",   "warm", "scripts/ingest_parl_questions.py",      ("--apply", "--max-seconds", "420"), timeout=600,  stale_after_hours=14),
    SourceSpec("parl_question_text","Parliamentary Questions - question text","warm","scripts/backfill_parl_question_text.py", ("--apply", "--limit", "300", "--max-seconds", "420"), timeout=600, stale_after_hours=14),
    SourceSpec("parl_question_answers","Parliamentary Questions - answer text","warm","scripts/backfill_parl_question_answers.py", ("--apply", "--limit", "300", "--max-seconds", "420"), timeout=600, stale_after_hours=14),
    # The Commission's RSB page lists opinions on evaluations and fitness checks: 44
    # items, newest August 2022, so a daily window legitimately returns nothing. It was
    # scheduled nowhere, which is why new items would never have arrived, and its dates
    # were derived from PDF filenames until 28 Sep 2026 (migration 250).
    SourceSpec("rsb_opinions", "Regulatory Scrutiny Board opinions", "warm", "scripts/ingest_rsb_opinions.py", (), timeout=600, stale_after_hours=48),
    # The Board's opinions on impact assessments, most of its output, are SEC documents in the
    # Commission's register (type OPIN_IMPACT_ASSESS, 859 listed on 15 Oct 2026); the page above
    # never carried them, so the table held nothing after August 2022.
    SourceSpec("rsb_register_opinions", "Regulatory Scrutiny Board opinions (Commission register)", "warm", "scripts/sync_rsb_register_opinions.py", ("--apply", "--days", "60", "--max-seconds", "480"), timeout=600, stale_after_hours=48),
    # Delegated and implementing acts, from the Commission's RegDel Excel exports.
    # Scheduled nowhere until 28 Sep 2026, so secondary_acts had not been refreshed since
    # 10 August and /legislative/delegated-acts and /legislative/implementing-acts both
    # answered 0 to a daily window for seven weeks. ingest_secondary_acts.py is only a
    # curated bootstrap seed and is deliberately NOT scheduled; this is the real feed.
    SourceSpec("regdel_acts", "Delegated and implementing acts (RegDel)", "warm",
               "scripts/ingest_regdel_acts.py", ("--apply",),
               timeout=1200, stale_after_hours=48),
    # The text of delegated and implementing acts (14 Oct 2026), right after the register
    # feed so a newly published act gets its text the same run. Scheduled nowhere until
    # then: the last bodies were written by hand on 1-2 Oct. Also gives an act held without
    # a CELEX the one Cellar records for its C-number, and fetches the Commission's adopted
    # document for acts not in the Official Journal. Warm, not "daily": no cron runs a
    # "daily" registry tier (/api/cron/sync/tier accepts fast and warm only).
    SourceSpec("secondary_act_bodies", "Delegated and implementing acts - full text", "warm",
               "scripts/sync_secondary_act_bodies.py", ("--apply", "--max-seconds", "150"),
               timeout=300, stale_after_hours=14),
    # Commission meetings with interest representatives, from the Commission's four exports (EU Open Data
    # portal, CC BY 4.0) since 16 Dec 2026 (O275). It replaced scripts/ingest_transparency_meetings.py, which
    # read 1,383 listing pages three times a day (about 25 min each) and stored a meeting once per host page
    # listing it; that script stays, unscheduled, as the backup way to fetch. The files carry no ETag or
    # Last-Modified: a file whose size and fingerprint have not changed is skipped (job_cursors), so most
    # runs read nothing from the database. Same key, so the run history and the freshness chip carry on.
    SourceSpec("transparency_meetings", "Lobby meetings (Commission exports)", "warm",
               "scripts/sync_commission_meetings_exports.py", ("--apply",),
               timeout=900, stale_after_hours=48),
    # European Council, Euro Summit and Eurogroup meetings, from the Council's own meeting feeds (16 Dec 2026):
    # three small XML files, reachable from Railway (the meeting pages answer a browser check). Replaced a
    # browser scrape run once, on 5 June 2026, which left /euco-meetings and /eurogroup-meetings at 4 and 5
    # meetings. Keyed on the Council's page id, so a meeting moved to another day is updated, not doubled.
    SourceSpec("council_feed_meetings", "European Council and Eurogroup meetings (Council feeds)", "warm",
               "scripts/sync_council_meeting_feeds.py", ("--apply",),
               timeout=300, stale_after_hours=48),
    # Commission follow-up (SP) to EP adopted texts, from EP Open Data /external-documents.
    # No --years: the script walks newest-first and the budget stops it, so a daily run
    # covers the current year and reaches back only as far as it has time for. Bodies it
    # already holds are not re-downloaded.
    SourceSpec("ep_external_documents", "Commission follow-up to adopted texts", "warm",
               "scripts/ingest_ep_external_documents.py", ("--apply", "--max-seconds", "420"),
               timeout=600, stale_after_hours=48),
    # Links each Commission consultation to the legislative file it produced and
    # brings in who answered it, for the Stakeholder Map (25 Sep 2026).
    SourceSpec("consultation_links", "Consultations - linked to files and respondents", "warm",
               "scripts/link_consultations_to_files.py", ("--max-seconds", "420"), timeout=600, stale_after_hours=14),
    # Stances for those respondents (28 Sep 2026): 10,947 sat at 'pending' because no
    # stance engine could run, so the Stakeholder Map coloured none of them. Daily
    # (early UTC: quiet for chat, free quotas fresh), FREE lanes only and one call at
    # a time, because those lanes are the chat chain's own and must not be crowded
    # out; `degraded` while a backlog remains. Paid catch-ups are run by hand.
    # How many responses each Commission consultation drew (28 Sep 2026). The old
    # count read the initiative id as a publication id and stored some OTHER
    # publication's total (EU Inc.: 61 stored, 2,518 real); 24 of 4,124 had any
    # count. Open and recently closed first, then a job_cursors drain.
    SourceSpec("consultation_counts", "Consultations - response counts", "warm",
               "scripts/backfill_consultations_feedback_count.py", ("--apply", "--max-seconds", "300"),
               timeout=480, stale_after_hours=14),
    SourceSpec("consultation_stances", "Consultations - respondent stances", "daily",
               "scripts/classify_pending_stances.py",
               ("--apply", "--free-only", "--concurrency", "1", "--limit", "400", "--max-seconds", "900"),
               timeout=1200, stale_after_hours=30),
    SourceSpec("agency_consultations","Consultations - EU agencies","warm","scripts/sync_agency_consultations.py", timeout=600,  stale_after_hours=14),
    # The one writer of Commission proposals (PC) and joint communications (JC), besides DC and SC
    # (27 Dec 2026): the EUR-Lex feed no longer adds them, so without this no new proposal arrives.
    # PC and JC come with the script's change (75c80a99); deploy both together.
    SourceSpec("commission_register_cellar", "Commission register - proposals and communications", "warm",
               "scripts/sync_register_documents_cellar.py", ("--apply",), timeout=900, stale_after_hours=14),
    # The text of each new institutional news item (15 Oct 2026). The newsroom scrapers store
    # a title-and-link placeholder; the job that reads the article ran only by hand, so 160
    # press releases (EEAS 87, Council 45, Commission 20, Parliament 17) reached GovClipping
    # as "Published by X on <date>. Source: <url>". Two workers: Consilium challenges bursts.
    # The Commission's press corner, every item of the last three days (15 Oct 2026): before
    # it, only items a DG's RSS feed repeated reached the news table (about 190 in all).
    SourceSpec("presscorner", "News - Commission press corner", "warm",
               "scripts/sync_presscorner.py", ("--apply",), timeout=300, stale_after_hours=14),
    SourceSpec("news_bodies", "News - article text", "warm",
               "scripts/fetch_institutional_news_bodies.py",
               ("--all-institutions", "--apply", "--limit", "300", "--workers", "2", "--max-seconds", "600"),
               timeout=780, stale_after_hours=14),
    # Then each new agency consultation's own page, then the dates its page labels (15 Oct
    # 2026). Neither was scheduled: the 2 Oct backfills dated the corpus once, so every agency
    # consultation added since reached the API without text and without dates. Both write
    # only empty columns, which the sync above never empties.
    SourceSpec("agency_consultation_text", "Consultations - EU agency pages", "warm",
               "scripts/fetch_agency_consultation_text.py", ("--apply", "--limit", "60"),
               timeout=600, stale_after_hours=14),
    SourceSpec("agency_consultation_dates", "Consultations - EU agency dates", "warm",
               "scripts/backfill_agency_consultation_dates.py", ("--apply",),
               timeout=300, stale_after_hours=14),
    # Names files that arrived without a readable one. Unlike the feeds above
    # this ingests nothing: it fills legislative_carriages.short_title for rows
    # still NULL, so a new act stops being shown as "Council Implementing
    # Decision (EU) 2026/1923 of 30 July 2026 amending...". Idempotent, so once
    # the backlog is cleared each run is a no-op that only picks up new
    # arrivals. --limit and --sleep keep one run inside the timeout and under
    # the model provider's rate limit, which answers a 429 by sleeping ~60s
    # rather than falling through.
    SourceSpec("carriage_short_titles","File names (AI)",         "warm", "scripts/backfill_carriage_short_titles.py", ("--limit", "40", "--sleep", "4"), timeout=900, stale_after_hours=48),
    # Cellar, last in the warm list and one after the other, so none runs beside another
    # Cellar job of this tier and the fast tier that started with it has finished. Daily so
    # that a new item does not wait for the Saturday reconcile.
    SourceSpec("general_publications", "General publications (Publications Office)", "warm",
               "scripts/sync_general_publications.py", ("--apply",),
               timeout=600, stale_after_hours=48, hours=_ONCE_A_DAY),
    SourceSpec("general_publication_bodies", "General publications - full text", "warm",
               "scripts/fetch_general_publication_bodies.py",
               ("--apply", "--newest", "--limit", "60", "--workers", "1"),
               timeout=900, stale_after_hours=48, hours=_ONCE_A_DAY),
    SourceSpec("secondary_acts_cellar", "Delegated and implementing acts (Official Journal)", "warm",
               "scripts/sync_secondary_acts_cellar.py", ("--apply",),
               timeout=600, stale_after_hours=48, hours=_ONCE_A_DAY),
    SourceSpec("register_bodies", "Commission register - full text", "warm",
               "scripts/fetch_register_bodies_from_cellar.py", ("--apply", "--limit", "40"),
               timeout=600, stale_after_hours=48, hours=_ONCE_A_DAY),
    # Weekly, on the same run: the check on Monday, the thesaurus on Wednesday (it needs
    # migration 351 and fails, saying so, without it).
    SourceSpec("check_rsb_opinions", "Regulatory Scrutiny Board opinions - Cellar check", "warm",
               "scripts/check_rsb_opinions_cellar.py", timeout=300, stale_after_hours=192,
               is_audit=True, hours=_ONCE_A_DAY, weekdays=(0,)),
    SourceSpec("eurovoc_taxonomy", "EuroVoc thesaurus", "warm",
               "scripts/load_eurovoc_taxonomy.py", ("--apply",),
               timeout=1800, stale_after_hours=192, hours=_ONCE_A_DAY, weekdays=(2,)),
    # Full-text Catalan for the day's OJ. "oj_catalan" above translates each
    # entry's TITLE + explanation; these two translate the ACT ITSELF, which is
    # what makes a My OJ card link to Catalan instead of falling back to the
    # English EUR-Lex page. They ran only from a local launchd job that had
    # never once succeeded (exit 78, Full Disk Access), so full text silently
    # stopped on 24 Jul 2026 while titles kept flowing.
    #
    # Sized for STEADY STATE, not backlog: ~140s/item means --limit 10 fits
    # inside the timeout, and the ~3h fast tier gives 8 runs/day = ~80 items,
    # comfortably above the ~60 entries a normal OJ day publishes. A historical
    # backlog is cleared by running the same scripts locally with a big --limit;
    # both are idempotent (they skip anything already in catalan_translations).
    #
    # 23 Sep 2026: neither had produced a page on Railway. Both opened
    # backend/.env, which a container does not have, and both left the upload to
    # a Mac-only deploy loop. They now read the environment, upload each page in
    # the same run (scripts/_oj_catalan_runtime.py), and take --budget 1500 so an
    # oversized act is skipped and cooled down inside the 1800s kill instead of
    # getting the whole job killed at the head of the queue on every run.
    #
    # 8 Oct 2026: 480s each, 360s per act. Two 1500s budgets on top of the ~22 min
    # the rest of the fast tier takes ended 75 min after the hour, past the
    # dispatcher's 50-min wait, so the run was reported unfinished and Railway mailed
    # a crash. An act cut by the run budget is retried next run, never cooled down.
    # 360 leaves 90s for setup and the C-series page fetch, so the act at the head of
    # the queue always gets its full ceiling and a too-long one is still cooled down.
    SourceSpec("oj_acts_ca", "My OJ - Catalan full text (L)", "fast", "scripts/translate_oj_daily_acts.py", ("--limit", "10", "--budget", "480", "--per-act", "360"), timeout=1800, stale_after_hours=14),
    SourceSpec("oj_c_ca",    "My OJ - Catalan full text (C)", "fast", "scripts/translate_oj_c_series.py",   ("--limit", "10", "--budget", "480", "--per-act", "360"), timeout=1800, stale_after_hours=14),
]
# fmt: on


def sources_for_tier(tier: str) -> List[SourceSpec]:
    return [s for s in MEUB_SOURCES if s.tier == tier]


def all_source_keys() -> List[str]:
    return [s.key for s in MEUB_SOURCES]


def get_source(key: str) -> SourceSpec | None:
    return next((s for s in MEUB_SOURCES if s.key == key), None)
