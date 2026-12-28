#!/usr/bin/env python3.12
"""
Agency and body publications from the Publications Office (Cellar), by corporate author.

Fills the `publication` folders of the bodies (economy_items) with the publications Cellar
holds under each body's corporate-body code and Brubru does not hold yet. The body's own
website reader stays the writer of its rows; this job writes only rows of source_kind
'cellar_pub' and never changes another writer's row. When the website reader later stores the
same title, the Cellar row points at it (superseded_by, migration 390): lists show the website's
row only, the Cellar id still answers. It is not marked removed: the work was not withdrawn.

Cellar answers one query with a different number of rows from one call to the next, so each
body is read as a union of repeated answers, twice for a backfill (services/sync/cellar_union).

Usage (from backend/):
    python3.12 scripts/sync_cellar_body_publications.py                      # dry run, last 180 days
    python3.12 scripts/sync_cellar_body_publications.py --since 2025-01-01   # dry run, the backfill
    python3.12 scripts/sync_cellar_body_publications.py --apply --body-limit 100
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.sync import cellar_union as cu  # noqa: E402

SOURCE_KIND = "cellar_pub"
ITEM_TYPE = "publication"
DETAIL = "https://op.europa.eu/en/publication-detail/-/publication/{uuid}"
_AUTH = "http://publications.europa.eu/resource/authority/"
_ENG = f"<{_AUTH}language/ENG>"

# body_code of economy_items -> corporate-body authority codes. Only bodies that have a
# /publications route. Cellar spells several differently (LISA, ERC, CHJU, FUSEN, SNSJU, OSHA);
# renamed bodies keep their predecessor codes. A code Cellar does not know returns no row, which
# reads as "nothing missing": tests/test_cellar_body_publications.py checks every code.
BODIES: dict[str, tuple[str, ...]] = {
    "ecb": ("ECB",), "eba": ("EBA",), "esma": ("ESMA",), "eiopa": ("EIOPA",), "esrb": ("ESRB",),
    "srb": ("SRB",), "eib": ("EIB",), "amla": ("AMLA",), "eppo": ("EPPO",), "esm": ("ESM",),
    "berec": ("BEREC",), "acer": ("ACER",), "enisa": ("ENISA",), "eu_lisa": ("LISA", "LISA_2011_0"),
    "cpvo": ("CPVO",), "ecdc": ("ECDC",), "efsa": ("EFSA",), "euda": ("EUDA", "EMCDDA"),
    "eige": ("EIGE",), "cedefop": ("CEDEFOP",), "eu_osha": ("OSHA",), "eeas": ("EEAS",),
    "easa": ("EASA",), "emsa": ("EMSA",), "era": ("ERA",), "euspa": ("EUSPA",),
    "eurofound": ("EUROFOUND",), "eacea": ("EACEA",), "eismea": ("EISMEA",), "ercea": ("ERC",),
    "rea": ("REA",), "eas": ("EAS",), "cert_eu": ("CERT-EU",), "eca": ("ECA",), "edps": ("EDPS",),
    "euiss": ("EUISS",), "eda": ("EDA",), "hydrogen": ("CHJU", "FCH", "FCH_2008_0"), "sesar": ("SESAR",),
    "f4e": ("FUSEN",), "sns": ("SNSJU",),
}

# Publication resource types only. Legal acts, opinions, notices, budgets and corrigenda have
# their own routes (ECB legal, EUR-Lex), so they are not publications here.
TYPES = (
    "PUB_GEN", "REPORT", "REPORT_TEC", "REPORT_ANNUAL", "REPORT_AAR", "REPORT_SPECIAL",
    "REPORT_ANNUAL_DAS", "REPORT_ANNUAL_SPECIF", "REPORT_SPECIF", "REPORT_FINAL",
    "REPORT_PROGRESS", "REPORT_SURV", "JOINT_REPORT", "STU", "STU_EVL", "STU_CASE",
    "STU_SUM_EXE", "FACTSHEET", "GUIDE", "GUIDELINE_GEN", "EDUCATIONAL", "SUM_EXE",
    "NEWSLETTER", "MONO", "GUIDELINE_LIGNES",
)

# Never aggregate in Cellar: MIN(?d) under GROUP BY returned wrong dates at random (27 Dec 2026, 830
# of 1,048 works here) and MIN(?t) a title in another language (O320). Dates and titles are two plain
# DISTINCT reads; the choice is made here.
_QUERY = cu.PREFIXES + (
    "SELECT DISTINCT ?w {columns} WHERE {{\n"
    " VALUES ?a {{ {agents} }} VALUES ?rt {{ {types} }}\n"
    " ?w cdm:work_created_by_agent ?a ; cdm:work_has_resource-type ?rt ; cdm:work_date_document ?d .\n"
    " ?e cdm:expression_belongs_to_work ?w ; cdm:expression_uses_language " + _ENG + " ; cdm:expression_title ?t .\n"
    ' FILTER(?d >= "{since}"^^xsd:date && ?d <= "{until}"^^xsd:date)\n'
    "}}"
)
_DATES, _TITLES = "?d", "?t (LANG(?t) AS ?l)"


def _best_title(found: list[tuple[str, str]]) -> str:
    """Among a work's (language tag, title) pairs: English, then untagged, then multilingual. A strict
    LANG = "en" filter would drop works whose English title is tagged "fr" or "mul"."""
    rank = {"en": 0, "": 1, "mul": 2}
    return min(found, key=lambda p: (rank.get(p[0].split("-")[0], 3), p[1]))[1]


def norm(title: str | None) -> str:
    folded = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", folded)


def title_keys(title: str) -> set[str]:
    """The full title, and either side of the first ' : ' when long enough to identify a work.
    Cellar writes "<title> : <subtitle>" but also "<series> : <title>" ("Country report : ...")."""
    keys = {norm(title)}
    parts = title.split(" : ", 1)
    if len(parts) == 2:
        keys.update(k for k in map(norm, parts) if len(k) >= 25)
    # "Special report 12/2026: <title>", "Factsheet: <title>": the bodies' sites prefix a series
    # label (no space before the colon, unlike Cellar's " : " before a subtitle).
    labelled = re.match(r"[^:]{1,40}[^\s:]:\s+(.+)$", title)
    if labelled and len(norm(labelled[1])) >= 15:
        keys.add(norm(labelled[1]))
    return keys - {""}


# A head this long identifies one work, so a held title that contains it is the same publication
# ("Special report 30/2026: <head> – <subtitle>" on the body's site; "<head> : <subtitle>" in Cellar).
CONTAINED_HEAD = 30


def is_held(title: str, held_keys: set[str]) -> bool:
    if title_keys(title) & held_keys:
        return True
    full, head = norm(title), norm(title.split(" : ")[0])
    if len(full) >= CONTAINED_HEAD and any(full in key or (len(key) >= CONTAINED_HEAD and key in full)
                                           for key in held_keys):
        return True
    tail = norm(title.split(" : ", 1)[1]) if " : " in title else ""
    return any(len(part) >= CONTAINED_HEAD and any(part in key for key in held_keys) for part in (head, tail))


# Two titles that share most of their words are one publication under another title ("Spotlight on
# jobs and skills" / "Spotlights on skills and jobs"), unless they name different numbers, places or
# IT systems, or swap a word: those are different editions or different reports.
TWIN_JACCARD = 0.6
_YEAR = re.compile(r"(19|20)\d\d$")
_PLACES = frozenset((
    "austria belgium bulgaria croatia cyprus czechia czech denmark estonia finland france germany "
    "greece hungary ireland italy latvia lithuania luxembourg malta netherlands poland portugal "
    "romania slovakia slovenia spain sweden iceland norway liechtenstein switzerland albania bosnia "
    "montenegro macedonia serbia turkey turkiye ukraine moldova georgia kosovo israel jordan lebanon "
    "egypt tunisia morocco algeria balkans kingdom usa cesee china india japan brazil canada mexico "
    "africa asia pacific america russia belarus armenia azerbaijan kazakhstan uzbekistan kyrgyzstan "
    "tajikistan turkmenistan vietnam indonesia korea australia zealand argentina chile colombia peru "
    "ecuador bolivia uruguay paraguay venezuela cuba senegal kenya nigeria ethiopia ghana rwanda "
    "tanzania uganda angola mozambique zambia zimbabwe namibia botswana cameroon congo libya sudan "
    "mali niger chad somalia iraq iran syria yemen afghanistan pakistan bangladesh nepal lanka "
    "thailand philippines malaysia singapore cambodia laos myanmar mongolia gulf mediterranean sahel "
    "caribbean arctic").split())
# The EU's large IT systems: their yearly reports read alike and are never each other's.
_SYSTEMS = frozenset("sis vis eurodac ees etias ecris prum dublinet".split())
# A quarter or a month names the edition as much as a number does.
_PERIODS = frozenset(("first second third fourth january february march april may june july august "
                      "september october november december").split())


def _words(title: str) -> set[str]:
    folded = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower()
    for long, short in (("united states", "usa"), ("european investment bank", "eib"),
                        ("european union", "eu"), ("sesar 3", "sesar"), ("joint undertaking", "ju")):   # one name, two spellings
        folded = folded.replace(long, short)
    return set(re.findall(r"[a-z]{2,}|\d+", folded))


def _marks(words: set[str]) -> tuple[set[str], set[str]]:
    return {w for w in words if w.isdigit() or w in _PERIODS}, words & (_PLACES | _SYSTEMS)


def _variants(word: str, others: set[str]) -> bool:
    """True when `others` holds a form of the same word (token / tokenisation, spotlight / spotlights)."""
    return any(word[:4] == other[:4] for other in others)


def _substituted(mine: set[str], theirs: set[str]) -> bool:
    """Each side has a word of its own that the other has no form of ("home care" / "residential care")."""
    only_mine, only_theirs = mine - theirs, theirs - mine
    return (any(not _variants(w, only_theirs) for w in only_mine)
            and any(not _variants(w, only_mine) for w in only_theirs))


# Below this share of words, one substituted word makes it another work.
SURE_TWIN = 0.8


def _same_edition(mine: set[str], theirs: set[str]) -> bool:
    """The same numbers, the same years and compatible months. A year or a month given on one side
    only says nothing; two different sets of years ({2023, 2024} and {2024}) are two editions."""
    for pick in (lambda w: w.isdigit() and not _YEAR.match(w), lambda w: bool(_YEAR.match(w)),
                 lambda w: w in _PERIODS):
        a, b = {w for w in mine if pick(w)}, {w for w in theirs if pick(w)}
        if a != b and (a and b or pick("1")):   # a plain number on one side only is another work
            return False
    return True


def near_twin(title: str, held: list[tuple[str, set[str]]]) -> str | None:
    """The held title this one is a near-twin of, or None. `held`: (title, its words)."""
    words = _words(title)
    numbers, places = _marks(words)
    for other, theirs in held:
        share = len(words & theirs) / len(words | theirs) if words else 0
        if share < TWIN_JACCARD or (share < SURE_TWIN and _substituted(words, theirs)):
            continue
        their_numbers, their_places = _marks(theirs)
        if places != their_places:
            continue
        if not _same_edition(numbers, their_numbers):
            continue
        return other
    return None


def latin_title(title: str) -> bool:
    """False for a title mostly in Greek or Cyrillic: Cellar files some other-language titles
    under the English expression (CPVO's gazette), and they are not served as English."""
    letters = [c for c in title if c.isalpha()]
    return not letters or sum(unicodedata.name(c, "").startswith("LATIN") for c in letters) * 2 > len(letters)


def query(codes, since: date, until: date, columns: str = _DATES) -> str:
    return _QUERY.format(
        columns=columns,
        agents=" ".join(f"<{_AUTH}corporate-body/{c}>" for c in codes),
        types=" ".join(f"<{_AUTH}resource-type/{t}>" for t in TYPES),
        since=since.isoformat(), until=until.isoformat())


def _row(body: str, b: dict) -> dict | None:
    w, title = b.get("w"), (b.get("title") or "").strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", b.get("date") or "")
    if not w or not title or not m or not latin_title(title):
        return None
    uuid = w.rstrip("/").split("/")[-1]
    try:
        day = datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=timezone.utc)
    except ValueError:
        return None
    return {"body_code": body, "uuid": uuid, "cellar_uri": w, "title": title[:1000],
            "public_url": DETAIL.format(uuid=uuid), "document_date": day,
            "guid": f"cellar:{uuid}"}


