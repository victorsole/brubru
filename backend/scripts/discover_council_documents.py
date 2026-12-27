"""Discover Council register documents by reference, from data.consilium (not walled).

Why (28 Sep 2026): the Council register SEARCH and LISTING pages on
www.consilium.europa.eu answer Railway's address with a browser challenge (HTTP 403),
so `council_documents` failed 5 of 5 runs and nothing new reached Council Watch. The
same documents are served by reference over plain HTTP at data.consilium.europa.eu,
reachable from the Railway container (measured: 200 with a real %PDF). Council
references are sequential within a year and series:

  CM  meeting notices and provisional agendas of Council working parties (dense)
  ST  standard documents, incl. Council meeting agendas (gaps: restricted ones 404)
  WK  working documents (sparse)

Why it changed (14 Oct 2026): asking only for the numbers after the highest one held
found about half of what the Council publishes. Every number was probed that day:
CM 4301-4608, 217 served and 112 held; ST 13600-14436, 204 served and 80 held. A
document published after the job had passed its number was never asked for again, and
revisions, addenda and corrigenda (REV, ADD, COR) were never asked for at all. Since
15 July 2024 the register serves roughly 20,000 first versions; 556 were held.

Each run now does three things, per series:
  forward   the numbers after the highest held, until a run of misses (as before)
  gaps      the numbers in the recent window (about three weeks) that are not held,
            a third of them per run, so each is asked again once a day
  versions  for documents in that window, the next REV, ADD and COR not held
`--sweep` asks every unheld number in a range, with its versions: the backfill, run
by hand, resumable because a held document is never asked for again.
The scheduled run also asks one part of the older unheld numbers (OLD_DEPTH, a week per round);
`--check` reports held and unheld counts without asking anything.

Each series stops after a run of consecutive misses (a 404 is "not published", not an
error). Documents are written with the register ingest's own upsert, so rows are
identical whichever route found them. For meeting notices the meeting date is kept in
extra_metadata.meeting_date, so Council Watch can say when the group meets.

Verdict: exit 1 when data.consilium answers nothing at all (a 404 is an answer, a
timeout or a 5xx is not); `[SYNC_STATUS] degraded` when the time budget ran out or
more than a fifth of the requests went unanswered; 0 otherwise.

    python3.12 scripts/discover_council_documents.py --apply                # scheduled form
    python3.12 scripts/discover_council_documents.py --series CM --max 20   # dry run
    python3.12 scripts/discover_council_documents.py --sweep --series ST --year 2025 \\
        --from-number 5000 --to-number 18500 --max-seconds 0 --apply       # backfill
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402

from scripts.cron_dispatch import _brussels_hour  # noqa: E402
from scripts.ingest_council_documents import SOURCE_REGISTER, _clean, _engine, _persist  # noqa: E402
from services.scrapers.council_register import CouncilDoc, fetch_document_text  # noqa: E402

# Consecutive misses after which a series is taken to have reached its end. Lower than
# before 14 Oct 2026 (ST 250, WK 150): a number passed too early is now asked again by
# the gap pass, so forward no longer has to wait out every restricted document.
MISS_LIMIT = {"CM": 30, "ST": 100, "WK": 60}
# The recent window re-asked for late publications: about three weeks of numbers.
GAP_WINDOW = {"CM": 400, "ST": 800, "WK": 400}
# The window is split across the day's runs: the warm tier, at 09, 15 and 21 Brussels time.
SLOTS = 3
# Older unheld numbers are asked again too (27 Dec 2026): the Council releases some papers weeks
# after their number has left the window above (of 1,173 ST numbers unheld in November's range,
# 55 were served, released between 15 and 17 December). Each run asks one part; 21 runs (a week)
# cover the whole depth.
OLD_DEPTH = 4_000
OLD_PARTS = 21
VERSION_KINDS = ("REV", "ADD", "COR")
# The whole text, not a 200,000-character slice of it: 31 documents were cut there.
MAX_TEXT = 2_000_000
_UA = {"User-Agent": "Mozilla/5.0 (compatible; BrubruIngest/1.0)"}
_MONTH = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
_MONTH_NUMBER = {name: i for i, name in enumerate(_MONTH[1:-1].split("|"), start=1)}


def _spaced(word: str) -> str:
    """A word whose letters a PDF may have set apart: 'Brus sels', 'Jul y'."""
    return r"\s?".join(re.escape(c) for c in word)


_MONTH_SPACED = "(" + "|".join(_spaced(m) for m in _MONTH[1:-1].split("|")) + ")"
# "Brussels, 23 September 2026", and what older PDFs give: "Brussels , 19 July 2024",
# "Brus sels , 2 2 July 2 024" (26 of the first 2024 documents read back undated).
_DATE_RE = re.compile("(?:" + "|".join(_spaced(c) for c in ("Brussels", "Luxembourg", "Strasbourg")) + ")"
                      + r"\s*,\s*(\d\s?\d?)\s+" + _MONTH_SPACED + r"\s+(\d\s?\d\s?\d\s?\d)")
_MEETING_RE = re.compile(r"Date\s*:\s*(\d{1,2})\s+" + _MONTH + r"\s+(\d{4})")
# A subject line ends at the meeting details, at the page footer ("5003/25 2 JAI.1"), at
# "Delegations will find" or at the first numbered paragraph: the text is one line once
# collapsed, and on 14 Oct 2026 titles ran on into "5003/25 2 JAI.1 LIMITE EN 1. Introduction".
_SUBJECT_RE = re.compile(
    r"Subject\s*:\s*(.+?)(?=\s+(?:Date|Time|Venue|Format)\s*:|\s+\d{3,5}\s?/\s?\d{2}\s+\d+\s"
    r"|\s+Delegations\s+will\s+find|\s+(?:1|I)\.\s+[A-Z]|\n\s*\n|$)", re.S)
# Agendas, lists of 'A' items and summary records carry no "Subject:" line: the document
# names its kind and the body it serves in a heading. "COUNCIL OF THE EUROPEAN UNION1
# (Economic and Financial Affairs)" (footnote digit included), "PERMANENT REPRESENTATIVES
# COMMITTEE (Part 2)", "SPECIAL COMMITTEE ON AGRICULTURE".
_KINDS = {"PROVISIONAL AGENDA": "Provisional agenda",
          "PROVISIONAL LIST OF 'A' ITEMS": "Provisional list of 'A' items",
          "LIST OF ADOPTED 'A' ITEMS": "List of adopted 'A' items",
          "LIST OF 'A' ITEMS": "List of 'A' items",
          "SUMMARY RECORD": "Summary record",
          "DRAFT MINUTES": "Draft minutes"}
_HEADING_RE = re.compile(
    r"(PROVISIONAL AGENDA|PROVISIONAL LIST OF 'A' ITEMS|LIST OF ADOPTED 'A' ITEMS|LIST OF 'A' ITEMS"
    r"|SUMMARY RECORD|DRAFT MINUTES)\s+"
    r"(?:(COUNCIL OF THE EUROPEAN UNION)\d?\s*\(((?:[^()]|\([^()]*\))*)\)"
    r"|(PERMANENT REPRESENTATIVES COMMITTEE)\s*\((Part \d)\)"
    r"|((?:[A-Z][A-Z'\-]+\b\s*){2,}))")
# "11 December 2026", "4 and 5 June 2026", and a meeting across two months: "30 November and
# 1 December 2026". Until 16 Dec 2026 the last form was read as its second day, so the Transport
# Council of 30 November was filed under 1 December, beside the Telecommunications Council (O272).
_HEADING_WHEN_RE = re.compile(r"(?P<d1>\d{1,2})(?:\s+(?P<m1>" + _MONTH[1:-1] + r"))?(?:\s+and\s+(?P<d2>\d{1,2}))?"
                              r"\s+(?P<m2>" + _MONTH[1:-1] + r")\s+(?P<y>\d{4})")
_SMALL = {"On", "Of", "The", "And", "For", "In", "To"}


def heading_when(m) -> tuple:
    """(first day, the words as the heading gives them) for a _HEADING_WHEN_RE match.

    The heading names the year once, after the last day: across a year's end ("31 December and
    1 January 2027") the first day falls in the year before."""
    year = int(m.group("y"))
    if m.group("m1") and _MONTH_NUMBER[m.group("m1")] > _MONTH_NUMBER[m.group("m2")]:
        year -= 1
    first = _ymd(m.group("d1"), m.group("m1") or m.group("m2"), year)
    words = (m.group("d1") + (f" {m.group('m1')}" if m.group("m1") else "")
             + (f" and {m.group('d2')}" if m.group("d2") else "") + f" {m.group('m2')} {m.group('y')}")
    return first, words


