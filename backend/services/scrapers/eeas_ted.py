"""The EEAS's own TED procedures, for /api/v2/eeas/tenders (Victor, 29 Dec 2026, round 3 question).

The notices come from the `tenders` table (the TED ingest is its writer). A notice is listed when the EEAS
is its sole buyer AND the notice identifies it (the organisation identifier "eeas", or the buyer's website
eeas.europa.eu, asked of TED's search API, together with the name), or when the EEAS is one of several buyers:
the item then says with whom. Two weaker matches are listed and say so in their text (Victor, 29 Dec 2026):
a sole-buyer notice of 2019 to 2023 with the name only (the old forms carry no identifier), and a closed
F&T portal procedure with no TED notice under its identifier, which rests on the portal's authority field.
Competition and prior-information notices only; one item a procedure; nothing the EEAS list already carries from its own site or the F&T portal.
"""
from __future__ import annotations

import html
import re
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

import requests
from sqlalchemy import text

from core.database import SessionLocal
from services.funding.agency_status import from_source
from services.scrapers import economy_common
from services.scrapers.economy_common import (Item, SourceBlocked, clean, note_partial_read, note_refused,
                                              raise_if_blocked)

_API = "https://api.ted.europa.eu/v3/notices/search"
_UA = "Brubru/1.0 (+https://brubru.beresol.eu)"
_FIELDS = ["publication-number", "notice-type", "publication-date", "buyer-name",
           "organisation-identifier-buyer", "organisation-internet-address-buyer", "procedure-identifier",
           "deadline-receipt-tender-date-lot", "deadline-receipt-request"]
_NAME = "external action"
# Name-only notices are accepted up to the end of 2023; a later form carries an identifier.
NAME_ONLY_UNTIL = 2024
# A notice with the same title as an item published this close is that item's other copy; further apart it
# is another procedure (the next round of a recurring contract, or a relaunch).
SAME_TITLE_DAYS = 14
_BY_NAME = ("Matched by: the buyer's name on the TED notice only; the notice carries no buyer identifier")
_BY_PORTAL = ("Matched by: the contracting authority the Funding & Tenders portal names; TED has no notice under "
              "this procedure identifier, so a joint purchase cannot be ruled out")
_BY_PORTAL_NAME = ("Matched by: the contracting authority the Funding & Tenders portal names; TED's notices give "
                   "the EEAS's name only, with no buyer identifier")
_NOTICE_URL = "https://ted.europa.eu/en/notice/-/detail/{}"
_ROWS = text("""SELECT publication_number, title, description, publication_date, submission_deadline,
                       contract_folder_id
                  FROM tenders
                 WHERE official_name ILIKE '%External Action%' AND coalesce(source, '') <> 'ft_portal'
                 ORDER BY publication_date, publication_number""")
_HELD = text("""SELECT public_url, body_html, body_txt, title, document_date FROM economy_items
                 WHERE body_code = 'eeas' AND item_type IN ('tender', 'framework')
                   AND coalesce(source_kind, '') <> 'eeas_ted'""")


def read_tables() -> tuple[list[dict], str, list]:
    """(TED rows naming the EEAS, the text of every item the EEAS list holds from elsewhere, those items). The
    session is closed before anything is fetched (B162)."""
    db = SessionLocal()
    try:
        rows = [dict(r) for r in db.execute(_ROWS).mappings()]
        stored = [tuple(r) for r in db.execute(_HELD)]
    finally:
        db.close()
    held = " ".join(f"{r[0]} {r[1] or ''} {r[2] or ''}" for r in stored)
    return rows, held, [SimpleNamespace(title=r[3], document_date=r[4]) for r in stored]


