"""European Parliament database — MEP declarations of financial interests.
/api/v2/parliament/mep-declarations.

Backed by economy_items (body_code 'parliament', item_type 'mep_declaration').
"""
from __future__ import annotations

from fastapi import APIRouter

from ..economy_endpoints import register_resource

router = APIRouter()

register_resource(
    router, body_code="parliament", item_type="mep_declaration",
    slug="mep-declarations", noun="MEP declarations (financial interests and conflicts of interest)",
    body_name="the European Parliament", acronym="the EP",
    tag="v2-parliament",
    source="EP Open Data (conflict-of-interest declarations) and the Parliament's per-Member "
           "declarations pages (financial interests).",
    extra="Three kinds of entry, all for the current parliamentary term: one per Member linking to "
          "their declarations page; one per declaration of financial (private) interests, whose text is "
          "the linked PDF; and one per declaration on awareness of conflicts of interest, filed for a "
          "role such as rapporteur or delegation member, with its date and signed PDF. Filter with q "
          "(e.g. a Member's name).",
)
