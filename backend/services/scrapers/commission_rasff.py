"""
RASFF - Rapid Alert System for Food and Feed - the database behind
/api/v2/commission/rasff.

Cross-border food, feed and food-contact-material safety notifications between
EU/EEA members. Public JSON behind the RASFF Window SPA (needs the
X-Requested-With AJAX header):
  POST /rasff-window/backend/public/notification/search/consolidated/en/
       body {"parameters":{"pageNumber":N,"itemsPerPage":100}}

One row per notification: reference, subject, notifying country, product
category/type, classification (alert / border rejection / information), risk
decision and origin countries. ~31,000 notifications. Row IS the content.

Notifications validated in the last DETAIL_DAYS are also read one by one (27 Dec 2026):
GET .../notification/view/id/{id}/en/ adds the hazards, measures, distribution and the date of the
last update. The list's shorter text never replaces that longer one (sync_economy's upsert), so an
older notification keeps what was read while it was recent. Contact persons and organisations
under additionalInformations are not read into Brubru.
"""
from __future__ import annotations

import html
import time
from datetime import datetime, timedelta, timezone

import requests

from services.scrapers.economy_common import Item, clean

_BASE = ("https://webgate.ec.europa.eu/rasff-window/backend/public/notification"
         "/search/consolidated/en/")
_SCREEN = "https://webgate.ec.europa.eu/rasff-window/screen/notification/"
_VIEW = "https://webgate.ec.europa.eu/rasff-window/backend/public/notification/view/id/{id}/en/"
DETAIL_DAYS = 45
DETAIL_MAX = 500                # about 480 notifications are validated in a month
DETAIL_SECONDS = 900            # the list takes about five minutes of the job's thirty
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")
_HEADERS = {
    "User-Agent": _UA, "Accept": "application/json", "Content-Type": "application/json",
    "X-Requested-With": "XMLHttpRequest",
    "Referer": "https://webgate.ec.europa.eu/rasff-window/screen/search",
}


def _desc(o) -> str:
    if isinstance(o, dict):
        return clean(o.get("description") or o.get("organizationName") or "")
    return ""


def _country(o) -> str:
    if isinstance(o, dict):
        return clean(o.get("organizationName") or o.get("isoCode") or "")
    return ""


def _date(s: str):
    for fmt in ("%d-%m-%Y %H:%M:%S", "%d-%m-%Y"):
        try:
            return datetime.strptime((s or "").strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def detail_lines(d: dict) -> list[str]:
    """What the notification's own record adds to the list entry."""
    product, out = d.get("product") or {}, []
    for label, value in (("Last updated", str(d.get("lastUpdate") or "")[:10]),
                         ("Product", clean(product.get("description") or "")),
                         ("Notification basis", _desc(d.get("notificationBasis"))),
                         ("Distribution status", _desc(d.get("distributionStatus") or product.get("distributionStatus")))):
        if value:
            out.append(f"{label}: {value}")
    for f in product.get("findings") or d.get("findings") or []:
        words = " ".join(x for x in (clean(f.get("name") or ""), clean(f.get("outcome") or "")) if x)
        limit = clean(f.get("maxPermittedLvl") or "")
        if words:
            out.append(f"Hazard: {words}" + (f" (maximum permitted {limit})" if limit else ""))
    for m in product.get("measures") or d.get("measures") or []:
        action = _desc(m.get("actionTaken"))
        if action:
            who = _country(m.get("takenBy"))
            out.append(f"Measure{f' by {who}' if who else ''}: {action}")
    return out


def _detail(nid: str) -> dict | None:
    try:
        r = requests.get(_VIEW.format(id=nid), headers=_HEADERS, timeout=60)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError):
        return None


