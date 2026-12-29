"""
/api/v1/predictions — legislative procedure outcome + timeline predictions.

Wraps the existing predictions service (`backend/services/predictions/`) which
combines XGBoost ML models with baseline heuristics over OEIL data.
"""

import html
import logging
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.database import get_db
from models.user import User
from services.predictions.stage_timeline import MODEL_VERSION, OUTCOME_VERSION, forecast_for, outlook_for
from ._deps import api_user_with_rate_limit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/predictions", tags=["v1-predictions"])


class TimelinePrediction(BaseModel):
    procedure_ref: str
    current_status: Optional[str] = None
    days_in_status: Optional[int] = None
    predicted_days_remaining: Optional[int] = None
    expected_quarter: Optional[str] = Field(None, description="The forecast quarter, for example Q3 2027; null when there is no forecast.")
    stage: Optional[str] = Field(None, description="The furthest OEIL step, or concluded, withdrawn, unknown.")
    basis: Optional[str] = Field(None, description="What the forecast rests on, in words.")
    confidence: Optional[float] = None
    lower_bound_25: Optional[int] = None
    upper_bound_75: Optional[int] = None
    model_version: Optional[str] = None
    prediction_method: Optional[str] = None
    # The 5 mandatory Brubru v1 datapoints. A timeline prediction is derived
    # analytical content — same shape as /outcome but with timeline numbers.
    public_url: Optional[str] = Field(None, description="OEIL procedure-file URL for the underlying procedure.")
    body_txt: Optional[str] = Field(None, description="Plain-text summary of the timeline prediction.")
    body_html: Optional[str] = Field(None, description="HTML rendering of the timeline prediction.")
    document_date: Optional[date] = Field(None, description="Null — predictions are not dated documents.")
    creation_date: Optional[datetime] = Field(None, description="Time the prediction was generated.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


class OutcomeProbability(BaseModel):
    outcome: str
    probability: float


class OutcomePrediction(BaseModel):
    procedure_ref: str
    current_status: Optional[str] = None
    outcomes: list[OutcomeProbability] = Field(default_factory=list)
    most_likely_outcome: Optional[str] = None
    confidence: Optional[float] = None
    model_version: Optional[str] = None
    sample_size: int = Field(0, description="Finished files of the same type that reached this step.")
    stage: Optional[str] = None
    basis: Optional[str] = Field(None, description="What was counted, in words.")
    observed: bool = Field(False, description="True when the file has ended: a fact, not an estimate.")
    # The 5 mandatory Brubru v1 datapoints. A prediction is derived analytical
    # content — public_url is the OEIL procedure-file page (where partners
    # can see the underlying data the prediction reads); body_txt and
    # body_html summarise the outcome probabilities in human form; document_date
    # is null (a prediction has no publication date); creation_date is when
    # the model produced this response.
    public_url: Optional[str] = Field(None, description="OEIL procedure-file URL for the underlying procedure.")
    body_txt: Optional[str] = Field(None, description="Plain-text summary of the predicted outcomes + probabilities.")
    body_html: Optional[str] = Field(None, description="HTML rendering of the prediction breakdown.")
    document_date: Optional[date] = Field(None, description="Null — predictions are not dated documents.")
    creation_date: Optional[datetime] = Field(None, description="Time the prediction was generated.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


@router.get(
    "/{procedure_ref:path}/timeline",
    response_model=TimelinePrediction,
    summary="When a legislative procedure is likely to conclude",
    description="""**What it does**
Forecasts the quarter a legislative file is likely to conclude in. It takes the furthest step the European Parliament's Legislative Observatory (OEIL) shows for the file, and measures how long finished files of the same type took from that step to signature or publication, counting only those that took longer than this file has already waited.

**When to use it**
To time advocacy: whether a file is months or years from adoption. It is a forecast from past files, not a date any institution has set.

**Input**
- `procedure_ref` (path): the procedure reference, for example `2025/0543(COD)`.
- `use_ml`: accepted for older clients; it changes nothing.

**Try it**
```
GET /api/v1/predictions/2025/0543(COD)/timeline
```

**You get back**
`expected_quarter` and `predicted_days_remaining` (both null when nothing can be measured, or the file is concluded or withdrawn), `stage`, `basis` (the reasoning in words), `lower_bound_25` and `upper_bound_75` in days, `confidence` (0 to 1), and `public_url` (the OEIL file). A quarter is never in the past, and never the current one unless an agreed text exists or the final vote is set within it.

**Data freshness**
Computed on request from the OEIL events Brubru holds; the reference durations are recomputed every six hours.""",
)
async def get_timeline(
    procedure_ref: str,
    use_ml: bool = Query(True),
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> TimelinePrediction:
    found = forecast_for(db, procedure_ref)
    if found is None:
        raise HTTPException(status_code=404, detail={"error": "Procedure not found or no data", "reason_code": "not_found", "resource": "procedure", "id": procedure_ref})
    status, f = found
    lines = [f"Timeline forecast for {procedure_ref}",
             f"Expected: {f.expected_quarter or 'no forecast'}", f.basis]
    if f.days_remaining is not None:
        lines.append(f"Range (25th to 75th percentile): {f.lower_days} to {f.upper_days} days from today")
    return TimelinePrediction(
        procedure_ref=procedure_ref, current_status=status,
        days_in_status=max(0, (date.today() - f.stage_date).days) if f.stage_date else None,
        predicted_days_remaining=f.days_remaining, expected_quarter=f.expected_quarter, stage=f.stage,
        basis=f.basis, confidence=f.confidence, lower_bound_25=f.lower_days, upper_bound_75=f.upper_days,
        model_version=MODEL_VERSION, prediction_method="stage_durations",
        public_url=f"https://oeil.europarl.europa.eu/oeil/en/procedure-file?reference={procedure_ref}",
        body_txt="\n".join(lines),
        body_html="<article><h2>Timeline forecast for " + html.escape(procedure_ref) + "</h2>"
                  + "".join(f"<p>{html.escape(line)}</p>" for line in lines[1:]) + "</article>",
        creation_date=datetime.utcnow(),
    )


@router.get(
    "/{procedure_ref:path}/outcome",
    response_model=OutcomePrediction,
    summary="What became of legislative files like this one",
    description="""**What it does**
Takes the furthest step the European Parliament's Legislative Observatory (OEIL) shows for the file and counts what became of finished files of the same procedure type that reached that step: adopted or withdrawn. A file that has already ended is reported as such.

**When to use it**
To weigh the risk that a proposal never becomes law. It is a count of past files, not a judgement about this one.

**Input**
- `procedure_ref` (path): the procedure reference, for example `2025/0543(COD)`.

**Try it**
```
GET /api/v1/predictions/2025/0543(COD)/outcome
```

**You get back**
`most_likely_outcome` (`adopted`, `withdrawn`, `concluded`, or null), `outcomes` with their shares and `confidence` (the share of the named outcome). Under 20 finished files `outcomes` is empty and `confidence` null: the class is given without a percentage. `sample_size`, `stage`, `basis` (what was counted, in words), `observed` (true when the file has ended) and `public_url` (the OEIL file). Files still open are not counted, and lapsed files are not marked in our data, so they are not counted separately.

**Data freshness**
Computed on request from the OEIL events Brubru holds; the counts are recomputed every six hours.""",
)
async def get_outcome(
    procedure_ref: str,
    user: User = Depends(api_user_with_rate_limit),
    db: Session = Depends(get_db),
) -> OutcomePrediction:
    found = outlook_for(db, procedure_ref)
    if found is None:
        raise HTTPException(status_code=404, detail={"error": "Procedure not found", "reason_code": "not_found", "resource": "procedure", "id": procedure_ref})
    status, o = found
    probs = [] if o.share is None else [
        OutcomeProbability(outcome=name, probability=round(n / o.sample_size, 4))
        for name, n in (("adopted", o.adopted), ("withdrawn", o.withdrawn))]
    lines = [f"Outcome for {procedure_ref}", f"Outcome: {o.outcome or 'no estimate'}", o.basis]
    lines += [f"{p.outcome}: {p.probability:.0%}" for p in probs]
    return OutcomePrediction(
        procedure_ref=procedure_ref, current_status=status, outcomes=probs, most_likely_outcome=o.outcome,
        confidence=None if o.share is None else round(o.share, 4), model_version=OUTCOME_VERSION,
        sample_size=o.sample_size, stage=o.stage, basis=o.basis, observed=o.observed,
        public_url=f"https://oeil.europarl.europa.eu/oeil/en/procedure-file?reference={procedure_ref}",
        body_txt="\n".join(lines),
        body_html="<article><h2>Outcome for " + html.escape(procedure_ref) + "</h2>"
                  + "".join(f"<p>{html.escape(line)}</p>" for line in lines[1:]) + "</article>",
        creation_date=datetime.utcnow(),
    )
