"""27 Dec 2026, census of the F&T portal's open notices against the rows held: ETF, ECDC, EUDA and
EEAS had open notices their own page did not give us."""
import asyncio
from datetime import datetime, timezone

import pytest
import requests

from services.scrapers import agency_procurement as ap
from services.scrapers import economy_common, economy_eeas
from services.scrapers.economy_common import Item, SourceBlocked


def _notice(uuid, ref, *, deadline="2099-02-08T00:00:00.000+0000", status="31094502", title=None,
            suffix="CN", procedure=None):
    md = {"identifier": [f"{uuid}-{suffix}"], "callIdentifier": [ref], "title": [title or f"Call {ref}"],
          "status": [status], "deadlineDate": [deadline]}
    if procedure:
        md["procedureType"] = [procedure]
    return {"metadata": md}


def _own(title="Own row", *, ref=None, url="https://www.etf.europa.eu/en/about/procurement/x", body=""):
    return Item(body_code="etf", item_type="tender", title=title, public_url=url, body_txt=body,
                summary=title, source_kind="etf_procurement", guid=ref or url, extras={"tender_reference": ref})


@pytest.fixture
def portal(monkeypatch):
    economy_common.take_partial_reads()
    notices = []
    monkeypatch.setattr(ap, "_ft_buyer_results", lambda body, buyer: notices)
    monkeypatch.setattr(ap, "_held_rows", lambda body: [])
    return notices


def _added(own, **kw):
    out = ap.with_portal_notices("etf", lambda: list(own), **kw)
    assert out[:len(own)] == own
    return [i.extras["tender_reference"] for i in out[len(own):]]


def test_an_open_notice_the_page_lacks_is_added_under_the_buyers_reference(portal):
    portal.append(_notice("11111111aa", "ETF/2099/OP/0001"))
    out = ap.with_portal_notices("etf", lambda: [_own()])
    assert [i.extras["tender_reference"] for i in out[1:]] == ["ETF/2099/OP/0001"]
    assert out[1].source_kind == "etf_ft_notice" and out[1].item_type == "tender"
    assert economy_common.take_partial_reads() == []


@pytest.mark.parametrize("own", [
    _own(ref="ETF/2099/OP/0001"),
    _own(url="https://ec.europa.eu/portal/tender-details/11111111aa-CN"),
    _own(body="See https://ec.europa.eu/portal/tender-details/11111111aa-CN"),
    _own("Big data analytics for skills intelligence"),
], ids=["reference", "url", "link in the text", "title"])
def test_a_notice_the_page_already_lists_is_not_added_again(portal, own):
    portal.append(_notice("11111111aa", "ETF/2099/OP/0001", title="Big data analytics for skills intelligence"))
    assert _added([own]) == []


def test_closed_and_pre_2019_notices_stay_out(portal):
    portal.append(_notice("22222222bb", "ETF/2099/OP/0002", status="31094503"))
    portal.append(_notice("33333333cc", "ETF/2018/OP/0003", deadline="2018-02-08T00:00:00.000+0000"))
    assert _added([_own()]) == []


def test_a_route_of_calls_takes_only_calls_and_a_route_of_tenders_only_tenders(portal):
    portal.append(_notice("44444444dd", "EIGE/2099/CEI/0001", procedure=ap._FT_EOI_PROCEDURE))
    portal.append(_notice("55555555ee", "EIGE/2099/OP/0001"))
    refs = lambda kind: [i.extras["tender_reference"] for i in ap.with_portal_notices(
        "eige", lambda: [_own()], item_type=kind, split_eoi=True)[1:]]
    assert refs("eoi_call") == ["EIGE/2099/CEI/0001"] and refs("tender") == ["EIGE/2099/OP/0001"]


@pytest.mark.parametrize("error", [SourceBlocked("procurement page: HTTP 403"),
                                   requests.HTTPError("403", response=type("R", (), {"status_code": 403})())])
def test_a_refused_page_is_named_and_the_portal_still_read(portal, error):
    portal.append(_notice("11111111aa", "ETF/2099/OP/0001"))

    def refused():
        raise error

    assert len(ap.with_portal_notices("etf", refused)) == 1
    note = economy_common.take_partial_reads()
    assert len(note) == 1 and note[0].startswith("ETF's own procurement page is refused")


