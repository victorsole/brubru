"""Is a law in force? One rule for eu_laws.in_force and the live lifecycle route (B194, 29 Dec 2026).

The Publications Office's flag (resource_legal_in-force) lags the date: on 29 Dec 2026 acts that had entered into
force days earlier still carried "0". So the date answers where it can, and the flag answers everywhere else:

  False     the latest end of validity the Publications Office states has passed (expired or repealed, also
            before it ever applied), whatever the flag still says (32010D0372: ended 12 Jan 2026, flag "1").
  True      its earliest entry-into-force date has passed and that latest end has not (9999-12-31 = no end). The
            latest, because an act can carry an earlier one beside it (CLP, 32008R1272: 2015-05-31 and 9999-12-31).
            A repeal, an expiry or a replacement is recorded as an end date, so "not ended" is read, never assumed.
  the flag  otherwise: no end of validity stated, no entry-into-force date or a future one. None stays None:
            unknown. A corrigendum always keeps its flag.

In force is not the same as applicable: application dates are served apart and play no part here.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Optional

CORRIGENDUM = re.compile(r"R\(\d+\)$")


def _days(values) -> list[str]:
    return [str(v)[:10] for v in values or [] if v]


def in_force(flag: Optional[bool], celex: str, entry_into_force, end_validity, today: Optional[date] = None) -> Optional[bool]:
    today_s = (today or date.today()).isoformat()
    starts, ends = _days(entry_into_force), _days(end_validity)
    if CORRIGENDUM.search(celex or ""):
        return flag
    if ends and max(ends) < today_s:
        return False
    if ends and starts and min(starts) <= today_s:
        return True
    return flag
