"""EEA procurement: SEDIA notices by EEA's buyer id, plus EEA's own calls for interest.

API audit, 30 Sep 2026 ("Walk · EEA"): the writer was a stub returning [], so
/eea-tenders had never held a row while the Funding & Tenders portal holds 212 EEA
notices. Fixtures are a SEDIA result and EEA's Plone JSON saved that day.
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers import agency_procurement as ap  # noqa: E402
from services.scrapers import economy_common  # noqa: E402
import requests  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "eea"
NOW = datetime(2026, 9, 30, tzinfo=timezone.utc)


def test_notices_come_from_eea_buyer_id_and_are_deduplicated(monkeypatch):
    sedia = ap._sedia_helpers()
    seen = {}
    payload = json.loads((FIX / "sedia_one_notice.json").read_text())

    def fake_page(page, page_size=100, query=None, sort=None, **k):
        seen["query"], seen["sort"] = query, sort
        return payload if page == 1 else {"results": []}
    monkeypatch.setattr(sedia, "fetch_sedia_page", fake_page)
    items = ap._ft_buyer_notices(body_code="eea", buyer_id="47352390", source_kind="eea_ft_notice", now=NOW)
    assert {"terms": {"cftPartyLegalEntityId": ["47352390"]}} in seen["query"]["bool"]["must"]
    assert seen["sort"] == {"field": "identifier", "order": "ASC"}   # paging needs a total order
    assert len(items) == 1                                   # the same notice twice -> one row
    it = items[0]
    assert it.extras["tender_reference"] == "2bf63f5b-712c-4567-9976-a15faa197af0-CN"
    assert it.extras["status"] == "closed"
    assert it.document_date.date().isoformat() == "2023-11-17"
    assert it.extras["deadline"].date().isoformat() == "2023-12-18"
    assert it.public_url.startswith("https://ec.europa.eu/info/funding-tenders/")


def test_eea_own_call_reads_published_date_and_deadline(monkeypatch):
    class _R:
        def raise_for_status(self):
            pass

        def json(self):
            return json.loads((FIX / "plone_experts.json").read_text())
    monkeypatch.setattr(ap, "_EEA_CALLS", {"remunerated-scientific-experts": "work-with-us/x"})
    monkeypatch.setattr(ap.requests, "get", lambda *a, **k: _R())
    items = ap._eea_own_calls(NOW)
    assert len(items) == 1
    it = items[0]
    assert it.document_date.date().isoformat() == "2024-05-14"
    assert it.extras["deadline"].date().isoformat() == "2026-11-10"
    assert it.extras["status"] == "open" and it.extras["tender_reference"] is None
    assert "call for expression of interest" in it.body_txt


def test_no_notices_is_an_error_not_an_empty_route(monkeypatch):
    sedia = ap._sedia_helpers()
    monkeypatch.setattr(sedia, "fetch_sedia_page", lambda *a, **k: {"results": []})
    import pytest
    with pytest.raises(RuntimeError):
        ap._ft_buyer_notices(body_code="eea", buyer_id="47352390", source_kind="eea_ft_notice", now=NOW)


def test_every_source_kind_fits_the_column():
    """economy_items.source_kind is VARCHAR(20). One 21-character label
    ('eea_call_for_interest', 30 Sep 2026) failed the whole 214-row batch."""
    import re
    src = (Path(__file__).resolve().parents[1] / "services" / "scrapers" / "agency_procurement.py").read_text()
    kinds = set(re.findall(r'source_kind="([^"]+)"', src))
    # Known, not yet fixed: 'eurofound_procurement' (21) means Eurofound's two ingestors
    # have never written a row. Recorded for the Eurofound walk (funding rows 41-44);
    # remove it from this set when that walk fixes it.
    known = {"eurofound_procurement"}
    too_long = sorted(k for k in kinds if len(k) > 20)
    assert kinds and set(too_long) <= known, too_long


class _Page:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        raise requests.exceptions.JSONDecodeError("Expecting value", "<!doctype html>", 0)


def test_a_moved_eea_page_keeps_the_portal_notices_and_says_so(monkeypatch):
    economy_common.take_partial_reads()
    monkeypatch.setattr(ap, "_ft_buyer_notices", lambda **kw: ["notice"])
    monkeypatch.setattr(ap.requests, "get", lambda *a, **k: _Page())
    assert ap.ingest_eea_tenders(fetch_bodies=False) == ["notice"]
    assert economy_common.take_partial_reads() == ["EEA's own calls for interest not read (JSONDecodeError)"]


def test_eea_calls_are_read_from_their_new_address_and_keep_their_stored_one(monkeypatch):
    asked = []

    class _Ok:
        def raise_for_status(self):
            pass

        def json(self):
            return {"title": "Remunerated scientific experts", "blocks": {}, "effective": "2024-05-14T15:31:41+00:00"}

    def get(url, **kw):
        asked.append(url)
        return _Ok()

    monkeypatch.setattr(ap.requests, "get", get)
    items = ap._eea_own_calls(NOW)
    assert all("/++api++/en/about/work-with-us/" in u for u in asked) and len(asked) == 2
    assert items[0].public_url == "https://www.eea.europa.eu/en/about/procurement-and-grants/remunerated-scientific-experts"