def test_another_fault_on_the_page_is_not_swallowed(portal):
    def broken():
        raise requests.HTTPError("500", response=type("R", (), {"status_code": 500})())

    with pytest.raises(requests.HTTPError):
        ap.with_portal_notices("etf", broken)


def test_a_page_that_lists_nothing_is_said_even_when_the_portal_fills_the_list(portal):
    portal.append(_notice("11111111aa", "ETF/2099/OP/0001"))
    assert len(ap.with_portal_notices("etf", lambda: [])) == 1
    assert "ETF's own procurement page listed no tender" in economy_common.take_partial_reads()[0]


def test_a_portal_that_cannot_be_read_keeps_the_pages_rows_and_says_so(monkeypatch):
    economy_common.take_partial_reads()

    def down(body, buyer):
        raise RuntimeError("SEDIA page 1 could not be read")

    monkeypatch.setattr(ap, "_ft_buyer_results", down)
    own = [_own()]
    assert ap.with_portal_notices("etf", lambda: own) == own
    assert "the F&T portal could not be read" in economy_common.take_partial_reads()[0]


@pytest.mark.parametrize("reader,body,kind", [
    (ap.ingest_etf_tenders, "etf", "tender"), (ap.ingest_ecdc_tenders, "ecdc", "tender"),
    (ap.ingest_eurojust_tenders, "eurojust", "tender"), (ap.ingest_euda_tenders, "euda", "tender"),
    (ap.ingest_echa_tenders, "echa", "tender"), (ap.ingest_echa_calls, "echa", "eoi_call"),
    (ap.ingest_eige_tenders, "eige", "tender"), (ap.ingest_eige_calls, "eige", "eoi_call"),
    (economy_eeas.ingest_eeas_tenders, "eeas", "tender"),
])
def test_every_short_route_reads_both(monkeypatch, reader, body, kind):
    asked = []
    monkeypatch.setattr(ap, "with_portal_notices",
                        lambda b, read_own, *, item_type="tender", split_eoi=False: asked.append((b, item_type)) or [])
    reader(fetch_bodies=False)
    assert asked == [(body, kind)] and body in ap._UNION_BUYER_IDS


def test_a_pre_2019_notice_stays_out_even_if_the_portal_calls_it_open(portal, monkeypatch):
    """The retention rule, on its own: the portal's label must not bring a deleted row back."""
    old = _own("A 2017 procedure still labelled open", ref="66666666ff-CN")
    old.document_date = datetime(2017, 3, 1, tzinfo=timezone.utc)
    old.extras.update(status="open", deadline=None)
    monkeypatch.setattr(ap, "_ft_notice_items", lambda *a, **kw: [old])
    assert _added([_own()]) == []


_TITLE = "Secure destruction of classified IT material and documents"


@pytest.mark.parametrize("held,added", [
    ((None, "https://x/a", "Another name altogether", "Ref: EEAS/2099/OP/0001", None), False),  # no reference, names it
    ((None, "https://x/a", _TITLE, "card only", "open"), False),                                # an open row, same title
    ((None, "https://x/a", _TITLE, "card only", "closed"), True),       # an old round with the same title
    (("EEAS/2099/OP/0001", "https://x/a", _TITLE, "", "open"), True),   # same reference: the upsert merges them
], ids=["names the reference", "open same title", "closed same title", "same reference"])
def test_a_row_the_page_dropped_is_not_written_a_second_time(portal, monkeypatch, held, added):
    monkeypatch.setattr(ap, "_held_rows", lambda body: [held])
    portal.append(_notice("77777777aa", "EEAS/2099/OP/0001", title=_TITLE))
    out = ap.with_portal_notices("eeas", lambda: [_own("Something else entirely on the page")])
    assert (len(out) == 2) is added


def test_the_held_rows_read_leaves_portal_rows_out(monkeypatch):
    import core.database
    seen = []

    class Session:
        def execute(self, sql, params):
            seen.append((str(sql), params))
            return type("R", (), {"all": lambda self: []})()

        def close(self):
            pass

    monkeypatch.setattr(core.database, "SessionLocal", Session)
    assert ap._held_rows("eeas") == []
    assert "NOT LIKE '%\\_ft\\_notice'" in seen[0][0] and seen[0][1] == {"b": "eeas"}
