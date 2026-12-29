"""
Predictions domain — /api/v2/predictions/*.

AI-predicted timeline and outcome for an ongoing EU legislative procedure.
Ported from the v1 surface via the canonical v1-delegation pattern: the body
delegates to the working v1 handlers (one implementation, no drift); only the
folder path + example URLs are rehomed to /api/v2/predictions/*. Response models
already carry the 5 mandatory datapoints (public_url = OEIL procedure-file URL).
Tag v2-predictions → grouped in the "Predictions" Postman folder.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from models.user import User
from api.v1._deps import api_user_with_rate_limit
from sqlalchemy.orm import Session

from api.v1 import predictions as _v1
from core.database import get_db
from api.v1.predictions import TimelinePrediction, OutcomePrediction

router = APIRouter(prefix="/predictions")


@router.get(
    "/{procedure_ref:path}/timeline",
    response_model=TimelinePrediction,
    tags=["v2-predictions"],
    summary="When a legislative procedure is likely to conclude",
    description="""**What it does**
Forecasts the quarter a legislative file is likely to conclude in, from the furthest step the Legislative Observatory (OEIL) shows and how long finished files of the same type took from that step.

**When to use it**
To time advocacy: whether a file is months or years from adoption. It is a forecast from past files, not a date any institution has set.

**Input**
- `procedure_ref` (path): the procedure reference, for example `2025/0543(COD)`.
- `use_ml`: accepted for older clients; it changes nothing.

**Try it**
```
GET /api/v2/predictions/2025/0543(COD)/timeline
```

**You get back**
`expected_quarter` and `predicted_days_remaining` (both null when nothing can be measured, or the file is concluded or withdrawn), `stage`, `basis` (the reasoning in words), the 25th to 75th percentile in days, `confidence`, and `public_url` (the OEIL file). A quarter is never in the past, and never the current one unless an agreed text exists or the final vote is set within it.""",
)
async def predicted_timeline(
    procedure_ref: str,
    use_ml: bool = Query(True),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> TimelinePrediction:
    return await _v1.get_timeline(procedure_ref=procedure_ref, use_ml=use_ml, user=user, db=db)


@router.get(
    "/{procedure_ref:path}/outcome",
    response_model=OutcomePrediction,
    tags=["v2-predictions"],
    summary="Predicted outcome probabilities — adopted, rejected, withdrawn, pending",
    description="""**What it does**
Predicts the probability of each possible outcome for an ongoing legislative procedure (adopted / rejected / withdrawn / pending) as a distribution that sums to 1.0, plus the highest-probability outcome as the headline.

**When to use it**
For risk assessment — a 70% rejected probability tells you to invest amendment energy elsewhere; a 90% adopted probability says focus on the final form. Combine with `/timeline` for a what + when picture.

**Input**
- `procedure_ref` (path) — procedure reference (same identifier as `/timeline`).

**Try it**
```
GET /api/v2/predictions/2025/0232(COD)/outcome
```

**You get back**
An `OutcomePrediction` with `outcome_probabilities` (outcome → probability), `predicted_outcome`, `confidence`, plus the 5 datapoints.

**Data freshness**
Computed on-demand from the live OEIL state at request time.""",
)
async def predicted_outcome(
    procedure_ref: str,
    user: User = Depends(api_user_with_rate_limit),
) -> OutcomePrediction:
    return await _v1.get_outcome(procedure_ref=procedure_ref, user=user)
