"""ESMA — European Securities and Markets Authority — /api/v2/eu-financial-institutions/esma/{news,publications}.

ESMA's site is a Drupal 10 mid-migration: the news + consultations listings are
server-rendered and dated, but the "key dates" agenda is a custom FullCalendar
widget with no clean data source, so ESMA exposes news + publications only.
"""
from __future__ import annotations

from fastapi import APIRouter

from ..economy_endpoints import register_resource

router = APIRouter(prefix="/esma")

_BODY = "European Securities and Markets Authority"
_ACRO = "ESMA"
_TAG = "v2-eu-fin-esma"

register_resource(
    router, body_code="esma", item_type="news", slug="news", noun="news items",
    body_name=_BODY, acronym=_ACRO, tag=_TAG,
    source="the ESMA news listing (server-rendered, paginated) plus the detail pages.",
    extra="Press releases, consultations, Q&As and reports from ESMA's news stream.",
)
register_resource(
    router, body_code="esma", item_type="publication", slug="publications", noun="publications",
    body_name=_BODY, acronym=_ACRO, tag=_TAG,
    source="the ESMA consultations/library listing (server-rendered); bodies are extracted from the source PDFs.",
    extra="Consultation papers, reply forms and related library documents.",
)
# Database: FIRDS (Financial Instruments Reference Data System) — recent slice.
register_resource(
    router, body_code="esma", item_type="financial_instrument", slug="financial-instruments",
    noun="financial instruments", body_name=_BODY, acronym=_ACRO, tag=_TAG,
    source="ESMA FIRDS — a sample: one daily delta file (ISO 20022) per run, not the register.",
    extra="A SAMPLE, not the Financial Instruments Reference Data System. Each run reads one delta file "
          "(one part of one day's changes) and at most 5,000 instruments from it; instruments changed on "
          "other days or in the other parts are not here, so an ISIN that is missing may well exist in FIRDS. "
          "Each item's text names the file it was read from, which carries the file date "
          "(rows stored before 29 December 2026 do not until they are read again). "
          "ISIN, name, CFI classification, currency, issuer LEI, trading venue (MIC) and first-trading date. "
          "Filter with q (e.g. an ISIN, issuer LEI or instrument name).",
)