def fetch_notices(numbers: list[str], *, post=requests.post, sleep=time.sleep, fields=_FIELDS) -> dict:
    """{publication number: notice} from TED's search API, 200 a request, one request a second."""
    found: dict = {}
    for start in range(0, len(numbers), 200):
        sleep(1.1)
        r = post(_API, headers={"User-Agent": _UA}, timeout=60, json={
            "query": f"publication-number IN ({' '.join(numbers[start:start + 200])})",
            "fields": fields, "limit": 250, "scope": "ALL"})
        raise_if_blocked("eeas/tender (TED search)", r.status_code)
        r.raise_for_status()
        found.update({n["publication-number"]: n for n in r.json().get("notices", [])})
    return found


def _values(value) -> list:
    if value is None:
        return []
    if isinstance(value, dict):
        return _values(value.get("eng") or next(iter(value.values()), None))
    return value if isinstance(value, list) else [value]


def buyer(notice: dict) -> str:
    """"own" (name and identifier), "name_only", "joint" or "other"."""
    names = _values(notice.get("buyer-name"))
    if not any(_NAME in str(n).lower() for n in names):
        return "other"
    if len(names) > 1:
        return "joint"
    ids = {str(v).strip().lower() for v in _values(notice.get("organisation-identifier-buyer"))}
    hosts = {(urlsplit(str(v)).hostname or "").removeprefix("www.")
             for v in _values(notice.get("organisation-internet-address-buyer"))}
    return "own" if "eeas" in ids or "eeas.europa.eu" in hosts else "name_only"


def _day(value) -> datetime | None:
    first = value if isinstance(value, datetime) else next(iter(_values(value)), None)
    if isinstance(first, datetime):
        return first if first.tzinfo else first.replace(tzinfo=timezone.utc)
    try:
        return datetime.fromisoformat(str(first)[:10]).replace(tzinfo=timezone.utc) if first else None
    except ValueError:
        return None


def _same_title(title: str | None) -> str:
    return " ".join(re.findall(r"\w+", (title or "").lower()))


def select(rows: list[dict], notices: dict, held: str, listed: list[Item] = ()) -> tuple[list[dict], dict]:
    """The rows to serve, newest notice of each procedure, and what was left out."""
    left: dict = {"not_competition": [], "name_only": [], "not_answered": [], "held": [],
                  "same_title": [], "earlier_notice": []}
    titles: dict = {}
    for item in listed:
        titles.setdefault(_same_title(item.title), []).append(_day(item.document_date))
    by_procedure: dict = {}
    for row in rows:
        number = row["publication_number"]
        notice = notices.get(number)
        if notice is None:
            left["not_answered"].append(number)
            continue
        if not str(notice.get("notice-type", "")).startswith(("cn-", "pin")):
            left["not_competition"].append(number)
            continue
        who = buyer(notice)
        published = _day(row["publication_date"])
        by_name = who == "name_only" and published is not None and published.year < NAME_ONLY_UNTIL
        if who not in ("own", "joint") and not by_name:
            left["name_only"].append(number)      # the rows name the EEAS, so "other" is a name TED spells otherwise
            continue
        procedure = str(next(iter(_values(notice.get("procedure-identifier"))), "") or row["contract_folder_id"] or "")
        if (procedure and procedure in held) or re.search(rf"(?<![0-9]){re.escape(number)}(?![0-9])", held):
            left["held"].append(number)
            continue
        # A name-only notice has no identifier a portal procedure could be matched by: the same title
        # within SAME_TITLE_DAYS of an item already listed is the same purchase.
        if by_name and any(d and abs((published - d).days) <= SAME_TITLE_DAYS
                           for d in titles.get(_same_title(row["title"]), [])):
            left["same_title"].append(number)
            continue
        key = procedure or number
        if key in by_procedure:
            left["earlier_notice"].append(by_procedure[key]["publication_number"])
        by_procedure[key] = {**row, "procedure": procedure, "notice": notice, "by_name": by_name,
                             "deadline": row["submission_deadline"] or _day(notice.get("deadline-receipt-tender-date-lot")
                                                             or notice.get("deadline-receipt-request"))}
    return list(by_procedure.values()), left


