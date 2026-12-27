"""The minutes PDF is read by the plain browser; a wall is never parsed as a document."""
from scripts import extract_committee_minutes_pdfs as job
from services.scrapers import parliament_browser as pb


def test_the_pdf_comes_from_the_plain_browser(monkeypatch):
    monkeypatch.setattr(pb, "get_pdf", lambda url: b"%PDF " + url.encode())
    assert job.fetch_pdf("u") == b"%PDF u"


def test_a_run_that_reads_no_pdf_is_degraded():
    from scripts.sync_committee_minutes import pdf_status

    assert pdf_status(5, 0) and pdf_status(0, 0, "no module")
    assert pdf_status(5, 1) is None and pdf_status(0, 0) is None
    assert "walled" in pdf_status(5, 2, walled="202")
