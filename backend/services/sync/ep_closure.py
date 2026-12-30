"""The European Parliament's own planned closures (Victor, 30 Dec 2026).

Over the end-of-year holidays data.europarl.europa.eu (EP Open Data) and
emeeting.europarl.europa.eu answer every request with HTTP 503 and a page titled
"Planned holiday closure" that says when they are back ("available again from
4 January 2027" in December 2026). Every job that reads them failed twice in a row, the
cron dispatcher exited 1 and Railway mailed "Deployment crashed" after each run.

A job named in SOURCES is not started while its host shows that page: the run is recorded
`skipped`, with EP's own words for when the service is back. Anything else (a 503 without
that page, a timeout, a 403, a refused connection) is NOT a closure: the job runs as before,
so a real failure still goes red. Nothing is assumed from the calendar: the host is asked
each time, and the answer is kept for a few minutes in this process only.
"""
from __future__ import annotations

import html
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from services.scrapers.user_agent import BOT_UA

OPEN_DATA = "https://data.europarl.europa.eu/api/v2/meps/show-current?format=application%2Fld%2Bjson&limit=1"
EMEETING = ("https://emeeting.europarl.europa.eu/emeeting/ecomback/ws/EMeetingRESTService/events"
            "?language=en&reference=PECH")

# Jobs whose whole work is a read of EP Open Data or eMeeting (the ones that failed on every
# run of 29-30 Dec 2026 with EP's closure page). A job that also reads other sources is not
# listed: it handles the closure itself (scripts/snapshot_live_registers.py).
SOURCES = {
    **{key: OPEN_DATA for key in (
        "ep_opinions", "ep_external_documents", "ep_amendments",
        "texts_adopted_bodies", "texts_adopted_final_votes", "texts_adopted_procedures", "texts_submitted",
        "parl_questions", "parl_question_text", "parl_question_answers",
        "mep_declaration_documents", "check_meps_reports",
    )},
    "ep_emeeting": EMEETING,
}

_TTL = 600
_cache: dict = {}

try:
    import certifi
    _CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:  # noqa: BLE001 -- the system's own store, then
    _CTX = ssl.create_default_context()


def reading(status: int, body: str, host: str) -> Optional[str]:
    """EP's closure in plain words, or None when this answer is not EP's closure page."""
    if status != 503 or "Planned holiday closure" not in (body or ""):
        return None
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<(script|style).*?</\1>", " ", body))).split())
    back = re.search(r"available again from ([^.]{3,40})\.", text)
    when = f"back from {back.group(1)}, it says" if back else "no reopening date given"
    return f"{host} is closed for the European Parliament's planned holiday closure ({when}); not run"


def _ask(url: str) -> Optional[str]:
    host = urllib.parse.urlparse(url).hostname or url
    request = urllib.request.Request(url, headers={"User-Agent": BOT_UA, "Accept-Language": "en"})
    try:
        with urllib.request.urlopen(request, timeout=20, context=_CTX):
            return None                        # it answers: not closed
    except urllib.error.HTTPError as e:
        try:
            body = e.read(50_000).decode("utf-8", "replace")
        except Exception:                      # noqa: BLE001
            body = ""
        return reading(e.code, body, host)
    except Exception:                          # noqa: BLE001 -- not a closure: let the job run and say what it meets
        return None


def closed(key: str) -> Optional[str]:
    """Why job `key` must not run now (EP's closure page is up), or None."""
    url = SOURCES.get(key)
    return closed_url(url) if url else None


def closed_url(url: str) -> Optional[str]:
    now = time.monotonic()
    hit = _cache.get(url)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    why = _ask(url)
    _cache[url] = (now, why)
    return why
