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
from services.predictions.stage_timeline import MODEL_VERSION, forecast_for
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
    summary="Predicted outcome probabilities — adopted, rejected, withdrawn, pending",
    description="""**What it does**
Predicts the probability of each possible outcome for an ongoing legislative procedure: adopted, rejected, withdrawn, pending. Returns a probability distribution that sums to 1.0, plus the highest-probability outcome as the headline prediction.

**When to use it**
For risk assessment — a 70% rejected probability tells you to invest amendment energy elsewhere; a 90% adopted probability tells you it's time to focus on the final form. Combined with `/timeline`, gives you a what + when picture.

**Input**
- `procedure_ref` (path) — procedure reference (same identifier as `/timeline`).

**Try it**
```
GET /api/v1/predictions/2025/0232(COD)/outcome
GET /api/v1/predictions/2024/0079(COD)/outcome
```

**You get back**
An `OutcomePrediction` with `procedure_ref`, `outcome_probabilities` (dict mapping each outcome to its probability), `predicted_outcome` (highest-probability label), `confidence`, plus the 5 envelope-level datapoints.

**Service status (2 May 2026):** ML layer is currently degraded on Railway — may return 502. Workaround: use `/api/v1/procedures/{ref}` for the live OEIL state without predicted probabilities.

**Data freshness**
Computed on-demand from the live OEIL state at request time.""",
)
async def get_outcome(
    procedure_ref: str,
    user: User = Depends(api_user_with_rate_limit),
) -> OutcomePrediction:
    try:
        from services.predictions import get_outcome_predictor
        predictor = get_outcome_predictor()
        pred = await predictor.predict_outcome(procedure_ref)
        if not pred:
            raise HTTPException(status_code=404, detail={"error": "Procedure not found", "reason_code": "not_found", "resource": "procedure", "id": procedure_ref})
        # The OutcomePredictor return type uses `probabilities` / `predicted_outcome`,
        # not `outcomes` / `most_likely_outcome`. Tolerate either spelling so an
        # ML upgrade that renames fields back doesn't break the v1 surface.
        outcomes_src = getattr(pred, "outcomes", None) or getattr(pred, "probabilities", None) or []
        most_likely = getattr(pred, "most_likely_outcome", None) or getattr(pred, "predicted_outcome", None)
        probs = [OutcomeProbability(outcome=o.outcome, probability=o.probability) for o in outcomes_src]
        # Compose a human body summarising the prediction
        lines_txt = [f"Outcome prediction for {pred.procedure_ref}"]
        if pred.current_status:
            lines_txt.append(f"Current status: {pred.current_status}")
        if most_likely:
            lines_txt.append(f"Most likely outcome: {most_likely}")
        if pred.confidence is not None:
            lines_txt.append(f"Confidence: {pred.confidence:.2%}")
        if probs:
            lines_txt.append("Probabilities:")
            for op in probs:
                lines_txt.append(f"  - {op.outcome}: {op.probability:.2%}")
        body_txt = "\n".join(lines_txt)
        body_html = (
            "<article>"
            f"<h2>Outcome prediction for {pred.procedure_ref}</h2>"
            + (f"<p><strong>Current status:</strong> {pred.current_status}</p>" if pred.current_status else "")
            + (f"<p><strong>Most likely outcome:</strong> {most_likely}</p>" if most_likely else "")
            + (f"<p><strong>Confidence:</strong> {pred.confidence:.2%}</p>" if pred.confidence is not None else "")
            + ("<h3>Probabilities</h3><ul>"
                + "".join(f"<li><strong>{op.outcome}:</strong> {op.probability:.2%}</li>" for op in probs)
                + "</ul>" if probs else "")
            + "</article>"
        )
        # OEIL procedure-file URL as the canonical citizen URL
        oeil_url = f"https://oeil.europarl.europa.eu/oeil/en/procedure-file?reference={pred.procedure_ref}"
        return OutcomePrediction(
            procedure_ref=pred.procedure_ref,
            current_status=pred.current_status,
            outcomes=probs,
            most_likely_outcome=most_likely,
            confidence=pred.confidence,
            model_version=getattr(pred, "model_version", "baseline"),
            # 5 mandatory datapoints
            public_url=oeil_url,
            body_txt=body_txt,
            body_html=body_html,
            creation_date=datetime.utcnow(),
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"outcome prediction failed for {procedure_ref}: {exc}")
        raise HTTPException(
            status_code=502,
            detail={"error": "Prediction service error", "reason_code": "upstream_error", "source": "brubru-predictions"},
        )
