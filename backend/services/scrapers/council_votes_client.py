"""
Council of the EU voting-results client (MEUB Votes — Council results tab).

The Council publishes each legislative voting result in its public register as a clean PDF on the
data.consilium subdomain (plain httpx, no WAF); which sheets exist comes from the register papers
Brubru already holds. PDF page 1 = text (procedure ref, act, configuration, meeting); PDF page 2 = a
single IMAGE of the per-member-state result (green-up = in favour, red-down = against, yellow circle =
abstention) + QMV figures.

So we vision-parse the page-2 image (Mistral, EU-sovereign) into per-country votes AND the sheet's
own printed Yes / No / Abstain / Not participating table. A reading is stored as votes only when the
two agree (28 Dec 2026, B098); otherwise it is withheld and flagged for review.
Mistral only (27 Dec 2026: the OpenAI fallback was removed, its credits are out).
NO Anthropic (non-chat). Always keep the source PDF URL so the UI can link/verify.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_TAG = re.compile(r"<[^>]+>")
_UA = "Brubru/1.0 (+https://brubru.beresol.eu)"

# EU member states in Council protocol order (ISO-2; EL = Greece per EU usage).
EU27 = {
    "BE": "Belgium", "BG": "Bulgaria", "CZ": "Czechia", "DK": "Denmark", "DE": "Germany",
    "EE": "Estonia", "IE": "Ireland", "EL": "Greece", "GR": "Greece", "ES": "Spain",
    "FR": "France", "HR": "Croatia", "IT": "Italy", "CY": "Cyprus", "LV": "Latvia",
    "LT": "Lithuania", "LU": "Luxembourg", "HU": "Hungary", "MT": "Malta", "NL": "Netherlands",
    "AT": "Austria", "PL": "Poland", "PT": "Portugal", "RO": "Romania", "SI": "Slovenia",
    "SK": "Slovakia", "FI": "Finland", "SE": "Sweden",
}


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", _TAG.sub(" ", s or "")).strip()


# ---------------------------------------------------------------------------
# 2. PDF (httpx, no WAF) -> page-1 text fields + page-2 image
# ---------------------------------------------------------------------------

def fetch_pdf(pdf_url: str) -> Optional[bytes]:
    try:
        import httpx
        r = httpx.get(pdf_url, headers={"User-Agent": _UA}, follow_redirects=True, timeout=45)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("application/pdf"):
            return r.content
    except Exception as e:
        logger.warning("[COUNCIL-VOTES] pdf fetch failed %s: %s", pdf_url, e)
    return None


_PROC = re.compile(r"Interinstitutional File:\s*(\d{4}/\d{3,4}\s*\([A-Z]{2,4}\))")
# page-1 act title: "Subject: Voting result - <TITLE> - Adoption ... | NNNNth meeting ..."
_TITLE = re.compile(
    r"Subject:\s*Voting result\s*[-–]?\s*(.*?)\s*"
    r"(?:-\s*Adoption of the legislative act|\d{3,4}\w{0,2}\s+meeting of the COUNCIL)",
    re.I)
# meeting line: "NNNNth meeting of the COUNCIL OF THE EUROPEAN UNION (CONFIG) DATE, PLACE"
_MEET = re.compile(
    r"(\d{3,4})\w{0,2}\s+meeting of the COUNCIL OF THE EUROPEAN UNION\s*\(([^)]+)\)", re.I)


def parse_pdf(pdf_bytes: bytes) -> Dict:
    """page-1 text -> procedure_ref + act title + Council configuration + meeting;
    returns page count + page-2 image bytes."""
    import pypdf
    import io
    r = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    pages = len(r.pages)
    p1 = re.sub(r"\s+", " ", (r.pages[0].extract_text() or "")) if pages else ""
    proc = _PROC.search(p1)
    title_m = _TITLE.search(p1)
    meet_m = _MEET.search(p1)
    img = None
    if pages >= 2:
        try:
            imgs = list(r.pages[1].images)
            if imgs:
                # Re-encode to PNG via PIL — Council sheets are sometimes JPEG2000,
                # which the vision APIs reject; PIL normalises any format to PNG.
                from PIL import Image as _PILImage  # noqa
                import io as _io
                buf = _io.BytesIO()
                imgs[0].image.save(buf, format="PNG")
                img = buf.getvalue()
        except Exception as e:
            logger.warning("[COUNCIL-VOTES] page-2 image extract failed: %s", e)
    return {
        "pages": pages,
        "procedure_ref": re.sub(r"\s+", "", proc.group(1)) if proc else None,
        "act_title": _clean(title_m.group(1)) if title_m else None,
        "config_raw": _clean(meet_m.group(2)) if meet_m else None,
        "meeting_no": meet_m.group(1) if meet_m else None,
        "has_vote_image": img is not None,
        "vote_image": img,
    }


# ---------------------------------------------------------------------------
# 3. Vision parse the page-2 image -> per-country votes + validation
# ---------------------------------------------------------------------------

_VISION_PROMPT = (
    "This is the official Council of the EU voting-result sheet for a legislative act. It has a "
    "small totals table (rows Yes, No, Abstain, Not participating, Total; columns Members and "
    "Population %) and then one row per EU member state with its population share and a vote "
    "symbol: a GREEN UP arrow = for; a RED DOWN arrow = against; a YELLOW CIRCLE = abstain; a "
    "GREY CROSSED circle = not_participating. Copy the totals exactly as printed in the small "
    "table: do NOT count them from the member state rows. Then read every member state row. "
    "Return STRICT JSON ONLY (no prose), using ISO 3166-1 alpha-2 codes (Greece = EL), with "
    "null for anything you cannot read: "
    '{"totals":{"yes":{"members":<int>,"population_pct":<number>},'
    '"no":{"members":<int>,"population_pct":<number>},'
    '"abstain":{"members":<int>,"population_pct":<number>},'
    '"not_participating":{"members":<int>}},'
    '"countries":[{"code":"BE","vote":"for|against|abstain|not_participating",'
    '"population_pct":<number|null>}, ...all 27...]}'
)


def _vision_call(png_b64: str, model: str, key: str, answered: Optional[list] = None) -> Optional[dict]:
    import httpx
    url = "https://api.mistral.ai/v1/chat/completions"
    payload = {"model": model, "temperature": 0, "max_tokens": 4000,
               "messages": [{"role": "user", "content": [
                   {"type": "text", "text": _VISION_PROMPT},
                   {"type": "image_url", "image_url": f"data:image/png;base64,{png_b64}"}]}]}
    r = httpx.post(url, headers={"Authorization": f"Bearer {key}"}, json=payload, timeout=120)
    if r.status_code != 200:
        logger.warning("[COUNCIL-VOTES] vision %s HTTP %s: %s", model, r.status_code, r.text[:160])
        return None
    if answered is not None:
        answered.append(model)          # a reading was made (and billed), readable or not
    content = r.json()["choices"][0]["message"]["content"]
    if isinstance(content, list):       # a reasoning model answers in typed chunks
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    m = re.search(r"\{.*\}", content, re.S)
    return json.loads(m.group(0)) if m else None


# pixtral-large was retired on 31 May 2026 and pixtral-12b on 31 Dec 2025 (docs.mistral.ai/models);
# the second still answered on 28 Dec 2026, so it stays as the fallback. Whatever the model, only a
# reading that matches the sheet's printed table is stored as votes.
ENGINES = ("mistral-large-4", "pixtral-12b-2409")
CHOICES = ("for", "against", "abstain", "not_participating")
_PRINTED = {"for": "yes", "against": "no", "abstain": "abstain", "not_participating": "not_participating"}
_SIGN = {"for": "+", "against": "-", "abstain": "0"}


def _number(raw) -> Optional[float]:
    try:
        return float(str(raw).strip().rstrip("%").strip().replace(",", "."))
    except (TypeError, ValueError):
        return None


def member_share(raw, in_favour: int, read: int) -> Tuple[Optional[float], str]:
    """(member_states_pct to store, confidence) for the figure a model gave.

    The sheet prints a COUNT of Member States and no percentage (27 Dec 2026, B097), so the reader
    returns the count, a share it worked out, or the population figure beside it. A count equal to
    the States read in favour becomes their share of 27; a percentage is kept only when it is that
    share; anything else is stored as nothing. With fewer than 27 States read a count cannot be
    turned into a share."""
    if raw is None:
        return None, "unchecked" if read == 27 else "low"
    try:
        value = float(str(raw).strip().rstrip("%").replace(",", "."))
    except ValueError:
        value = None
    fits = value is not None and read > 0 and abs(value - in_favour / read * 100) <= 0.05
    if read != 27:
        return (value if fits and value > 27 else None), "low"
    if value is not None and value <= 27 and value == int(value) and int(value) == in_favour:
        return round(in_favour / 27 * 100, 3), "high"
    return (value, "high") if fits else (None, "medium")


def _printed_totals(data: dict) -> Dict[str, Dict[str, Optional[float]]]:
    totals = data.get("totals") if isinstance(data.get("totals"), dict) else {}
    out = {}
    for choice, row in _PRINTED.items():
        cell = totals.get(row) if isinstance(totals.get(row), dict) else {}
        members = _number(cell.get("members"))
        out[choice] = {"members": int(members) if members is not None and members == int(members) else None,
                       "population_pct": _number(cell.get("population_pct"))}
    return out


def check_reading(votes: Dict[str, str], printed: dict, population: Dict[str, float]) -> List[str]:
    """Why this reading may not be stored as votes; [] when the rows agree with the printed table.

    The counts are the test. The population shares are a second one, used when the model read them:
    it catches two rows exchanged, which leaves every count right."""
    problems = []
    if len(votes) != 27:
        problems.append(f"{len(votes)} of 27 Member States read")
    if any(printed[c]["members"] is None for c in CHOICES):
        return problems + ["the sheet's printed totals were not all read"]
    if sum(printed[c]["members"] for c in CHOICES) != 27:
        problems.append("the printed totals read do not add up to 27")
    for c in CHOICES:
        codes = [k for k, v in votes.items() if v == c]
        if len(codes) != printed[c]["members"]:
            problems.append(f"{c}: {len(codes)} rows, the sheet prints {printed[c]['members']}")
        share = printed[c]["population_pct"]
        if c != "not_participating" and share is not None and all(k in population for k in codes):
            total = sum(population[k] for k in codes)
            if abs(total - share) > 0.1:
                problems.append(f"{c}: rows hold {total:.2f}% of the population, the sheet prints {share}%")
    return problems


def vision_extract(png_bytes: bytes, mistral_key: Optional[str],
                   answered: Optional[list] = None) -> Optional[Dict]:
    """Vision-parse the vote image into per-country votes checked against the sheet's own table.

    Two models in turn, the second only when the first does not check out. confidence is 'high'
    (check_reading found nothing) or 'low' (`problems` says why); there is nothing in between.
    `answered` collects the models that gave a reply, so a caller can tell an unreadable sheet from a
    service that is down."""
    b64 = base64.b64encode(png_bytes).decode()

    best = None
    for model in (ENGINES if mistral_key else ()):
        try:
            data = _vision_call(b64, model, mistral_key, answered)
            if not data or not data.get("countries"):
                continue
            votes, population, twice = {}, {}, set()
            for c in data["countries"]:
                code = (c.get("code") or "").upper().strip()
                code = "EL" if code == "GR" else code
                v = (c.get("vote") or "").lower().strip().replace(" ", "_")
                if code not in EU27 or v not in CHOICES:
                    continue
                if votes.get(code, v) != v:
                    twice.add(code)
                votes[code] = v
                share = _number(c.get("population_pct"))
                if share is not None:
                    population[code] = share
            printed = _printed_totals(data)
        except Exception as e:
            logger.warning("[COUNCIL-VOTES] vision err %s: %s", model, str(e)[:120])
            continue
        if not votes:
            continue
        problems = check_reading(votes, printed, population)
        if twice:
            problems.append(f"read twice with different votes: {', '.join(sorted(twice))}")
        count = {c: sum(1 for v in votes.values() if v == c) for c in CHOICES}
        qmv = {}
        if not problems:
            voting = 27 - count["not_participating"]
            qmv = {"member_states_pct": round(count["for"] / voting * 100, 3) if voting else None,
                   "population_pct": printed["for"]["population_pct"]}
        result = {
            "country_breakdown": votes, "votes_for": count["for"], "votes_against": count["against"],
            "votes_abstention": count["abstain"], "not_participating": count["not_participating"],
            "printed_totals": printed, "problems": problems, "qmv": qmv, "model": model,
            "confidence": "low" if problems else "high", "n_countries": len(votes),
        }
        if not problems:
            return result
        if best is None or len(problems) < len(best["problems"]):
            best = result
    return best


def stored_form(vis: Optional[dict]) -> dict:
    """What a reading may put in the database; the one rule for the daily job and the re-read.

    Checked ('high'): tallies, votes by State, one record per State that voted (the record table
    holds only + - 0, so a State not participating has a vote in the breakdown and no record).
    Not checked ('low'): no tally, no vote, no record; the reading is kept under unverified_votes,
    which nothing serves, and `review` says why. `vis` None = a sheet with no vote picture."""
    if not vis:
        return {"votes_for": None, "votes_against": None, "votes_abstention": None,
                "breakdown": {"votes": {}, "qmv": {}, "confidence": None, "vision_model": None},
                "records": []}
    good = vis["confidence"] == "high"
    breakdown = {"votes": vis["country_breakdown"] if good else {}, "qmv": vis["qmv"],
                 "confidence": vis["confidence"], "vision_model": vis["model"],
                 "printed_totals": vis["printed_totals"]}
    if not good:
        breakdown["review"] = vis["problems"]
        breakdown["unverified_votes"] = vis["country_breakdown"]
    return {
        "votes_for": vis["votes_for"] if good else None,
        "votes_against": vis["votes_against"] if good else None,
        "votes_abstention": vis["votes_abstention"] if good else None,
        "breakdown": breakdown,
        "records": [(k, _SIGN[v]) for k, v in vis["country_breakdown"].items() if v in _SIGN] if good else [],
    }