def _item(row: dict, now: datetime, others: list[str]) -> Item:
    number, url = row["publication_number"], _NOTICE_URL.format(row["publication_number"])
    published, deadline = _day(row["publication_date"]), _day(row["deadline"])
    title = clean(row["title"] or f"TED notice {number}")
    facts = [("Buyer", "European External Action Service (EEAS)"), ("TED notice", number),
             ("Procedure identifier", row["procedure"]),
             ("Published", published.date().isoformat() if published else ""),
             ("Deadline", deadline.date().isoformat() if deadline else "")]
    how = [_BY_NAME] if row.get("by_name") and not others else []
    lines = [f"{k}: {v}" for k, v in facts if v] + ([_joint_line(others)] if others else []) + how + [url]
    description = clean(row["description"] or "")
    body = "\n".join(x for x in [title, description, *lines] if x)
    markup = (f"<h1>{html.escape(title)}</h1>" + (f"<p>{html.escape(description)}</p>" if description else "")
              + "<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in lines) + "</ul>")
    return Item(body_code="eeas", item_type="tender", title=title[:300], public_url=url, body_txt=body,
                body_html=markup, document_date=published, creation_date=now, source_kind="eeas_ted",
                guid=number, extras={"tender_reference": row["procedure"] or None,
                                     "status": None if deadline is None else
                                     ("open" if deadline.date() >= now.date() else "closed"),
                                     "deadline": deadline})


_PORTAL_CLOSED = text("""SELECT tender_reference, title, description, contract_type, published_at, deadline, source_url
                           FROM ft_calls_for_tenders
                          WHERE contracting_authority ILIKE '%External Action%' AND status = 'closed'
                            AND is_test IS NOT TRUE
                          ORDER BY published_at, tender_reference""")
_PAGES = text("""SELECT public_url, body_html, body_txt, tender_reference, source_kind FROM economy_items
                  WHERE body_code = 'eeas' AND item_type IN ('tender', 'framework', 'eoi_call')
                    AND removed_at IS NULL AND coalesce(source_kind, '') <> 'eeas_ted'""")


def fetch_procedures(ids: list[str], *, post=requests.post, sleep=time.sleep) -> dict:
    """{procedure identifier: its notices} from TED, 40 procedures a query, one request a second."""
    found: dict = {}
    for start in range(0, len(ids), 40):
        query = f"procedure-identifier IN ({' '.join(ids[start:start + 40])})"
        page, got = 1, 0
        while True:
            sleep(1.1)
            r = post(_API, headers={"User-Agent": _UA}, timeout=60, json={
                "query": query, "fields": _FIELDS, "limit": 250, "page": page, "scope": "ALL"})
            raise_if_blocked("eeas/tender (TED search)", r.status_code)
            r.raise_for_status()
            answer = r.json()
            notices = answer.get("notices", [])
            for n in notices:
                for key in _values(n.get("procedure-identifier")):
                    found.setdefault(str(key), []).append(n)
            got += len(notices)
            if got >= answer.get("totalNoticeCount", 0):
                break
            if not notices:    # a list cut short could hide the notice that shows a joint purchase
                raise RuntimeError(f"TED answered {got} of {answer['totalNoticeCount']} notices")
            page += 1
    return found


def procedure_buyer(notices: list[dict]) -> str:
    """"joint" when any notice of the procedure has other buyers beside the EEAS, else "own" when one
    identifies the EEAS, else "name_only", "other" or "no_notice"."""
    said = {buyer(n) for n in notices}
    return next((who for who in ("joint", "own", "name_only", "other") if who in said), "no_notice")


def partners(notices: list[dict]) -> list[str]:
    """Who buys with the EEAS: the other names on the procedure's notice that names the most buyers
    (the latest of them), as TED writes them."""
    joint = [n for n in notices if buyer(n) == "joint"]
    if not joint:
        return []
    best = max(joint, key=lambda n: (len(set(map(str, _values(n.get("buyer-name"))))), str(n.get("publication-date", ""))))
    names = (clean(str(x)).replace("\n", " ") for x in _values(best.get("buyer-name")))
    return list(dict.fromkeys(x for x in names if x and _NAME not in x.lower()))


def _joint_line(others: list[str]) -> str:
    return f"Joint procurement: the EEAS buys with {'; '.join(others)}"


def label_open_notices(items: list[Item], *, ask=None) -> int:
    """Say on each open portal notice with whom the EEAS buys, when TED shows other buyers. Returns how
    many were labelled. A TED refusal raises: the notices stay listed as they are."""
    open_ones = {_procedure(i.public_url): i for i in items if str(i.source_kind).endswith("_ft_notice")}
    if not open_ones:
        return 0
    notices = (ask or fetch_procedures)(list(open_ones))
    labelled = 0
    for procedure, item in open_ones.items():
        others = partners(notices.get(procedure, []))
        if not others:
            continue
        line = _joint_line(others)
        item.body_txt = f"{item.body_txt or item.title}\n{line}"
        item.body_html = f"{item.body_html or ''}<p>{html.escape(line)}</p>"
        labelled += 1
    return labelled


def portal_history(own: list[Item]) -> list[Item]:
    """The EEAS's closed procedures the F&T portal table holds and no EEAS page names, one a procedure.
    The portal table names the EEAS alone even for a joint purchase, so each procedure is asked of TED by its
    identifier. It is listed when TED shows the EEAS as a buyer (alone, or with others, whom the item then
    names) or has no notice under that identifier; a notice that does not name the EEAS keeps it out. Nothing is written to `tenders` or to the portal table. A TED refusal raises: that run lists no history (D12)."""
    from services.retention import expired_item

    db = SessionLocal()
    try:
        rows = [dict(r) for r in db.execute(_PORTAL_CLOSED).mappings()]
        held = [tuple(r) for r in db.execute(_PAGES)]
    finally:
        db.close()
    portal = {r[0]: r[3] for r in held if str(r[4] or "").endswith("_ft_notice")}
    pages = " ".join([f"{r[0]} {r[1] or ''} {r[2] or ''}" for r in held if not str(r[4] or "").endswith("_ft_notice")]
                     + [f"{i.public_url} {i.body_html or ''} {i.body_txt or ''}" for i in own
                        if not str(i.source_kind).endswith("_ft_notice")])
    seen = {_procedure(i.public_url) for i in own if str(i.source_kind).endswith("_ft_notice")}
    now = datetime.now(timezone.utc)
    candidates, named = [], 0
    for row in rows:
        reference, url = row["tender_reference"], row["source_url"]
        procedure = re.sub(r"-[A-Z]+$", "", reference)
        published, deadline = _day(row["published_at"]), _day(row["deadline"])
        if not url or procedure in seen or expired_item("tender", published and published.date(), deadline):
            continue
        seen.add(procedure)
        if procedure in pages:
            named += 1
            continue
        candidates.append((procedure, row, portal.get(url) or reference, published, deadline))
    notices = fetch_procedures([c[0] for c in candidates]) if candidates else {}
    # An empty answer for this many procedures is a fault at TED, not 10 procedures with no notice.
    if len(candidates) >= 10 and not notices:
        raise RuntimeError(f"TED answered no notice for any of {len(candidates)} procedures")
    out, joint, left, matched = [], 0, {"other": 0}, {"no_notice": 0, "name_only": 0}
    for procedure, row, reference, published, deadline in candidates:
        who = procedure_buyer(notices.get(procedure, []))
        if who == "other":
            left[who] += 1
            continue
        others = partners(notices.get(procedure, []))
        joint += bool(others)
        how = {"no_notice": _BY_PORTAL, "name_only": _BY_PORTAL_NAME}.get(who)
        if how:
            matched[who] += 1
        out.append(_portal_item(row, reference, published, deadline, now, others, how))
    print(f"[INFO] eeas/tender from the F&T portal table: {len(rows)} closed, {len(out)} listed "
          f"({joint} joint), "
          f"{named} already named by an EEAS page; matched by the portal's authority field: "
          f"{matched['no_notice']} with no TED notice, {matched['name_only']} with the name only on TED; left out: "
          + ", ".join(f"{k} {v}" for k, v in left.items()), flush=True)
    return out


def _procedure(url: str) -> str:
    return re.sub(r"-[A-Z]+$", "", (url or "").rstrip("/").rsplit("/", 1)[-1])


def _portal_item(row: dict, reference: str, published, deadline, now: datetime, others: list[str],
                 how: str | None = None) -> Item:
    url, title = row["source_url"], clean(row["title"] or f"Procedure {reference}")
    description = clean(row["description"] or "")
    facts = [("Buyer", "European External Action Service (EEAS)"), ("Reference", reference),
             ("Contract type", row["contract_type"] or ""),
             ("Published", published.date().isoformat() if published else ""),
             ("Deadline", deadline.date().isoformat() if deadline else ""), ("Status", "closed")]
    lines = ([f"{k}: {v}" for k, v in facts if v] + ([_joint_line(others)] if others else [])
             + ([how] if how else []) + [url])
    return Item(body_code="eeas", item_type="tender", title=title[:300], public_url=url,
                body_txt="\n".join(x for x in [title, description, *lines] if x),
                body_html=f"<h1>{html.escape(title)}</h1>"
                          + (f"<p>{html.escape(description)}</p>" if description else "")
                          + "<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in lines) + "</ul>",
                summary=clean(f"{reference} · closed" + (" · joint procurement" if others else "")), document_date=published, creation_date=now,
                source_kind="eeas_ft_notice", guid=row["tender_reference"],
                extras={"tender_reference": reference, "status": "closed", "deadline": deadline})


_NAMED_FIELDS = [*_FIELDS, "notice-title", "description-proc", "contract-nature"]


def _subjects(title: str | None) -> set:
    """A title as it is and without TED's "Country-City: " prefix, for matching only."""
    return {_same_title(title), _same_title(re.sub(r"^[^:]{2,80}-[^:]{2,80}:\s+", "", title or ""))} - {""}


def _text(value) -> str:
    return clean(" ".join(str(v) for v in _values(value))) or ""


def named_items(numbers: list[str], stored: list[tuple], *, fetch=None) -> tuple[list[Item], dict]:
    """The name-only notices TED holds and the list does not, asked of TED by number. `stored` is
    (title, document date, address and text) of every EEAS tender row. Only what TED gives is written:
    what it does not give stays empty. The status follows TED's deadline, by the rule of the EEAS's own
    pages. Left out: a notice a row already names, and one with the same title as a row, or as a later
    notice here, published within SAME_TITLE_DAYS."""
    notices = (fetch or fetch_notices)(numbers, fields=_NAMED_FIELDS)
    held = " ".join(r[2] for r in stored)
    titles = [(_subjects(t), _day(d), t) for t, d, _ in stored]
    left: dict = {"not_answered": [n for n in numbers if n not in notices], "not_name_only": [],
                  "no_title": [], "held": [], "same_title": []}
    now, out = datetime.now(timezone.utc), []
    for number, n in sorted(notices.items(), key=lambda kv: (str(kv[1].get("publication-date", "")), kv[0]),
                            reverse=True):
        published = _day(n.get("publication-date"))
        if (buyer(n) != "name_only" or not str(n.get("notice-type", "")).startswith(("cn-", "pin"))
                or published is None or published.year >= NAME_ONLY_UNTIL):
            left["not_name_only"].append(number)
            continue
        title = _text(next(iter(_values(n.get("notice-title"))), None))
        if not title:
            left["no_title"].append(number)
            continue
        if re.search(rf"(?<![0-9]){re.escape(number)}(?![0-9])", held):
            left["held"].append(number)
            continue
        subjects = _subjects(title)
        twin = next((t for s, d, t in titles if d and s & subjects and abs((published - d).days) <= SAME_TITLE_DAYS), None)
        if twin is not None:
            left["same_title"].append((number, title, twin))
            continue
        titles.append((subjects, published, title))
        out.append(_named_item(number, n, title, published, now))
    return out, left


def _named_item(number: str, n: dict, title: str, published: datetime, now: datetime) -> Item:
    url = _NOTICE_URL.format(number)
    said = next(iter(_values(n.get("deadline-receipt-tender-date-lot")
                             or n.get("deadline-receipt-request"))), None)
    try:
        deadline = datetime.fromisoformat(str(said)) if said else None
    except ValueError:
        deadline = None
    if deadline is not None and deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    procedure = str(next(iter(_values(n.get("procedure-identifier"))), "") or "")
    nature = ", ".join(dict.fromkeys(str(v) for v in _values(n.get("contract-nature"))))
    facts = [("Buyer", _text(next(iter(_values(n.get("buyer-name"))), None))), ("TED notice", number),
             ("Procedure identifier", procedure), ("Contract type", nature),
             ("Published", published.date().isoformat()), ("Deadline", str(said) if deadline else "")]
    description = _text(n.get("description-proc"))
    lines = [f"{k}: {v}" for k, v in facts if v] + [_BY_NAME, url]
    return Item(body_code="eeas", item_type="tender", title=title[:300], public_url=url,
                body_txt="\n".join(x for x in [title, description, *lines] if x),
                body_html=f"<h1>{html.escape(title)}</h1>"
                          + (f"<p>{html.escape(description)}</p>" if description else "")
                          + "<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in lines) + "</ul>",
                document_date=published, creation_date=now, source_kind="eeas_ted", guid=number,
                extras={"tender_reference": procedure or None,
                        "status": from_source(None, deadline, now.date()), "deadline": deadline})


def ted_tenders(own: list[Item]) -> tuple[list[Item], dict]:
    """Items for the EEAS's own TED procedures that `own` (this run's items) and the list do not carry."""
    rows, held, stored = read_tables()
    held += " " + " ".join(f"{i.public_url} {i.body_html or ''} {i.body_txt or ''}" for i in own)
    notices = fetch_notices([r["publication_number"] for r in rows]) if rows else {}
    chosen, left = select(rows, notices, held, [*own, *stored])
    # The same rule as the history: a later notice of the procedure (an award) may be the one naming partners.
    ids = [r["procedure"] for r in chosen if r["procedure"]]
    try:
        all_notices = fetch_procedures(ids) if ids else {}
    except SourceBlocked as exc:
        note_refused(f"EEAS: TED refused, its notices listed without their procedures' joint buyers ({exc})")
        all_notices = {}
    except Exception as exc:  # noqa: BLE001 -- the items are still listed, labelled from the notice in hand
        note_partial_read(f"EEAS: TED notices listed without their procedures' joint buyers "
                          f"({type(exc).__name__}: {exc})"[:300])
        all_notices = {}
    others = [partners(all_notices.get(r["procedure"], []) + [r["notice"]]) for r in chosen]
    now = datetime.now(timezone.utc)
    print("[INFO] eeas/tender from TED: " + f"{len(rows)} notices name the EEAS, {len(chosen)} added "
          f"({sum(map(bool, others))} joint, {sum(r['by_name'] for r in chosen)} on the name only); left out: "
          + ", ".join(f"{k} {len(v)}" for k, v in left.items()), flush=True)
    if left["name_only"]:
        print(f"[INFO] matched by name only, not added: {' '.join(left['name_only'])}", flush=True)
    if left["same_title"]:      # to be opened on TED before a load: the title is all that matched them
        print(f"[INFO] same title as a listed item, not added: {' '.join(left['same_title'])}", flush=True)
    return [_item(r, now, o) for r, o in zip(chosen, others)], left