def _ymd(day, month, year) -> date | None:
    try:
        return datetime.strptime(f"{day} {month} {year}", "%d %B %Y").date()
    except ValueError:
        return None


def _d(m) -> date | None:
    if not m:
        return None
    return _ymd(*(re.sub(r"\s", "", m.group(i)) for i in (1, 2, 3)))


def _tidy(name: str) -> str:
    name = " ".join(name.split())
    return re.sub(r"\(\s+", "(", re.sub(r"\s+([,)])", r"\1", name))


def _body_name(m) -> str:
    if m.group(2):
        return f"Council ({_tidy(m.group(3))})"
    if m.group(4):
        return f"Coreper ({m.group(5)})"
    words = [w.capitalize() for w in m.group(6).split()]
    return " ".join(w.lower() if i and w in _SMALL else w for i, w in enumerate(words))


# The cover: "... (OR. en) 16638 /26 VOTE 79 INF 371 LIMITE CODEC 2338 Interinstitutional File: 2026/0044 (COD)".
_CODES_RE = re.compile(r"\(OR\.\s*[a-z]{2}(?:\s*,\s*[a-z]{2})*\)\s+\d{3,6}\s*/\s*(?:\d+\s*/\s*)?\d{2}"
                       r"(?:\s+(?:REV|ADD|COR|EXT)\s*\d+)*((?:\s+(?:LIMITE|[A-Z][A-Z\-]{0,11}\s+\d{1,5}(?!\s*/)))+)")
