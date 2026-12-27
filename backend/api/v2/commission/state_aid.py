"""European Commission database — State aid cases.
/api/v2/commission/state-aid.

Backed by economy_items (body_code 'commission', item_type 'state_aid_case').
"""
from __future__ import annotations

from fastapi import APIRouter

from ..economy_endpoints import register_resource

router = APIRouter()

register_resource(
    router, body_code="commission", item_type="state_aid_case",
    slug="state-aid", noun="State aid cases",
    body_name="the State aid case register (DG COMP)", acronym="DG COMP",
    tag="v2-commission",
    source="DG Competition's open-data file of State aid cases, listed on data.europa.eu (the whole register; checked weekly).",
    extra="The Commission's State aid cases (SA.*): the case number, title, member State, aid category and "
          "instruments, objectives, sectors, notification, initiation, measure and last decision dates, "
          "expenditure by year, legal bases and decisions with their documents, linking to the case page. "
          "Covers all member states. Filter with q (e.g. a company, a sector such as 'aviation', a member "
          "State or a case number such as 'SA.100000').",
)
