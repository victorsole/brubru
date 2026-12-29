"""Old numbers of Catalan law pages (bug B181, 29 Dec 2026).

Until 29 Dec 2026, 9,656 decisions, directives and recommendations were published as if they were regulations:
Decision (EU) 2015/810 was served as 32015R0810. Saved links and clients still ask for those numbers.
Before 2015 each kind of act had its own numbering, so 3,629 of the old numbers are a real, different law (32006R0217
is a regulation of 2006), checked one by one at the Publications Office on 29 Dec 2026. There we never serve the other
act: we only say which number it has.
The list is fixed: data/catalan_renumbered.csv. Nothing is derived from the letter.
"""
import csv
import functools
import pathlib
from typing import Optional, Tuple

_LIST = pathlib.Path(__file__).resolve().parents[1] / "data" / "catalan_renumbered.csv"


@functools.lru_cache(maxsize=1)
def _pairs() -> dict:
    with open(_LIST, encoding="utf-8", newline="") as f:
        return {r["old"]: (r["new"], r["old_is_another_law"] == "1") for r in csv.DictReader(f)}


def renumbered(celex: str) -> Optional[Tuple[str, bool]]:
    """(right number, whether the old number is another law), or None when the number was never changed."""
    return _pairs().get(celex)


def current_number(celex: str) -> str:
    """The number to look up: the right one for a retired number, the same one otherwise."""
    hit = renumbered(celex)
    return hit[0] if hit and not hit[1] else celex