_FILE_RE = re.compile(r"Interinstitutional Files?\s*:\s*(\d{4}/\d{3,4}\s*\(\s*[A-Z]{2,4}\s*\))")


def cover(head: str) -> tuple[list, str | None]:
    """(subject-matter codes, interinstitutional file) printed on the first page."""
    codes = _CODES_RE.search(head)
    ref = _FILE_RE.search(head)
    return (re.findall(r"\b([A-Z][A-Z\-]{0,11})\s+\d", codes.group(1)) if codes else [],
            re.sub(r"\s+", "", ref.group(1)) if ref else None)


def parse(ref: str, body: str) -> dict:
    """Title, document date, subject codes, procedure file and (for meetings) meeting date."""
    head = " ".join(body[:5000].split())
    title = None
    m = _SUBJECT_RE.search(head)
    if m:
        title = m.group(1).strip()
    meeting = _d(_MEETING_RE.search(head))
    h = _HEADING_RE.search(head)
    if h:
        when = _HEADING_WHEN_RE.search(head, h.end(), h.end() + 300)
        first, words = heading_when(when) if when else (None, None)
        if when and not meeting:
            meeting = first
        if not title:
            title = f"{_KINDS[h.group(1)]}: {_body_name(h)}" + (f", {words}" if when else "")
    return {"title": (title or ref)[:400], "published": _d(_DATE_RE.search(head)),
            "meeting_date": meeting, **dict(zip(("subject_matters", "interinstitutional_ref"), cover(head)))}


# The titles the Council meetings routes read (api/v1/_council_meetings_from_register.py, _SQL_TITLE:
# a test keeps the two equal). Only a heading of this form replaces a stored title.
COUNCIL_PAPER_TITLE = ("^(Provisional agenda|Provisional list of 'A' items|List of adopted 'A' items"
                       "|List of 'A' items|Draft minutes): Council \\(")


