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
import io
import json
import logging
import re
import time
from datetime import date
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


def prepare_image(image) -> bytes:
    """PNG of the sheet cut to its content, longest side IMAGE_SIDE.

    At the size stored in the PDF (about 600 x 850) Ministral read 24/0/2 with the wrong rows on
    ST-7886; enlarged it read every row (28 Dec 2026, one paid call each)."""
    from PIL import Image, ImageChops
    im = image.convert("RGB")
    box = ImageChops.difference(im, Image.new("RGB", im.size, "white")).getbbox()
    if box:
        im = im.crop(box)
    scale = IMAGE_SIDE / max(im.size)
    im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def parse_pdf(pdf_bytes: bytes) -> Dict:
    """page-1 text -> procedure_ref + act title + Council configuration + meeting;
    returns page count + page-2 image bytes."""
    import pypdf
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
                # Council sheets are sometimes JPEG2000, which the vision APIs reject.
                img = prepare_image(imgs[0].image)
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
    "table: do NOT count them from the member state rows. Also copy the words printed after "
    "'Voting Rule:' at the top. Then read every member state row. "
    "Return STRICT JSON ONLY (no prose), using ISO 3166-1 alpha-2 codes (Greece = EL), with "
    "null for anything you cannot read: "
    '{"voting_rule":"<string>","totals":{"yes":{"members":<int>,"population_pct":<number>},'
    '"no":{"members":<int>,"population_pct":<number>},'
    '"abstain":{"members":<int>,"population_pct":<number>},'
    '"not_participating":{"members":<int>}},'
    '"countries":[{"code":"BE","vote":"for|against|abstain|not_participating",'
    '"population_pct":<number|null>}, ...all 27...]}'
)


def set_deadline(at: Optional[float]) -> None:
    global _deadline
    _deadline = at