def read_body(body: str, since: date, until: date, *, ask=cu.post_query, passes: int = 1):
    """(rows by Cellar uri, settled). `settled` False = the union is a lower bound."""
    settled = True

    def union(columns: str, key: str) -> list[dict]:
        nonlocal settled
        try:
            return cu.union_select(query(BODIES[body], since, until, columns), ("w", key), ask=ask)
        except cu.UnstableAnswer as exc:
            settled = False
            print(f"[WARN] {body}: Cellar answer did not settle ({exc}); using {len(exc.rows)} rows seen")
            return exc.rows

    def one() -> dict:
        dates: dict[str, list] = {}
        for b in union(_DATES, "d"):
            dates.setdefault(b.get("w"), []).append(b.get("d") or "")
        titles: dict[str, list] = {}
        for b in union(_TITLES, "t"):
            if (b.get("t") or "").strip():
                titles.setdefault(b.get("w"), []).append((b.get("l") or "", b["t"].strip()))
        out = {}
        for w, found in titles.items():
            if w not in dates:         # the date read did not return it: left for the next run
                continue
            r = _row(body, {"w": w, "title": _best_title(found), "date": min(filter(None, dates[w]), default="")})
            if r:
                out[r["cellar_uri"]] = r
        return out

    return cu.read_passes(one, passes), settled