def reparse_stored(engine, apply: bool) -> list:
    """Re-title the Council's meeting papers from their stored text with the current parser.

    Two kinds of stored title kept papers out of /council-meetings (O272, 16 Dec 2026): 21 papers
    the register's listing route stored before 28 Sep as "COUNCIL OF THE EUROPEAN UNION (General
    Affairs) Also available in: BG ..." (the 22 September GAC and 29 June EPSCO agendas among
    them), and 4 papers of the Transport Council of "30 November and 1 December 2026", read as
    1 December. Reads the papers already in the route's form or in that older form, and changes
    a title or meeting date only to a Council heading's; a meeting date is never removed.
    Returns (id, reference, old title, new title, old date, new date) for each change."""
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT id, external_id, title, extra_metadata->>'meeting_date' AS meeting_date, "
            "       left(html_content, 8000) AS head "
            "FROM institutional_publications "
            "WHERE source_slug = :s AND category = 'document' "
            "  AND (title ~ :rx OR title ~* '^COUNCIL OF THE EUROPEAN UNION')"),
            {"s": SOURCE_REGISTER, "rx": COUNCIL_PAPER_TITLE}).mappings().all()
    changes = []
    for r in rows:
        meta = parse(r["external_id"], r["head"] or "")
        if not re.match(COUNCIL_PAPER_TITLE, meta["title"]):
            continue
        new_date = meta["meeting_date"].isoformat() if meta["meeting_date"] else r["meeting_date"]
        if meta["title"] != r["title"] or new_date != r["meeting_date"]:
            changes.append((r["id"], r["external_id"], r["title"], meta["title"], r["meeting_date"], new_date))
    if apply and changes:
        with engine.begin() as conn:
            for row_id, _ref, _old, title, _od, new_date in changes:
                conn.execute(text(
                    "UPDATE institutional_publications SET title = :t, extra_metadata = "
                    "coalesce(extra_metadata, '{}'::jsonb) || jsonb_build_object('meeting_date', CAST(:m AS text)) "
                    "WHERE id = :id"), {"t": title, "m": new_date, "id": row_id})
    return changes


def held(conn, series: str, year: int) -> set[str]:
    """Every reference held for a series and year, versions included."""
    return set(conn.execute(text(
        "SELECT external_id FROM institutional_publications "
        "WHERE source_slug = :s AND external_id ~ :rx"),
        {"s": SOURCE_REGISTER, "rx": f"^{series}-[0-9]+-{year}-"}).scalars())


def init_numbers(refs: set[str]) -> set[int]:
    return {int(r.split("-")[1]) for r in refs if r.endswith("-INIT")}


def ref_of(series: str, n: int, year: int, kind: str = "INIT", i: int = 0) -> str:
    return f"{series}-{n}-{year}-INIT" if kind == "INIT" else f"{series}-{n}-{year}-{kind}-{i}"


def url_of(ref: str) -> str:
    return f"https://data.consilium.europa.eu/doc/document/{ref}/en/pdf"


def next_versions(refs: set[str], series: str, n: int, year: int) -> list[str]:
    """The next REV, ADD and COR of document n that is not held yet."""
    out = []
    for kind in VERSION_KINDS:
        i = 1
        while ref_of(series, n, year, kind, i) in refs:
            i += 1
        out.append(ref_of(series, n, year, kind, i))
    return out


def older_part(have: set, top: int, series: str, day: date, slot: int) -> list:
    """This run's part of the unheld numbers below the recent window."""
    part = (day.toordinal() * SLOTS + slot) % OLD_PARTS
    return [k for k in range(max(1, top - OLD_DEPTH), top - GAP_WINDOW[series] + 1)
            if k % OLD_PARTS == part and k not in have]


def slot_now(now: datetime | None = None) -> int:
    """Which third of the gap window this run asks: morning, afternoon or evening in Brussels,
    so the warm tier's three runs (09, 15 and 21 Brussels) ask each number once a day.

    Until 16 Dec 2026 this was the UTC hour // 8. The tier runs on Brussels time, so when the
    clocks went back on 25 Oct its runs moved from 07, 13 and 19 UTC to 08, 14 and 20, which
    gave slots 1, 1 and 2: the numbers divisible by three were never asked again once the
    forward pass had passed them (B049, O272). In the window on 16 Dec, 23 such ST documents
    were held against 78 and 87 for the other two thirds, and ECOFIN's 11 December list of
    'A' items, ST 16542/26, was served and not held. The dispatcher's own clock is used."""
    now = now or datetime.now(timezone.utc)
    lh = _brussels_hour(now if now.tzinfo else now.replace(tzinfo=timezone.utc))
    return 0 if lh < 12 else 1 if lh < 18 else 2


