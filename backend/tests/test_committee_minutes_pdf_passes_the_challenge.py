"""A minutes PDF behind Parliament's challenge page is read through the browser; a wall is
never parsed as a document (no text had been stored since 3 May 2026)."""
import io

import pytest

from scripts import extract_committee_minutes_pdfs as job
from services.scrapers import waf_browser_fetcher as waf

URL = "https://www.europarl.europa.eu/meetdocs/x.pdf"


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _plain(monkeypatch, body):
    monkeypatch.setattr(job.urllib.request, "urlopen", lambda *a, **k: Resp(body))


def test_a_plain_pdf_needs_no_browser(monkeypatch):
    _plain(monkeypatch, b"%PDF-1.7 x")
    monkeypatch.setattr(waf, "fetch_bytes_isolated", lambda urls, **kw: pytest.fail("browser used"))
    assert job.fetch_pdf(URL).startswith(b"%PDF")


def test_a_challenge_page_is_asked_for_again_in_the_browser(monkeypatch):
    _plain(monkeypatch, b"<!DOCTYPE html>challenge")
    monkeypatch.setattr(waf, "fetch_bytes_isolated", lambda urls, **kw: {urls[0]: (200, b"%PDF-1.7 y", None)})
    assert job.fetch_pdf(URL) == b"%PDF-1.7 y"


def test_a_wall_in_both_raises(monkeypatch):
    _plain(monkeypatch, b"")
    monkeypatch.setattr(waf, "fetch_bytes_isolated", lambda urls, **kw: {urls[0]: (405, b"<html>human?</html>", None)})
    with pytest.raises(ValueError, match="no PDF"):
        job.fetch_pdf(URL)


def test_the_browser_names_itself_as_brubrus_bot(monkeypatch):
    from services.scrapers.user_agent import BOT_UA

    seen = {}
    _plain(monkeypatch, b"challenge")

    def browser(urls, **kw):
        seen.update(kw)
        return {urls[0]: (200, b"%PDF", None)}

    monkeypatch.setattr(waf, "fetch_bytes_isolated", browser)
    job.fetch_pdf(URL)
    assert seen == {"user_agent": BOT_UA}


def test_a_run_that_reads_no_pdf_is_degraded():
    from scripts.sync_committee_minutes import pdf_status

    assert pdf_status(5, 0) and pdf_status(0, 0, "no module")
    assert pdf_status(5, 1) is None and pdf_status(0, 0) is None