def plan(rows: list[dict], held: list[tuple]) -> tuple[list[dict], list[dict], list[tuple], list[tuple]]:
    """(new rows, our rows whose title or date changed, (our id, website row id) now superseded,
    near-twins as (Cellar title, held title): held under another title, never inserted).

    `held`: (id, source_kind, guid, title, document_date, superseded) for every row of the body."""
    ours = {g: (i, t, d, rm) for i, k, g, t, d, rm in held if k == SOURCE_KIND and g}
    others: set[str] = set()
    others_words: list[tuple[str, set[str]]] = []
    for _i, k, _g, t, _d, _rm in held:
        if k != SOURCE_KIND and t:
            others |= title_keys(t)
            others_words.append((t, _words(t)))
    new, changed, twins = [], [], []
    for r in rows:
        if r["guid"] in ours:
            _i, t, d, _rm = ours[r["guid"]]
            if t != r["title"] or (d and d.date() != r["document_date"].date()):
                changed.append(r)
            continue
        if is_held(r["title"], others):
            continue
        twin = near_twin(r["title"], others_words)
        if twin:
            twins.append((r["title"], twin))
            continue
        new.append(r)
    website = [(i, title_keys(t)) for i, k, _g, t, _d, _s in held if k != SOURCE_KIND and t]
    superseded = []
    for i, t, _d, done in ours.values():
        newer = None if done or not t else next((o for o, keys in website if is_held(t, keys)), None)
        if newer is not None:
            superseded.append((i, newer))
    return new, changed, superseded, twins