class Asker:
    """Asks data.consilium for one reference and keeps the counts the verdict needs."""

    def __init__(self, client, pace: float):
        self.client, self.pace = client, pace
        self.asked = self.answered = self.found = 0

    def exists(self, ref: str) -> bool:
        self.asked += 1
        try:
            r = self.client.get(url_of(ref), headers={"Range": "bytes=0-3"})
        except Exception as exc:  # noqa: BLE001
            print(f"  {ref}: {type(exc).__name__}")
            return False
        finally:
            time.sleep(self.pace)
        if r.status_code in (200, 206, 404, 410):
            self.answered += 1
        ok = r.status_code in (200, 206) and r.content[:4] == b"%PDF"
        self.found += ok
        return ok


def store(engine, ref: str, apply: bool) -> bool:
    doc = CouncilDoc(external_id=ref, title=ref, url=url_of(ref), published=None,
                     subject_matters=[], category="document")
    # Cleaned before parse: a title holding a lone surrogate would end the run at the
    # print below, before the write could clean it.
    body = _clean(fetch_document_text(doc, max_chars=MAX_TEXT)) or ""
    meta = parse(ref, body)
    doc.title, doc.published = meta["title"], meta["published"]
    doc.subject_matters = meta["subject_matters"]
    print(f"  {ref}: {doc.published} {doc.title[:80]}")
    if not apply:
        return False
    with engine.begin() as conn:
        _persist(conn, doc, SOURCE_REGISTER, body or None)
        extra = {k: v for k, v in (("meeting_date", meta["meeting_date"] and meta["meeting_date"].isoformat()),
                                   ("interinstitutional_ref", meta["interinstitutional_ref"])) if v}
        if extra:
            conn.execute(text(
                "UPDATE institutional_publications SET extra_metadata = "
                "coalesce(extra_metadata, '{}'::jsonb) || CAST(:m AS jsonb) "
                "WHERE source_slug = :s AND external_id = :e"),
                {"m": json.dumps(extra),
                 "s": SOURCE_REGISTER, "e": ref})
    return True


