"""The one way an OEIL procedure becomes a legislative carriage (B208, 29 Dec 2026).

The stand-in job (scripts/sync_oeil_carriages_from_procedures) and "track by OEIL
reference" (api/legislative_train) both build their row here, so the same procedure page
gives the same title, status and shape whichever path reached it first.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from types import SimpleNamespace
from typing import Optional

import httpx
from sqlalchemy import text

from models.legislative_train import CarriageSourceEnum, CarriageStatusEnum, LegislativeCarriage
from services.scrapers.oeil_body_scraper import parse_body
from services.scrapers.oeil_probe import classify_response, parse_procedure, parse_ref
from services.scrapers.oeil_procedure_parser import infer_carriage_status
from services.scrapers.oeil_sync_service import PROCEDURE_TYPE_TO_TEXT_TYPE
from services.scrapers.user_agent import BOT_UA
from services.tracking.policy_area_classifier import classify

PAGE_URL = "https://oeil.europarl.europa.eu/oeil/en/procedure-file?reference="
# The page's own section headings: what the parser would read as a title if there were none.
_SECTIONS = {"Basic information", "Key players", "Key events", "Technical information", "Documentation gateway"}
_PLACEHOLDER = re.compile(r"^\s*procedure( file)?\s*:?\s*\d{4}/", re.I)


class NotOnOeil(LookupError):
    """OEIL says there is no such procedure."""


class PageUnread(RuntimeError):
    """OEIL did not give a readable page for this procedure (wall, error, no title)."""


def file_id_for(reference: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[/()]", "-", reference.lower())).strip("-")


def is_placeholder_title(title: Optional[str]) -> bool:
    return not (title or "").strip() or bool(_PLACEHOLDER.match(title))


def carriage_from(row, now: datetime) -> LegislativeCarriage:
    events = [{"date": e.get("date"), "event_type": e.get("event"), "description": e.get("reference") or None}
              for e in (row.key_events or [])]
    status = infer_carriage_status(
        [e["event_type"] for e in events], row.oeil_status, procedure_ref=row.procedure_ref) or "tabled"
    if "lapsed or withdrawn" in (row.oeil_status or "").lower():
        status = "withdrawn"
    return LegislativeCarriage(
        id=uuid.uuid4(), file_id=file_id_for(row.procedure_ref), title=row.title,
        current_status=CarriageStatusEnum(status), text_type=PROCEDURE_TYPE_TO_TEXT_TYPE[row.procedure_type],
        oeil_procedure_ref=row.procedure_ref, source=CarriageSourceEnum.OEIL_DIRECT,
        url=row.public_url, oeil_text_body=row.body_txt, oeil_html_body=row.body_html,
        oeil_key_events=events, oeil_body_fetched_at=now.replace(tzinfo=None),
        scraped_at=now, first_seen=now, last_updated=now,
        policy_areas=classify(row.title or "", "", committee=None),
    )


def stored_row(db, ref: str):
    """The page the OEIL feed sync already holds, or None."""
    row = db.execute(text(
        "SELECT procedure_ref, procedure_type, title, oeil_status, key_events, public_url, "
        "body_txt, body_html FROM oeil_procedures WHERE procedure_ref = :ref AND served"
    ), {"ref": ref}).first()
    if row is None or is_placeholder_title(row.title):
        return None
    if isinstance(row.key_events, str):
        return SimpleNamespace(**{**row._mapping, "key_events": json.loads(row.key_events)})
    return row


def row_from_page(ref: str, html: str):
    """A page as the columns oeil_procedures would hold for it."""
    parsed = parse_ref(ref)
    record = parse_procedure(html)
    if not parsed or record.get("ref") != ref or is_placeholder_title(record.get("title")) \
            or record["title"] in _SECTIONS:
        raise PageUnread(f"{ref}: the page does not name this procedure and its title")
    body = parse_body(html)
    return SimpleNamespace(
        procedure_ref=ref, procedure_type=parsed[2], title=record["title"],
        oeil_status=record.get("status"), key_events=record.get("key_events") or [],
        public_url=PAGE_URL + ref,
        body_txt=(body.text_body or None) if body else None,
        body_html=(body.html_body or None) if body else None,
    )


def fetch_row(ref: str, client: Optional[httpx.Client] = None):
    """One honest request for the page; a wall is never retried or worked around."""
    own = client is None
    client = client or httpx.Client(headers={"User-Agent": BOT_UA}, timeout=30, follow_redirects=True)
    try:
        response = client.get(PAGE_URL + ref)
    except httpx.HTTPError as exc:
        raise PageUnread(f"{ref}: {type(exc).__name__}") from exc
    finally:
        if own:
            client.close()
    kind = classify_response(response.status_code, response.text)
    if kind == "miss":
        raise NotOnOeil(ref)
    if kind != "hit":
        raise PageUnread(f"{ref}: HTTP {response.status_code}")
    return row_from_page(ref, response.text)
