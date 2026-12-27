"""The bad-id contract of routes keyed on an act's CELEX (27 Dec 2026).

A malformed CELEX answers 422 before any query or upstream call; a well formed one that neither
Brubru nor the Publications Office knows answers 404; and when Cellar cannot be asked about an act
Brubru does not hold, the answer is 503, never "not found" and never an empty list. Before this,
`/laws/NOT-AN-ID/lifecycle`, `/views` and `/consolidated` built an item out of the input.
"""
from __future__ import annotations

import re

from fastapi import HTTPException
from sqlalchemy.orm import Session

from models.eu_law import EULaw
from services.api_clients.cellar_sparql_client import CellarSPARQLClient

# Sector digit (or C/E), year, type letters, then digits and the corrigendum / treaty suffixes.
# Also the `C_2014293_p01001001` form the Catalan library holds for OJ C pages.
_CELEX_RE = re.compile(r"^(?:[0-9CE][0-9]{4}[A-Z]{1,2}[0-9A-Z()_./-]{0,40}|C_[0-9]{7}_P[0-9]{8})$", re.IGNORECASE)


def require_celex(celex: str) -> str:
    """The CELEX in its stored form, or 422."""
    value = (celex or "").strip()
    if not _CELEX_RE.match(value):
        raise HTTPException(status_code=422, detail={
            "error": "celex must be a CELEX number, for example 32016R0679",
            "reason_code": "invalid_query", "field": "celex"})
    return value if value[:2].upper() == "C_" else value.upper()


def unavailable(what: str) -> HTTPException:
    return HTTPException(status_code=503, detail={
        "error": f"The Publications Office (Cellar) did not answer, so {what} cannot be given. Try again later.",
        "reason_code": "upstream_unavailable"})


def not_found(celex: str) -> HTTPException:
    return HTTPException(status_code=404, detail={
        "error": f"CELEX {celex} not found", "reason_code": "not_found", "resource": "law", "id": celex})


async def require_act(db: Session | None, celex: str):
    """422 / 404 / 503 as above. Returns the eu_laws row, or None for an act only Cellar holds."""
    celex = require_celex(celex)
    row = db.query(EULaw).filter(EULaw.celex == celex).first() if db is not None else None
    if row is not None:
        return row
    try:
        async with CellarSPARQLClient() as client:
            known = await client.celex_exists(celex)
    except Exception as exc:  # noqa: BLE001 - unanswered, never "absent"
        raise unavailable("whether this act exists") from exc
    if not known:
        raise not_found(celex)
    return None