def usable_engines(key: str) -> Tuple[str, ...]:
    """ENGINES this key lists (GET /v1/models, free, read once), less those refused in this run.

    If the list cannot be read every engine is tried: the call itself then says what is refused."""
    if key not in _listed:
        import httpx
        try:
            r = httpx.get(f"{API}/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
            if r.status_code != 200:
                raise ValueError(f"HTTP {r.status_code}")
            names = {n for m in r.json()["data"] for n in [m.get("id"), *(m.get("aliases") or [])]}
        except Exception as e:
            logger.warning("[COUNCIL-VOTES] model list not read (%s): trying %s", str(e)[:100], ", ".join(ENGINES))
            return tuple(m for m in ENGINES if m not in _refused)
        _listed[key] = tuple(m for m in ENGINES if m in names)
        for model in ENGINES:
            if model not in names:
                logger.warning("[COUNCIL-VOTES] %s is not listed for this key: skipped", model)
    return tuple(m for m in _listed[key] if m not in _refused)


def _retry_after(response, attempt: int) -> float:
    try:
        wait = float(response.headers.get("retry-after"))
    except (TypeError, ValueError):
        wait = 2.0 ** (attempt + 1)
    return min(max(wait, 0.0), MAX_WAIT)


def _note_limit(model: str, response) -> None:
    """Pace by the requests a minute the answer states; none at all means this key cannot use the model."""
    try:
        per_minute = int(response.headers.get("x-ratelimit-limit-req-minute"))
    except (TypeError, ValueError):
        return
    if per_minute > 0:
        _gap[model] = max(CALL_GAP, 60.0 / per_minute + 0.5)
    elif model not in _refused:
        _refused.add(model)
        logger.warning("[COUNCIL-VOTES] %s: this key has a limit of 0 requests a minute, skipped for the rest "
                       "of this run", model)


def _post(url: str, key: str, payload: dict):
    """One call, spaced from the last; a 429 is waited out at most RETRIES times.

    None when the deadline passed before anything was sent; after a 429, that answer."""
    import httpx
    global _last_call
    r = None
    for attempt in range(RETRIES + 1):
        time.sleep(max(0.0, _last_call + _gap.get(payload["model"], CALL_GAP) - time.monotonic()))
        if _deadline is not None and time.monotonic() > _deadline:      # the pause may have crossed it
            return r
        _last_call = time.monotonic()      # the limit counts requests, from the moment each is sent
        r = httpx.post(url, headers={"Authorization": f"Bearer {key}"}, json=payload, timeout=CALL_TIMEOUT)
        _note_limit(payload["model"], r)
        if r.status_code != 429 or attempt == RETRIES or payload["model"] in _refused:
            return r
        wait = _retry_after(r, attempt)
        if _deadline is not None and time.monotonic() + wait > _deadline:
            return r
        logger.warning("[COUNCIL-VOTES] %s HTTP 429: retry %s of %s in %.0f s",
                       payload["model"], attempt + 1, RETRIES, wait)
        time.sleep(wait)


def _vision_call(png_b64: str, model: str, key: str, answered: Optional[list] = None) -> Optional[dict]:
    payload = {"model": model, "temperature": 0, "max_tokens": 4000,
               "messages": [{"role": "user", "content": [
                   {"type": "text", "text": _VISION_PROMPT},
                   {"type": "image_url", "image_url": f"data:image/png;base64,{png_b64}"}]}]}
    r = _post(f"{API}/chat/completions", key, payload)
    if r is None:
        return None
    if r.status_code != 200:
        if r.status_code == 403:       # not in this subscription: asking again cannot change it
            _refused.add(model)
            logger.warning("[COUNCIL-VOTES] %s HTTP 403, skipped for the rest of this run: %s", model, r.text[:160])
        else:
            logger.warning("[COUNCIL-VOTES] vision %s HTTP %s: %s", model, r.status_code, r.text[:160])
        return None
    if answered is not None:
        answered.append(model)          # a reading was made (and billed), readable or not
    content = r.json()["choices"][0]["message"]["content"]
    if isinstance(content, list):       # a reasoning model answers in typed chunks
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    m = re.search(r"\{.*\}", content, re.S)
    return json.loads(m.group(0)) if m else None


# Vision models our key lists (GET /v1/models, 28 Dec 2026); mistral-large-4 is not one (403). Being
# listed is not being allowed: that day Medium 3.5 and Small 4 answered 429 with a limit of 0 requests
# a minute, so they are dropped at the first call and only Ministral 3 14B reads (2 a minute). They
# stay first for the day the subscription allows them (Medium 3.5: deprecated, retires 30 Apr 2027).
# Whatever the model, only a reading that matches the sheet's printed table is stored as votes.
ENGINES = ("mistral-medium-2604", "mistral-small-2603", "ministral-14b-2512")
IMAGE_SIDE = 1540         # the sheet is cut to its content and enlarged to this before it is read
API = "https://api.mistral.ai/v1"
CALL_GAP = 1.1            # seconds between calls: the free tier allows about one a second
RETRIES = 3               # of a 429, then the next model
CALL_TIMEOUT = 90
MAX_WAIT = 60.0
_last_call = 0.0
_listed: Dict[str, Tuple[str, ...]] = {}      # per key: the ENGINES it may call
_refused: set = set()                         # models this run may not call: 403, or no quota
_deadline: Optional[float] = None             # time.monotonic() after which no retry or further model
_gap: Dict[str, float] = {}                   # seconds between calls, from the model's own limit
CHOICES = ("for", "against", "abstain", "not_participating")
_PRINTED = {"for": "yes", "against": "no", "abstain": "abstain", "not_participating": "not_participating"}
_SIGN = {"for": "+", "against": "-", "abstain": "0"}


# Population of each Member State for qualified majority voting, Annex III of the Council's Rules of
# Procedure, copied 28 Dec 2026 from the English text on Cellar (each table adds up to the EU total
# printed under it): 2026 from Council Decision (EU, Euratom) 2025/2427 (OJ L, 27.11.2025), 2027 from
# 2026/2607 (OJ L, 24.11.2026). The Council replaces the table every 1 January: add the year here, or
# every reading of that year is withheld.
POPULATION = {
    2026: {"BE": 11_900_123, "BG": 6_437_360, "CZ": 10_921_096, "DK": 5_985_790, "DE": 83_502_300, "EE": 1_369_995, "IE": 5_440_278,
           "EL": 10_409_547, "ES": 49_093_546, "FR": 68_635_943, "HR": 3_874_350, "IT": 59_635_202, "CY": 982_966, "LV": 1_860_565,
           "LT": 2_890_664, "LU": 680_084, "HU": 9_539_502, "MT": 574_250, "NL": 18_191_086, "AT": 9_180_000, "PL": 37_475_594,
           "PT": 10_749_635, "RO": 19_036_031, "SI": 2_130_850, "SK": 5_456_246, "FI": 5_626_971, "SE": 10_583_000},
    2027: {"BE": 11_955_308, "BG": 6_423_207, "CZ": 10_931_023, "DK": 6_016_030, "DE": 83_415_684, "EE": 1_360_745, "IE": 5_511_056,
           "EL": 10_366_586, "ES": 49_596_376, "FR": 69_112_309, "HR": 3_876_002, "IT": 59_762_989, "CY": 997_361, "LV": 1_845_096,
           "LT": 2_887_592, "LU": 689_189, "HU": 9_488_428, "MT": 588_254, "NL": 18_277_969, "AT": 9_197_500, "PL": 37_289_701,
           "PT": 11_424_031, "RO": 19_041_322, "SI": 2_135_107, "SK": 5_441_257, "FI": 5_632_881, "SE": 10_586_000},
}
SHARE_ROUNDING = 0.0051   # the sheet prints shares to two decimals; six 2026 sheets agree to 0.0049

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


def _share_problems(votes: Dict[str, str], printed: dict, figures: Dict[str, int]) -> List[str]:
    """Each group's share of the participating population, from the official figures, against the sheet."""
    voting = sum(n for k, n in figures.items() if votes.get(k) != "not_participating")
    problems = []
    for c in ("for", "against", "abstain"):
        total = sum(figures[k] for k, v in votes.items() if v == c) * 100 / voting if voting else 0.0
        share = printed[c]["population_pct"]
        if share is None:
            share = 0.0 if printed[c]["members"] == 0 else None
        if share is None:
            problems.append(f"{c}: the sheet's population share was not read")
        elif abs(total - share) > SHARE_ROUNDING:
            problems.append(f"{c}: these States hold {total:.2f}% of the population, the sheet prints {share}%")
    return problems


# Under these rules a sheet prints no population totals: there is no population threshold.
NO_POPULATION_RULES = ("unanimity", "simple majority")


def check_reading(votes: Dict[str, str], printed: dict, day: Optional[date] = None,
                  rule: Optional[str] = None) -> List[str]:
    """Why this reading may not be stored as votes; [] when it agrees with the printed table.

    Two tests against that table. The counts of rows. And the population each group holds, worked out
    from the Council's official figures (not from anything the model read): it catches two rows
    exchanged, which leaves every count right. Ireland and Slovakia differ by less than the sheet's
    rounding, so those two exchanged can pass. `day` is the sheet's date: no date, or a year with no
    table, is never passed; the year before is accepted only for a sheet dated January (a December
    vote published late)."""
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
    # Both conditions: a qualified-majority sheet misread as unanimity still prints its shares.
    if (str(rule or "").strip().lower().rstrip("*. ") in NO_POPULATION_RULES
            and all(printed[c]["population_pct"] is None for c in CHOICES)):
        return problems
    if day is None:
        return problems + ["the sheet has no date: its population figures are not known"]
    if day.year not in POPULATION:
        return problems + [f"no official population figures for {day.year}"]
    years = [y for y in ([day.year, day.year - 1] if day.month == 1 else [day.year]) if y in POPULATION]
    by_year = [_share_problems(votes, printed, POPULATION[y]) for y in years]
    return problems + ([] if [] in by_year else by_year[0])


def vision_extract(png_bytes: bytes, mistral_key: Optional[str],
                   answered: Optional[list] = None, day: Optional[date] = None) -> Optional[Dict]:
    """Vision-parse the vote image into per-country votes checked against the sheet's own table.

    Two models in turn, the second only when the first does not check out. confidence is 'high'
    (check_reading found nothing) or 'low' (`problems` says why); there is nothing in between.
    `answered` collects the models that gave a reply, so a caller can tell an unreadable sheet from a
    service that is down."""
    b64 = base64.b64encode(png_bytes).decode()

    best = None
    for model in (usable_engines(mistral_key) if mistral_key else ()):
        if _deadline is not None and time.monotonic() > _deadline:
            break
        try:
            data = _vision_call(b64, model, mistral_key, answered)
            if not data or not data.get("countries"):
                continue
            votes, twice = {}, set()
            for c in data["countries"]:
                code = (c.get("code") or "").upper().strip()
                code = "EL" if code == "GR" else code
                v = (c.get("vote") or "").lower().strip().replace(" ", "_")
                if code not in EU27 or v not in CHOICES:
                    continue
                if votes.get(code, v) != v:
                    twice.add(code)
                votes[code] = v
            printed = _printed_totals(data)
        except Exception as e:
            logger.warning("[COUNCIL-VOTES] vision err %s: %s", model, str(e)[:120])
            continue
        if not votes:
            continue
        rule = data.get("voting_rule")
        problems = check_reading(votes, printed, day, rule)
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
            "printed_totals": printed, "voting_rule": rule, "problems": problems, "qmv": qmv, "model": model,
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
                 "printed_totals": vis["printed_totals"], "voting_rule": vis.get("voting_rule")}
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
