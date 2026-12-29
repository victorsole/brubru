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
`expected_quarter` and `predicted_days_remaining` (both null when nothing can be measured, or the file is concluded, withdrawn or rejected), `stage`, `basis` (the reasoning in words), the 25th to 75th percentile in days, `confidence`, and `public_url` (the OEIL file). A quarter is never in the past, and never the current one unless an agreed text exists or the final vote is set within it.""",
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
    summary="What became of legislative files like this one, in counts",
    description="""**What it does**
Takes the furthest step the European Parliament's Legislative Observatory (OEIL) shows for the file and counts what became of the files of the same procedure type that reached that step and ran longer than this one has since: adopted, withdrawn, rejected, or still at that step. Counts only, no probability.

**When to use it**
To see whether files that got this far usually became law, and how many are still waiting. It is a count of other files, not a judgement about this one.

**Input**
- `procedure_ref` (path): the procedure reference, for example `2025/0543(COD)`.

**Try it**
```
GET /api/v2/predictions/2025/0543(COD)/outcome
```

**You get back**
`adopted`, `withdrawn`, `rejected`, `still_open`, `sample_size` (their total), `stage`, `basis` (the counts in words) and `public_url` (the OEIL file). `most_likely_outcome` is filled only for a file that has ended (`observed` true). `outcomes` is always empty and `confidence` always null, kept for older clients. Files that ran no longer than this one has are not counted, and lapsed files are not marked in our data.

**Data freshness**
Computed on request from the OEIL events Brubru holds; the counts are recomputed every six hours.""",
)
async def predicted_outcome(
    procedure_ref: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> OutcomePrediction:
    return await _v1.get_outcome(procedure_ref=procedure_ref, user=user, db=db)