def ingest_rasff(*, fetch_bodies: bool = True, detail_days: int = DETAIL_DAYS, **_) -> list[Item]:
    now = datetime.now(timezone.utc)
    items: list[Item] = []
    seen: set[str] = set()
    page, size = 1, 100
    while True:
        body = '{"parameters":{"pageNumber":%d,"itemsPerPage":%d}}' % (page, size)
        r = requests.post(_BASE, headers=_HEADERS, data=body, timeout=60)
        r.raise_for_status()
        d = r.json()
        notifs = d.get("notifications") or []
        for n in notifs:
            nid = str(n.get("notifId") or "").strip()
            if not nid or nid in seen:
                continue
            seen.add(nid)
            ref = clean(n.get("reference") or "")
            subject = clean(n.get("subject") or "")
            notifying = _country(n.get("notifyingCountry"))
            origins = ", ".join(_country(c) for c in (n.get("originCountries") or []) if _country(c))
            pcat = _desc(n.get("productCategory"))
            ptype = _desc(n.get("productType"))
            clazz = _desc(n.get("notificationClassification"))
            risk = _desc(n.get("riskDecision"))
            doc_dt = _date(n.get("ecValidationDate"))
            title = clean(f"{ref} - {subject}") if ref and subject else (subject or f"RASFF {nid}")
            lines = [
                f"Reference: {ref}" if ref else "",
                f"Subject: {subject}" if subject else "",
                f"Classification: {clazz}" if clazz else "",
                f"Risk decision: {risk}" if risk else "",
                f"Product category: {pcat}" if pcat else "",
                f"Product type: {ptype}" if ptype else "",
                f"Notifying country: {notifying}" if notifying else "",
                f"Origin: {origins}" if origins else "",
            ]
            lines = [l for l in lines if l]
            items.append(Item(
                body_code="commission", item_type="rasff_notification", title=title[:120],
                public_url=_SCREEN + nid,
                summary=clean(" | ".join(x for x in [ref, clazz, risk, pcat] if x)),
                body_txt=clean("\n".join(lines)),
                body_html=clean("<ul>" + "".join(f"<li>{l}</li>" for l in lines) + "</ul>"),
                document_date=doc_dt, creation_date=now, source_kind="rasff", guid=nid))
        total_pages = d.get("totalPages", 1)
        if not notifs or page >= total_pages:
            break
        page += 1
        time.sleep(0.4)  # the RASFF host rate-limits rapid sequential paging
    _add_details(items, now - timedelta(days=detail_days))
    return items


def _already_read(since: datetime) -> set[str]:
    """Addresses of the recent notifications whose stored text already holds their own record.
    Empty when the table cannot be read: the order is then newest first, as without it."""
    from sqlalchemy import text

    from core.database import SessionLocal
    try:
        with SessionLocal() as db:
            return set(db.execute(text(
                "SELECT public_url FROM economy_items WHERE body_code = 'commission' "
                "AND item_type = 'rasff_notification' AND document_date >= :since "
                "AND (body_txt LIKE '%Last updated: %' OR body_txt LIKE '%Notification basis: %')"),
                {"since": since - timedelta(days=1)}).scalars())
    except Exception as exc:  # noqa: BLE001 - an ordering aid, never a reason to lose the run
        print(f"[INFO] RASFF: stored notifications not read ({type(exc).__name__}); newest first")
        return set()


def _add_details(items: list[Item], since: datetime) -> None:
    """Read the own record of the recent notifications within the job's budget: those never read
    first, then the newest again (for updates). Newest-only left the rest to age out unread."""
    recent = sorted((i for i in items if i.document_date and i.document_date >= since),
                    key=lambda i: i.document_date, reverse=True)
    done = _already_read(since) if recent else set()
    unread = sum(i.public_url not in done for i in recent)
    recent.sort(key=lambda i: i.public_url in done)          # stable: newest first within each group
    deadline, read, failed = time.monotonic() + DETAIL_SECONDS, 0, 0
    for item in recent[:DETAIL_MAX]:
        if time.monotonic() > deadline:
            break
        record = _detail(item.guid)
        time.sleep(1.0)
        lines = detail_lines(record) if record else []
        if not lines:
            failed += 1
            continue
        read += 1
        item.body_txt = "\n".join([item.body_txt] + lines)
        item.body_html = "<ul>" + "".join(f"<li>{html.escape(l)}</li>" for l in item.body_txt.split("\n")) + "</ul>"
    print(f"[INFO] RASFF: {len(recent):,} notifications since {since.date()}, {read:,} read in full, {failed:,} not read; "
          f"{unread:,} had no record stored before this run")
