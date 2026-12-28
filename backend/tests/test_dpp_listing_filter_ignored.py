"""28 Dec 2026: one variant of the listing address answered the unfiltered newsroom, and a failed read
reported an empty success."""
from types import SimpleNamespace

import pytest

from services.scrapers import dpp
from services.scrapers.economy_common import SourceBlocked, take_partial_reads

PAGE = """
<a href="/news/lead-gunshot-restriction-2026-12-02_en">Commission restricts lead gunshot to protect health</a>
<a href="/news/registry-guidance-2026-11-16_en">Digital Product Passport Registry: guidance available</a>
<a href="/news/dpp-webinar-recording-2026-06-30_en">Recording of the webinar on the standard</a>
"""


def _answer(monkeypatch, status, text=""):
    def raise_for_status():
        if status >= 400:
            raise RuntimeError(f"HTTP {status}")
    monkeypatch.setattr(dpp.requests, "get", lambda *a, **k: SimpleNamespace(
        status_code=status, text=text, raise_for_status=raise_for_status))


def test_only_items_about_the_passport_are_kept_and_the_run_says_so(monkeypatch):
    take_partial_reads()
    _answer(monkeypatch, 200, PAGE)
    got = [i.public_url.rsplit("/", 1)[-1] for i in dpp.ingest_dpp_news()]
    assert got == ["registry-guidance-2026-11-16_en", "dpp-webinar-recording-2026-06-30_en"]
    assert "1 item(s)" in take_partial_reads()[0]


@pytest.mark.parametrize("status,error", [(429, SourceBlocked), (500, RuntimeError)])
def test_a_failed_read_is_not_an_empty_success(monkeypatch, status, error):
    _answer(monkeypatch, status)
    with pytest.raises(error):
        dpp.ingest_dpp_events()


def test_the_listing_is_asked_under_our_own_name():
    assert dpp._HEADERS["User-Agent"].startswith("BrubruBot/")
