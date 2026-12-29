"""A check page is "/challenge" as a whole path segment; "/challenges-..." is an ordinary page.

29 Dec 2026: the history walk stopped as at a wall on an ESM speech called "challenges-european-recovery"."""
from types import SimpleNamespace

import pytest

from scripts import backfill_agency_news_history as walk
from services.extract import fetcher
from services.scrapers import agency_consultations as ac
from services.scrapers import challenge_guard as guard
from services.scrapers.economy_common import SourceBlocked

ORDINARY = ["https://a.eu/speeches/challenges-european-recovery", "https://a.eu/challenges",
            "https://a.eu/en/challenge-fund"]
CHECKS = ["https://a.eu/challenge", "https://a.eu/challenge?return=x", "https://a.eu/x/challenge/y",
          "https://a.eu/challenge.html", "https://a.eu/cdn-cgi/challenge-platform/h/g"]


def _page(url):
    return SimpleNamespace(status_code=200, headers={}, url=url, text="<html><title>A speech</title></html>")


def _walk_stops(url):
    try:
        walk.paced_get(url, session=SimpleNamespace(get=lambda *a, **k: _page(url)), sleep=lambda s: None)
    except SourceBlocked:
        return True
    return False


READERS = {
    "walk": _walk_stops,
    "walled": lambda url: ac.walled(_page(url)),
    "browser": lambda url: guard._wall(None, url, "<html></html>") is not None,
    "extract": lambda url: fetcher._is_challenge(url, "<a href='/challenges-ahead'>Challenges</a>"),
}


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("url", ORDINARY)
def test_an_ordinary_200_page_is_not_a_wall(reader, url):
    assert not READERS[reader](url)


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("url", CHECKS)
def test_a_check_page_is_still_a_wall(reader, url):
    assert READERS[reader](url)
