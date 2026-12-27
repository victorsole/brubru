"""Ask Cellar the same question until the answer stops changing.

The Publications Office SPARQL endpoint answers one query with different row counts
from one call to the next, with a plain 200 and no warning header (27 December 2026:
the same November case-law query returned 189, 207, 218 and 218 rows in four seconds).
A single answer is therefore only a lower bound. `union_select` sends the query at
least three times, keeps the union, and accepts it only when the union's size was
returned by at least two of the runs.

The stop rule can accept a short answer. On 27 Dec 2026 Cellar gave November's proposals as 43
rows or 44, about half the time each, the same query, one date on the missing work (52025PC0714):
three short answers in a row look settled. No query change helps. So a backfill and a weekly
reconcile read their whole span twice (`read_passes`), and the reconcile reports what it finds.

Absence from a result is never proof that something was withdrawn: confirm one item
by its resource URI (`confirm_uris`) before acting on it.
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request

ENDPOINT = "https://publications.europa.eu/webapi/rdf/sparql"
MAX_REQUEST_BYTES = 7000   # the endpoint refuses over 8 KB once encoded (403)
PACE_SECONDS = 1.1
USER_AGENT = "BrubruBot/1.0 (+https://brubru.beresol.eu)"

PREFIXES = (
    "PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>\n"
    "PREFIX cmr: <http://publications.europa.eu/ontology/cdm/cmr#>\n"
    "PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>\n"
    "PREFIX owl: <http://www.w3.org/2002/07/owl#>\n"
)


class CellarError(RuntimeError):
    """Cellar did not give an answer that can be trusted."""


class UnstableAnswer(CellarError):
    """No two runs returned the whole union. `rows` holds the union seen: a lower bound,
    safe to add from, never safe to remove from."""

    def __init__(self, message: str, rows: list | None = None):
        super().__init__(message)
        self.rows = rows or []


def post_query(query: str, timeout: int = 120) -> list[dict]:
    """One request, one answer. Raises CellarError on anything but a result set."""
    data = urllib.parse.urlencode(
        {"query": query, "format": "application/sparql-results+json"}).encode()
    if len(data) > MAX_REQUEST_BYTES:
        raise CellarError(f"request is {len(data)} bytes, over the {MAX_REQUEST_BYTES} byte limit")
    req = urllib.request.Request(ENDPOINT, data=data, headers={
        "User-Agent": USER_AGENT, "Accept": "application/sparql-results+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read())
        return [{k: v["value"] for k, v in row.items()} for row in payload["results"]["bindings"]]
    except Exception as exc:  # noqa: BLE001 - every failure is the same to a caller
        raise CellarError(f"{type(exc).__name__}: {str(exc)[:200]}") from exc


_last_request: float | None = None   # shared by every union and lookup in this process


def _paced(ask, query: str, pause: float, sleep) -> list[dict]:
    """One request, no sooner than `pause` after the previous one ended, whoever sent it."""
    global _last_request
    if _last_request is not None:
        wait = _last_request + pause - time.monotonic()
        if wait > 0:
            sleep(wait)
    try:
        return ask(query)
    finally:
        _last_request = time.monotonic()


def union_select(query: str, keys: tuple[str, ...] | str, *, min_runs: int = 3, max_runs: int = 20,
                 ask=post_query, pause: float = PACE_SECONDS, sleep=None) -> list[dict]:
    """The union of at least `min_runs` identical runs, keyed by `keys`.

    Stops once at least `min_runs` have run and either two of them returned as many rows as the
    union holds, or the last five added nothing (when rows alternate between answers no
    single run ever holds them all). Raises UnstableAnswer after `max_runs`.
    """
    sleep = sleep or time.sleep
    keys = (keys,) if isinstance(keys, str) else tuple(keys)
    union: dict[tuple, dict] = {}
    sizes: list[int] = []
    failures = 0
    quiet = 0
    for run in range(1, max_runs + 1):
        try:
            rows = _paced(ask, query, pause, sleep)
        except CellarError:
            failures += 1
            if failures > 2:
                raise
            sleep(pause * 5)
            continue
        found = {tuple(r.get(k) for k in keys): r for r in rows}
        sizes.append(len(found))
        added = found.keys() - union.keys()
        for key, row in found.items():
            union.setdefault(key, row)
        quiet = 0 if added else quiet + 1
        if run >= min_runs and (sum(s == len(union) for s in sizes) >= 2 or quiet >= 5):
            return list(union.values())
    raise UnstableAnswer(f"union {len(union)} after runs of {sizes}", list(union.values()))


def read_passes(read, passes: int) -> dict:
    """`read()` (key -> row dict) run `passes` times: every key any pass saw, empty fields filled
    from the later ones."""
    merged: dict = {}
    for _ in range(passes):
        for key, row in read().items():
            held = merged.setdefault(key, row)
            if held is not row:
                for field, value in row.items():
                    if value and not held.get(field):
                        held[field] = value
    return merged


def confirm_uris(celexes, *, ask=post_query, pause: float = PACE_SECONDS, sleep=None,
                 batch: int = 60) -> set[str]:
    """The CELEX numbers Cellar resolves by resource URI (the reliable lookup)."""
    sleep = sleep or time.sleep
    celexes = sorted(set(celexes))
    found: set[str] = set()
    for i in range(0, len(celexes), batch):
        values = " ".join(f"<http://publications.europa.eu/resource/celex/{c}>" for c in celexes[i:i + batch])
        rows = union_select(PREFIXES + f"SELECT ?s WHERE {{ VALUES ?s {{ {values} }} ?w owl:sameAs ?s }}",
                            "s", ask=ask, pause=pause, sleep=sleep, max_runs=6)
        found |= {r["s"].rsplit("/", 1)[-1] for r in rows}
    return found
