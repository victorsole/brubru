"""One throttled reader for the EP Open Data API (data.europarl.europa.eu/api/v2).

At most one request a second, a descriptive client name, a wait on 429. A 404 or an empty
answer is returned as None so that a caller can tell "nothing there" from a failure,
which raises.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://data.europarl.europa.eu/api/v2"
DISTRIBUTION = "https://data.europarl.europa.eu/distribution"
USER_AGENT = "brubru-api-sync/1.0 (+https://brubru.beresol.eu)"
_MIN_INTERVAL = 1.05
_last = 0.0


def get_bytes(url: str, accept: str = "*/*", attempts: int = 4) -> bytes | None:
    """The body at `url`; None when there is nothing there (404 or 204)."""
    global _last
    for n in range(attempts):
        wait = _MIN_INTERVAL - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                if r.status == 204:
                    return None
                return r.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if n == attempts - 1 or exc.code not in (429, 500, 502, 503, 504):
                raise
            retry = exc.headers.get("Retry-After") if exc.headers else None
            time.sleep(min(int(retry), 320) if retry and retry.isdigit() else 5 * (n + 1))
        except (urllib.error.URLError, TimeoutError):
            if n == attempts - 1:
                raise
            time.sleep(5 * (n + 1))
    return None


def get_data(path: str, **params) -> list[dict]:
    """The `data` list of one API answer ([] when there is none)."""
    params.setdefault("format", "application/ld+json")
    raw = get_bytes(f"{API}{path}?{urllib.parse.urlencode(params)}", accept="application/ld+json")
    return (json.loads(raw).get("data") or []) if raw else []


def list_all(path: str, limit: int = 500, **params) -> list[dict]:
    """Every item of a list, paged with limit/offset until a short page; duplicates dropped."""
    seen, offset = {}, 0
    while True:
        rows = get_data(path, limit=limit, offset=offset, **params)
        for row in rows:
            seen[row.get("identifier") or row.get("activity_id") or row.get("id")] = row
        if len(rows) < limit:
            return list(seen.values())
        offset += limit