# ---------------------------------------------------------------------------
# Database and bodies
# ---------------------------------------------------------------------------
_INSERT = """
INSERT INTO economy_items (body_code, item_type, title, public_url, document_date, creation_date,
                           source_kind, guid)
VALUES (%(body_code)s, 'publication', %(title)s, %(public_url)s, %(document_date)s, now(),
        'cellar_pub', %(guid)s)
ON CONFLICT (body_code, item_type, public_url) DO NOTHING
"""
_UPDATE = """
UPDATE economy_items SET title = %(title)s, document_date = %(document_date)s
WHERE body_code = %(body_code)s AND item_type = 'publication' AND source_kind = 'cellar_pub'
  AND guid = %(guid)s AND (title, document_date) IS DISTINCT FROM (%(title)s, %(document_date)s)
"""


def has_supersede_column(cur) -> bool:
    """Migration 390: deploy-order tolerant."""
    cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'economy_items' "
                "AND column_name = 'superseded_by'")
    return cur.fetchone() is not None


def held_rows(cur, body: str, marks: bool) -> list[tuple]:
    superseded = "superseded_by IS NOT NULL" if marks else "false"
    cur.execute(f"SELECT id, source_kind, guid, title, document_date, {superseded} FROM economy_items "
                "WHERE body_code = %s AND item_type = 'publication'", (body,))
    return cur.fetchall()