def chase_versions(asker, engine, refs, series, n, year, apply, deadline) -> int:
    """Ask the next REV, ADD and COR of a document; follow each one found to the next."""
    written = 0
    queue = next_versions(refs, series, n, year)
    while queue and time.monotonic() < deadline:
        ref = queue.pop(0)
        if not asker.exists(ref):
            continue
        written += store(engine, ref, apply)
        refs.add(ref)
        kind, i = ref.split("-")[3], int(ref.split("-")[4])
        queue.append(ref_of(series, n, year, kind, i + 1))
    return written


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--series", action="append", choices=list(MISS_LIMIT), default=[])
    ap.add_argument("--year", type=int, default=date.today().year)
    ap.add_argument("--max", type=int, default=400, help="new documents per series and run (forward)")
    ap.add_argument("--max-seconds", type=int, default=420, help="time budget; 0 = none")
    ap.add_argument("--pace", type=float, default=0.15)
    ap.add_argument("--slot", type=int, choices=range(SLOTS), help="gap third to ask (default: by the Brussels hour)")
    ap.add_argument("--no-gaps", action="store_true", help="forward only, as before 14 Oct 2026")
    ap.add_argument("--sweep", action="store_true", help="ask every unheld number in a range (backfill)")
    ap.add_argument("--from-number", type=int, default=1)
    ap.add_argument("--to-number", type=int)
    ap.add_argument("--check", action="store_true", help="only report held and unheld numbers; no requests")
    ap.add_argument("--reparse-stored", action="store_true",
                    help="only re-title the stored Council meeting papers from their text (O272); no requests")
    args = ap.parse_args(argv)

    if args.reparse_stored:
        changes = reparse_stored(_engine(), args.apply)
        for _id, ref, old, new, od, nd in changes:
            print(f"  {ref}: {old[:70]!r} ({od}) -> {new[:90]!r} ({nd})")
        print(f"[reparse] {len(changes)} papers {'re-titled' if args.apply else 'to re-title (dry run: nothing written)'}")
        return 0

    series_list = args.series or ["CM", "ST", "WK"]
    if args.check:
        engine = _engine()
        for series in series_list:
            with engine.connect() as conn:
                have = init_numbers(held(conn, series, args.year))
            top = max(have, default=0)
            for label, low in (("recent window", top - GAP_WINDOW[series] + 1), (f"last {OLD_DEPTH:,}", top - OLD_DEPTH)):
                numbers = range(max(1, low), top + 1)
                unheld = sum(1 for k in numbers if k not in have)
                print(f"[check] {series}-{args.year}: {label} {numbers.start}-{top}: {len(numbers) - unheld} held, "
                      f"{unheld} unheld (an unheld number may be unpublished, restricted or unused)")
        return 0
    deadline = time.monotonic() + (args.max_seconds or 10 ** 9)
    slot = args.slot if args.slot is not None else slot_now()
    written = 0
    unfinished = []
    engine = _engine()
    client = httpx.Client(timeout=40, headers=_UA, follow_redirects=True)
    asker = Asker(client, args.pace)
    try:
        for series in series_list:
            with engine.connect() as conn:
                refs = held(conn, series, args.year)
            have = init_numbers(refs)
            top = max(have, default=0)

            if args.sweep:
                hi = args.to_number or top
                todo = [n for n in range(args.from_number, hi + 1) if n not in have]
                print(f"[sweep] {series}-{args.year}: {len(todo)} unheld numbers in {args.from_number}-{hi}")
                for n in todo:
                    if time.monotonic() > deadline:
                        unfinished.append(series)
                        break
                    if asker.exists(ref_of(series, n, args.year)):
                        written += store(engine, ref_of(series, n, args.year), args.apply)
                        refs.add(ref_of(series, n, args.year))
                        written += chase_versions(asker, engine, refs, series, n, args.year, args.apply, deadline)
                continue

            # forward: the numbers after the highest held
            n, misses, got = top, 0, 0
            print(f"[forward] {series}-{args.year}: highest held {top}")
            while misses < MISS_LIMIT[series] and got < args.max:
                if time.monotonic() > deadline:
                    unfinished.append(series)
                    break
                n += 1
                ref = ref_of(series, n, args.year)
                if not asker.exists(ref):
                    misses += 1
                    continue
                misses, got = 0, got + 1
                written += store(engine, ref, args.apply)
                refs.add(ref)
                have.add(n)
            if args.no_gaps or series in unfinished:
                continue

            # gaps and versions: this run's third of the recent window
            window = [k for k in range(max(1, top - GAP_WINDOW[series] + 1), top + 1) if k % SLOTS == slot]
            gaps = [k for k in window if k not in have]
            print(f"[gaps] {series}-{args.year}: slot {slot}, {len(gaps)} unheld of {len(window)} numbers")
            for k in gaps:
                if time.monotonic() > deadline:
                    unfinished.append(series)
                    break
                if asker.exists(ref_of(series, k, args.year)):
                    written += store(engine, ref_of(series, k, args.year), args.apply)
                    refs.add(ref_of(series, k, args.year))
                    have.add(k)
            for k in [k for k in window if k in have]:
                if time.monotonic() > deadline:
                    if series not in unfinished:
                        unfinished.append(series)
                    break
                written += chase_versions(asker, engine, refs, series, k, args.year, args.apply, deadline)

        # Older numbers, after every series has had its forward and recent pass: what the budget
        # leaves unasked here comes round again next week.
        if not (args.sweep or args.no_gaps):
            today = datetime.now(timezone.utc).date()
            for series in series_list:
                with engine.connect() as conn:
                    refs = held(conn, series, args.year)
                have = init_numbers(refs)
                part = older_part(have, max(have, default=0), series, today, slot)
                asked = 0
                for k in part:
                    if time.monotonic() > deadline:
                        break
                    asked += 1
                    ref = ref_of(series, k, args.year)
                    if asker.exists(ref):
                        written += store(engine, ref, args.apply)
                        refs.add(ref)
                        written += chase_versions(asker, engine, refs, series, k, args.year, args.apply, deadline)
                print(f"[older] {series}-{args.year}: asked {asked} of {len(part)} unheld numbers in this run's part")
    finally:
        client.close()

    print(f"[discover] asked {asker.asked}, answered {asker.answered}, found {asker.found}, "
          f"written {written}{'' if args.apply else ' (dry run: nothing written)'}")
    if asker.asked and not asker.answered:
        print("[ERROR] data.consilium answered none of the requests")
        return 1
    reasons = []
    if unfinished:
        reasons.append(f"time budget ran out in {', '.join(unfinished)}")
    if asker.asked and asker.answered < 0.8 * asker.asked:
        reasons.append(f"{asker.asked - asker.answered} of {asker.asked} requests unanswered")
    if reasons:
        print(f"[SYNC_STATUS] degraded: {'; '.join(reasons)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
