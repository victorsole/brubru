"""
EMA — European Medicines Agency (api_health.md). /api/v2/ema.

EMA runs the EU OpenEuropa / BCL Drupal distribution (ema.europa.eu). News and events are read from EMA's own JSON data files (see below); the website
listings are no longer read.

EMA's /news-and-events/publications page renders its list client-side (EAMS) with
no server-side items, so only news + events are surfaced. No LLM is used.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import requests

from services.retention import FLOOR
from services.scrapers.economy_common import (
    Item, _TIMEOUT, _UA, clean, norm_url, http_get, fetch_detail, parse_listing_date,
    note_partial_read, raise_if_blocked, snapshot_topics,
)

_BASE = "https://www.ema.europa.eu"
_NEWS_SLUG = re.compile(r"^/en/news/[a-z0-9]")

# Curated about-us, scientific-committee and human-regulatory landing pages,
# snapshotted as topics.
_TOPIC_PATHS = [
    "/en/about-us/who-we-are",
    "/en/about-us/what-we-do",
    "/en/about-us/how-we-work",
    "/en/about-us/how-we-work/european-medicines-regulatory-network",
    "/en/about-us/what-we-do/crisis-preparedness-management",
    "/en/about-us/history-ema",
    "/en/about-us/support-smes",
    "/en/about-us/annual-reports-work-programmes",
    "/en/from-lab-to-patient-timeline",
    "/en/committees/how-committees-work",
    "/en/committees/committee-medicinal-products-human-use-chmp",
    "/en/committees/pharmacovigilance-risk-assessment-committee-prac",
    "/en/committees/committee-advanced-therapies-cat",
    "/en/committees/committee-orphan-medicinal-products-comp",
    "/en/committees/committee-herbal-medicinal-products-hmpc",
    "/en/committees/committee-veterinary-medicinal-products-cvmp",
    "/en/committees/paediatric-committee-pdco",
    "/en/human-regulatory-overview",
    "/en/human-regulatory-overview/advanced-therapy-medicinal-products-overview",
]


def ingest_ema_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return snapshot_topics("ema", _BASE, _TOPIC_PATHS, fetch_bodies=fetch_bodies)
# --- news and events (EMA's own data files) ---------------------------------
# Until 28 Dec 2026 both were read from the website listing, where "?page=N" often came back as
# page 1: 152 of 197 upcoming events and every news item older than a few weeks were missing.
# EMA publishes the full list of each as JSON (about-us/about-website/download-website-data).
_DATA = f"{_BASE}/en/documents/report/{{}}-json-report_en.json"
# Item pages read in one run, per feed. The rest keep no body and are read on the next runs.
_PAGES_PER_RUN = 80
_PAGE_SECONDS = 150
_DAY_IN_RANGE = re.compile(r"\b([A-Z][a-z]{2}) (\d{1,2})\b(?: (\d{4}))?")


def _event_day(text: str) -> datetime | None:
    """First day of "Mon, Dec 14 - Thu, Dec 17 2026, 9am" (the year may only follow the last day)."""
    days = []
    for month, day, year in _DAY_IN_RANGE.findall(text or ""):
        try:
            days.append((datetime.strptime(month, "%b").month, int(day), int(year) if year else None))
        except ValueError:
            continue
    years = [(i, y) for i, (_, _, y) in enumerate(days) if y]
    if not days or not years:
        return None
    month, day, year = days[0]
    if year is None:
        later, year = years[0]
        if month > days[later][0]:      # "Dec 30 - Jan 2 2027"
            year -= 1
    try:
        return datetime(year, month, day, tzinfo=timezone.utc)
    except ValueError:
        return None


def _data_rows(name: str, scope: str) -> list[dict]:
    r = requests.get(_DATA.format(name), headers={"User-Agent": _UA}, timeout=_TIMEOUT)
    raise_if_blocked(scope, r.status_code)
    r.raise_for_status()
    rows = r.json()["data"]
    if not rows:
        raise RuntimeError(f"{scope}: EMA's data file is empty")
    return rows


def _read_pages(items: list[Item], scope: str) -> None:
    """Fill bodies, newest first, within a page and time allowance."""
    started, pages, failed = time.monotonic(), 0, 0
    for it in sorted(items, key=lambda x: x.document_date, reverse=True):
        if pages >= _PAGES_PER_RUN or time.monotonic() - started > _PAGE_SECONDS:
            break
        body_txt, body_html, kind = fetch_detail(it.public_url)
        if kind == "known":
            continue
        pages += 1
        it.body_txt, it.body_html = body_txt, body_html
        if kind == "pdf":
            it.source_kind = "pdf"
        if kind == "unreachable":
            failed += 1
            if failed >= 5:             # EMA answers 429 to bursts: stop, the next run goes on
                note_partial_read(f"{scope}: item pages stopped after {failed} unanswered")
                break
        time.sleep(1.0)


def _feed(item_type: str, name: str, url_key: str, day, summary, fetch_bodies: bool) -> list[Item]:
    scope = f"ema/{item_type}"
    now = datetime.now(timezone.utc)
    floor = datetime.fromisoformat(FLOOR).replace(tzinfo=timezone.utc)
    items: dict[str, Item] = {}
    unread = 0
    for row in _data_rows(name, scope):
        url, title = norm_url((row.get(url_key) or "").strip()), clean((row.get("title") or "").strip())
        when = day(row)
        if not url or not title or when is None:
            unread += 1
            continue
        if when < floor:
            continue
        items[url] = Item(body_code="ema", item_type=item_type, title=title, public_url=url,
                          summary=clean(summary(row)) or None, document_date=when,
                          creation_date=now, source_kind="html", guid=url)
    if unread:
        note_partial_read(f"{scope}: {unread} row(s) of the data file without address, title or date")
    if not items:
        raise RuntimeError(f"{scope}: no dated item since {FLOOR} in EMA's data file")
    out = list(items.values())
    if fetch_bodies:
        _read_pages(out, scope)
    return out


def ingest_ema_news(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _feed("news", "news", "news_url",
                 lambda r: parse_listing_date(r.get("first_published_date") or ""),
                 lambda r: r.get("news_summary") or "", fetch_bodies)


def ingest_ema_events(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return _feed("event", "events", "event_url",
                 lambda r: _event_day(r.get("date_start_end_dates")),
                 lambda r: " | ".join(x for x in (r.get("date_start_end_dates"), r.get("location")) if x),
                 fetch_bodies)


# --- medicines / EPARs (structured dataset) --------------------------------
# EMA's published assessment reports (EPARs) are not exposed as a clean listing
# on the website, but the full register is downloadable as an .xlsx. Each row is
# one medicine (name, EMA product number, status, INN, therapeutic area, key
# dates, EPAR URL) — the row IS the content, so no per-medicine HTTP fetch.
_MEDICINES_XLSX = f"{_BASE}/en/documents/report/medicines-output-medicines-report_en.xlsx"
_MED_FIELDS = [  # (column header substring, label) — rendered into the body
    ("Category", "Category"), ("EMA product number", "EMA product number"),
    ("Medicine status", "Status"), ("International non-proprietary name", "INN"),
    ("Active substance", "Active substance"), ("Therapeutic area", "Therapeutic area"),
    ("Therapeutic indication", "Therapeutic indication"),
    ("Marketing authorisation developer", "Marketing-authorisation holder"),
    ("ATC code", "ATC code"), ("Orphan medicine", "Orphan"),
    ("European Commission decision date", "EC decision date"),
    ("Marketing authorisation date", "Marketing-authorisation date"),
    ("First published date", "First published"), ("Last updated date", "Last updated"),
]


def _ema_date(val) -> datetime | None:
    from datetime import date as _date
    if isinstance(val, datetime):
        return val.replace(tzinfo=timezone.utc)
    if isinstance(val, _date):
        return datetime(val.year, val.month, val.day, tzinfo=timezone.utc)
    return parse_listing_date(str(val)) if val else None


def ingest_ema_medicines(*, fetch_bodies: bool = True, **_) -> list[Item]:
    import io
    from openpyxl import load_workbook
    r = http_get(_MEDICINES_XLSX)
    if r is None:
        return []
    wb = load_workbook(io.BytesIO(r.content), read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    # locate the header row (the one containing "Name of medicine")
    hdr_idx = next((i for i, row in enumerate(rows)
                    if any(isinstance(c, str) and "Name of medicine" in c for c in row)), None)
    if hdr_idx is None:
        return []
    header = [str(c).replace("\n", " ").strip() if c is not None else "" for c in rows[hdr_idx]]

    def col(substr):
        return next((i for i, h in enumerate(header) if substr.lower() in h.lower()), None)

    i_name, i_url = col("Name of medicine"), col("Medicine URL")
    i_pub, i_upd = col("First published date"), col("Last updated date")
    field_cols = [(label, col(sub)) for sub, label in _MED_FIELDS]
    now = datetime.now(timezone.utc)
    items: list[Item] = []
    seen: set[str] = set()
    for row in rows[hdr_idx + 1:]:
        if i_name is None or i_name >= len(row) or not row[i_name]:
            continue
        name = clean(str(row[i_name]).strip())
        url = (str(row[i_url]).strip() if i_url is not None and row[i_url] else None)
        guid = url or name
        if not name or guid in seen:
            continue
        seen.add(guid)
        doc_dt = _ema_date(row[i_pub]) if (i_pub is not None and i_pub < len(row)) else None
        if doc_dt is None and i_upd is not None and i_upd < len(row):
            doc_dt = _ema_date(row[i_upd])
        lines = []
        for label, ci in field_cols:
            if ci is not None and ci < len(row) and row[ci] not in (None, ""):
                lines.append(f"{label}: {str(row[ci]).strip()}")
        body_txt = clean("\n".join(lines)) or None
        body_html = clean("<ul>" + "".join(f"<li>{l}</li>" for l in lines) + "</ul>") if lines else None
        summary = clean(" | ".join(lines[:4])) if lines else None
        items.append(Item(
            body_code="ema", item_type="medicine", title=name,
            public_url=norm_url(url) if url else f"{_BASE}/en/medicines",
            summary=summary, body_txt=body_txt, body_html=body_html,
            document_date=doc_dt, creation_date=now, source_kind="dataset", guid=guid,
        ))
    return items


# --- EMA register datasets (downloadable .xlsx) -----------------------------
# Each of EMA's medicine-output registers is published as an .xlsx; one row per
# entity. Same ingestion as medicines (the row IS the content). Each becomes a
# resource under /api/v2/ema/<slug>.
_DOC = f"{_BASE}/en/documents/report/"
EMA_DATASETS = [
    {"item_type": "shortage", "slug": "shortages", "noun": "shortages",
     "file": "medicines-output-shortages-report_en.xlsx",
     "title_cols": ["Medicine affected", "Active substance"], "url_cols": ["Shortage URL"],
     "date_cols": ["First published date", "Start of shortage date"],
     "extra": "Medicine shortages reported to EMA — affected medicine, status and key dates."},
    {"item_type": "referral", "slug": "referrals", "noun": "referral procedures",
     "file": "medicines-output-referrals-report_en.xlsx",
     "title_cols": ["Referral name"], "url_cols": ["Referral URL"],
     "date_cols": ["First published date", "Procedure start date"],
     "extra": "EU referral procedures (safety/scientific reviews) handled by EMA committees."},
    {"item_type": "orphan_designation", "slug": "orphan-designations", "noun": "orphan designations",
     "file": "medicines-output-orphan_designations-report_en.xlsx",
     "title_cols": ["Medicine name", "Active substance"], "url_cols": ["Orphan designation URL"],
     "date_cols": ["First published date", "Date of designation"],
     "extra": "Orphan-medicine designations — active substance, intended use, status and dates."},
    {"item_type": "post_authorisation", "slug": "post-authorisation", "noun": "post-authorisation procedures",
     "file": "medicines-output-post_authorisation-report_en.xlsx",
     "title_cols": ["Name of medicine", "Active substance"],
     "url_cols": ["Medicine post-authorisation procedure URL"],
     "date_cols": ["First published date", "Post-authorisation opinion date"],
     "extra": "Post-authorisation procedures affecting authorised medicines."},
    {"item_type": "paediatric_plan", "slug": "paediatric-investigation-plans", "noun": "paediatric investigation plans",
     "file": "medicines-output-paediatric_investigation_plans-report_en.xlsx",
     "title_cols": ["Invented name", "Active substance"], "url_cols": ["PIP URL"],
     "date_cols": ["First published date", "Decision date"],
     "extra": "Paediatric investigation plans (PIPs) agreed by the EMA Paediatric Committee."},
    {"item_type": "psusa", "slug": "psusa", "noun": "PSUSA assessments",
     "file": "medicines-output-periodic_safety_update_report_single_assessments-report_en.xlsx",
     "title_cols": ["Active substances in scope", "Active substance"], "url_cols": ["PSUSA URL"],
     "date_cols": ["First published date"],
     "extra": "Periodic safety update single assessments (PSUSA) — active substance and outcome."},
    {"item_type": "herbal", "slug": "herbal-medicines", "noun": "herbal medicines",
     "file": "medicines-output-herbal_medicines-report_en.xlsx",
     "title_cols": ["Botanical name", "Latin name", "Combination", "Active substance"],
     "url_cols": ["Herbal medicine URL"],
     "date_cols": ["First published date", "Date added to the inventory"],
     "extra": "Herbal medicinal substances assessed by the EMA HMPC."},
    {"item_type": "mrl", "slug": "maximum-residue-limits", "noun": "maximum residue limits",
     "file": "medicines-output-maximum_residue_limits-report_en.xlsx",
     "title_cols": ["Title", "Active substance"], "url_cols": ["URL"],
     "date_cols": ["First published date", "Date of Commission implementing decision"],
     "extra": "Maximum residue limits (MRLs) for veterinary substances in food."},
    {"item_type": "dhpc", "slug": "dhpc", "noun": "direct healthcare professional communications",
     "file": "medicines-output-dhpc-report_en.xlsx",
     "title_cols": ["Name of medicine"], "url_cols": ["DHPC URL"],
     "date_cols": ["First published date", "Dissemination date"],
     "extra": "Direct healthcare professional communications (DHPCs) — urgent safety information."},
    {"item_type": "opinion_outside_eu", "slug": "opinions-outside-eu", "noun": "opinions for use outside the EU",
     "file": "medicines-output-opinions_outside_eu-report_en.xlsx",
     "title_cols": ["Medicine name", "EMA opinion number", "Active substance"],
     "url_cols": ["Opinion on medicines for use outside EU URL"],
     "date_cols": ["First published date", "Date of opinion"],
     "extra": "Scientific opinions on medicines intended for markets outside the EU (Article 58)."},
]


def make_ema_dataset_ingestor(cfg):
    from services.scrapers.economy_common import ingest_xlsx_dataset

    def _ingest(*, fetch_bodies: bool = True, **_):
        src = _DOC + cfg["file"]
        return ingest_xlsx_dataset(src, "ema", cfg["item_type"],
                                   title_cols=cfg["title_cols"], url_cols=cfg["url_cols"],
                                   date_cols=cfg["date_cols"], record_url=src)
    _ingest.__name__ = f"ingest_ema_{cfg['item_type']}"
    return _ingest


EMA_DATASET_INGESTORS = {cfg["item_type"]: make_ema_dataset_ingestor(cfg) for cfg in EMA_DATASETS}