def fill_bodies(cur, conn, limit: int, deadline_seconds: float = 300) -> tuple[int, int]:
    """PDF text for our rows that have none. (filled, without text). Stops at the deadline, item by
    item; what is left has no body_txt and is picked up later. The order changes every week, so
    rows whose PDF gives no text cannot hold the front of the queue."""
    from scripts.fetch_general_publication_bodies import _q_batch, clean_text, fetch_one, pick

    cur.execute("SELECT id, guid FROM economy_items WHERE item_type = 'publication' "
                "AND source_kind = 'cellar_pub' AND body_txt IS NULL "
                "ORDER BY md5(id::text || to_char(now(), 'IYYY-IW')), id LIMIT %s", (limit,))
    todo = {f"http://publications.europa.eu/resource/cellar/{g.split(':', 1)[1]}": i
            for i, g in cur.fetchall() if g}
    conn.rollback()
    filled = empty = 0
    end = time.monotonic() + deadline_seconds
    uris = list(todo)
    for start in range(0, len(uris), 30):
        if time.monotonic() > end:
            break
        chunk = uris[start:start + 30]
        manifs: dict[str, list] = {}
        for sr in cu.post_query(_q_batch(chunk)):
            manifs.setdefault(sr.get("w"), []).append((sr.get("type"), sr.get("manif")))
        for uri in chunk:
            if time.monotonic() > end:
                break
            manif, mtype = pick(manifs.get(uri, []))
            txt = html = None
            if manif:
                time.sleep(cu.PACE_SECONDS)
                txt, html, _reason = fetch_one(manif, mtype)
            txt = clean_text(txt)
            if not txt:
                empty += 1
                continue
            cur.execute("UPDATE economy_items SET body_txt = %s, body_html = %s WHERE id = %s",
                        (txt, clean_text(html), todo[uri]))
            conn.commit()
            filled += 1
    return filled, empty


def connect():
    import psycopg2
    url = os.environ.get("DATABASE_URL")
    if not url:
        from core.config import settings
        url = settings.DATABASE_URL
    return psycopg2.connect(url.replace("postgresql+psycopg2://", "postgresql://"))


def read_only(cur, apply: bool) -> None:
    """A dry run's transactions cannot write (per transaction: the pooler drops session settings)."""
    if not apply:
        cur.execute("SET TRANSACTION READ ONLY")


def rotated(bodies: list[str], week: int) -> list[str]:
    """The same bodies, starting somewhere else each week, so a run that stops at its time budget
    does not leave the same ones unread for ever."""
    start = (week * 13) % len(bodies)
    return bodies[start:] + bodies[:start]


class OutOfTime(Exception):
    """The Cellar budget ran out inside a body. Not a CellarError: union_select must not retry it."""


def within(ask, deadline: float):
    """`ask`, refused from `deadline` on; a real request never waits longer than the time left."""
    def asking(q: str):
        left = deadline - time.monotonic()
        if left <= 0:
            raise OutOfTime
        if ask is cu.post_query:
            return ask(q, timeout=max(5, min(120, int(left))))
        return ask(q)
    return asking


