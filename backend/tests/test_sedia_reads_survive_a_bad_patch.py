"""A failed Funding & Tenders page is retried, and never reads as the end of a list.

26 Dec 2026: one bad patch of 502/504 and timeouts failed cascade calls, proposals and partner
search; from the 24th every agency read raised "no notices", and a failed second page would have
returned a short list without a word."""
import io
import json
import sys
from pathlib import Path
from urllib import error

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from scripts import ingest_funding_sedia as sedia  # noqa: E402
from services.scrapers import agency_procurement as ap  # noqa: E402


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _wire(monkeypatch, outcomes):
    """outcomes(page) -> dict (the answer) or an exception to raise."""
    calls = []

    def urlopen(req, timeout=0):
        page = int(req.full_url.split("pageNumber=")[1].split("&")[0])
        calls.append(page)
        out = outcomes(page, len(calls))
        if isinstance(out, Exception):
            raise out
        return _Resp(json.dumps(out).encode())

    monkeypatch.setattr(sedia.urllib_request, "urlopen", urlopen)
    monkeypatch.setattr(sedia.time, "sleep", lambda s: None)
    monkeypatch.setattr(sedia, "_FAILED_IN_A_ROW", 0)
    return calls


def _http(code):
    return error.HTTPError("u", code, "x", {}, io.BytesIO(b"bad gateway"))


def test_a_504_then_an_answer_is_an_answer(monkeypatch):
    calls = _wire(monkeypatch, lambda p, n: _http(504) if n == 1 else {"results": [1]})
    assert sedia.fetch_sedia_page(1) == {"results": [1]}
    assert len(calls) == 2


def test_a_400_is_not_retried(monkeypatch):
    calls = _wire(monkeypatch, lambda p, n: _http(400))
    assert sedia.fetch_sedia_page(1) == {}
    assert len(calls) == 1


def test_after_three_failed_pages_each_page_gets_one_try(monkeypatch):
    calls = _wire(monkeypatch, lambda p, n: TimeoutError("timed out"))
    for _ in range(3):
        sedia.fetch_sedia_page(1)
    assert len(calls) == 9
    sedia.fetch_sedia_page(1)
    assert len(calls) == 10


def test_a_buyer_list_whose_second_page_fails_raises_instead_of_coming_short(monkeypatch):
    _wire(monkeypatch, lambda p, n: {"results": [{"reference": str(i)} for i in range(100)]} if p == 1 else _http(502))
    with pytest.raises(RuntimeError, match="page 2 for eea .* could not be read"):
        ap._ft_buyer_results("eea", "47352390")


def test_a_buyer_with_no_notice_still_says_so(monkeypatch):
    _wire(monkeypatch, lambda p, n: {"results": []})
    with pytest.raises(RuntimeError, match="no eea notices"):
        ap._ft_buyer_results("eea", "47352390")