def run(args, *, conn=None, ask=cu.post_query) -> int:
    conn = conn or connect()
    cur = conn.cursor()
    today = datetime.now(timezone.utc).date()
    since = date.fromisoformat(args.since) if args.since else today - timedelta(days=args.days)
    passes = 2 if (today - since).days > 200 else 1
    bodies = args.body or rotated(list(BODIES), today.isocalendar().week)
    started = time.monotonic()
    not_read: list[str] = []
    if args.max_seconds:
        ask = within(ask, started + args.max_seconds)
    read_only(cur, args.apply)
    marks = has_supersede_column(cur)
    conn.rollback()

    totals = {"read": 0, "new": 0, "changed": 0, "superseded": 0, "near_twins": 0}
    failed, unsettled = [], []
    for n_done, body in enumerate(bodies):
        if args.max_seconds and time.monotonic() - started >= args.max_seconds:
            not_read = bodies[n_done:]
            break
        t0 = time.monotonic()
        try:
            found, settled = read_body(body, since, today, ask=ask, passes=passes)
        except OutOfTime:
            not_read = bodies[n_done:]      # this body too: half a read is not written
            break
        except cu.CellarError as exc:
            failed.append(body)
            print(f"[ERROR] {body}: {exc}")
            continue
        if not settled:
            unsettled.append(body)
        read_only(cur, args.apply)
        held = held_rows(cur, body, marks)
        conn.rollback()
        new, changed, superseded, twins = plan(list(found.values()), held)
        for key, n in (("read", len(found)), ("new", len(new)), ("changed", len(changed)),
                       ("superseded", len(superseded)), ("near_twins", len(twins))):
            totals[key] += n
        sample = "; ".join(f"{r['document_date'].date()} {r['title'][:60]}" for r in new[:2])
        print(f"[INFO] {body}: cellar={len(found)} new={len(new)} changed={len(changed)} "
              f"superseded={len(superseded)} near_twins={len(twins)} seconds={time.monotonic() - t0:.0f}" + (f" e.g. {sample}" if sample else ""), flush=True)
        if args.twins:
            for mine, theirs in twins:
                print(f"    [TWIN] {mine[:110]}  ~  {theirs[:110]}")
        if args.apply:
            for r in new:
                cur.execute(_INSERT, r)
            for r in changed:
                cur.execute(_UPDATE, r)
            if marks:
                for ours_id, newer in superseded:
                    cur.execute("UPDATE economy_items SET superseded_by = %s WHERE id = %s "
                                "AND source_kind = 'cellar_pub' AND superseded_by IS NULL", (newer, ours_id))
            conn.commit()

    print(f"[DONE] {'APPLIED' if args.apply else 'DRY RUN'} since {since}: " +
          " ".join(f"{k}={v}" for k, v in totals.items()))
    if not totals["read"]:
        print("[ERROR] Cellar gave no publication for any body: the source or the query is broken")
        return 1
    if args.apply and args.body_limit:
        filled, empty = fill_bodies(cur, conn, args.body_limit, args.body_seconds)
        print(f"[INFO] bodies: filled={filled} without_text={empty}")
    if failed or unsettled or not_read:
        print(f"[SYNC_STATUS] degraded: not read: {', '.join(failed + not_read) or 'none'}; "
              f"unsettled: {', '.join(unsettled) or 'none'}")
    return 0


def main(argv=None, *, conn=None, ask=cu.post_query) -> int:
    ap = argparse.ArgumentParser(description="Publications of EU bodies from Cellar.")
    ap.add_argument("--apply", action="store_true", help="write (default: dry run)")
    ap.add_argument("--body", action="append", choices=sorted(BODIES), help="repeatable; default all")
    ap.add_argument("--since", help="document date from (YYYY-MM-DD); default --days ago")
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--max-seconds", type=float, default=0,
                    help="stop reading Cellar after this many seconds, also inside a body; the rest is reported not read")
    ap.add_argument("--body-seconds", type=float, default=300,
                    help="stop reading PDF text after this many seconds; the rest waits")
    ap.add_argument("--twins", action="store_true", help="list each near-twin held under another title")
    ap.add_argument("--body-limit", type=int, default=100,
                    help="with --apply, read the PDF text of at most this many of our rows without one")
    return run(ap.parse_args(argv), conn=conn, ask=ask)


if __name__ == "__main__":
    sys.exit(main())
