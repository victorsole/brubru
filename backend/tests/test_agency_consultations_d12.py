"""D12: the agency consultation readers use our own name and never pass a human check."""
import sys
from types import SimpleNamespace

import pytest

from scripts import fetch_agency_consultation_text as pages
from services.scrapers import agency_consultations as ac
from services.scrapers.economy_common import SourceBlocked

CHECK = "<!doctype html><html><head><title>Client Challenge</title></head></html>"


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(ac.time, "sleep", lambda s: None)
    ac._last.clear()


def _web(monkeypatch, answer):
    asked = []

    def get(url, headers=None, timeout=None):
        asked.append((url, headers["User-Agent"]))
        status, body = answer(url)
        return SimpleNamespace(status_code=status, text=body)
    monkeypatch.setattr(ac.requests, "get", get)
    return asked


def _easa_page(*slugs):
    base = "/en/document-library/product-certification-consultations/"
    return "".join(f'<h3><a href="{base}{s}">A consultation paper about {s} systems</a></h3>' for s in slugs)


def test_we_say_who_we_are_and_a_newsletter_captcha_is_not_a_check(monkeypatch):
    asked = _web(monkeypatch, lambda u: (200, '<form><input name="captcha_sid"></form>'))
    assert ac._fetch("https://www.acer.europa.eu/x")
    assert asked[0][1].startswith("BrubruBot/") and "Mozilla" not in asked[0][1]


@pytest.mark.parametrize("answer", [(200, CHECK), (403, "no"), (202, ""), (200, "<title>Azure WAF</title>")])
def test_a_check_or_refusal_is_blocked(monkeypatch, answer):
    _web(monkeypatch, lambda u: answer)
    with pytest.raises(SourceBlocked):
        ac._fetch("https://www.easa.europa.eu/x")


def test_easa_stops_at_the_check_keeps_what_it_read_and_uses_no_browser(monkeypatch, capsys):
    import services.scrapers.eu_agency_listing as listing
    monkeypatch.setattr(listing, "ingest_browser", lambda *a, **k: pytest.fail("a browser was used"))
    asked = _web(monkeypatch, lambda u: (200, _easa_page("engine", "cargo")) if u.endswith("page=0") else (200, CHECK))
    items = ac.ingest_easa_consultations()
    assert len(items) == 2 and len(asked) == 2          # the second path is not asked after a check
    assert "[SYNC_STATUS] degraded: easa consultations" in capsys.readouterr().out


@pytest.mark.parametrize("ingest", [ac.ingest_easa_consultations, ac.ingest_era_consultations,
                                    ac.ingest_berec_consultations, ac.ingest_eiopa_consultations,
                                    ac.ingest_eba_consultations, ac.ingest_srb_consultations,
                                    ac.ingest_echa_consultations])
def test_a_listing_behind_a_check_is_never_an_empty_answer(monkeypatch, ingest):
    _web(monkeypatch, lambda u: (200, CHECK))
    with pytest.raises(SourceBlocked):
        ingest()


def test_a_berec_page_behind_a_check_is_not_stored_as_closed(monkeypatch, capsys):
    card = ('<article class="open-consultation-content"><h3>Public consultation on a draft report {n}</h3>'
            '<a href="/en/public-consultations-calls-for-inputs/{n}">x</a></article>')
    asked = _web(monkeypatch, lambda u: (200, card.format(n=1) + card.format(n=2))
                 if u.endswith("calls-for-inputs") else (403, ""))
    assert ac.ingest_berec_consultations() == []
    assert len(asked) == 2                               # one refused page, no second try
    assert "[SYNC_STATUS] degraded: berec" in capsys.readouterr().out


def test_requests_to_one_host_are_paced(monkeypatch):
    _web(monkeypatch, lambda u: (200, ""))
    waits = []
    monkeypatch.setattr(ac.time, "sleep", waits.append)
    monkeypatch.setattr(ac.time, "monotonic", lambda: 100.0)
    for url in ("https://a.europa.eu/1", "https://a.europa.eu/2", "https://b.europa.eu/1",
                "https://www.easa.europa.eu/1", "https://www.easa.europa.eu/2"):
        ac._fetch(url)
    assert [round(w, 1) for w in waits] == [1.1, 5.0]


class _Engine:
    def __init__(self, rows):
        self.rows = rows

    def connect(self):
        return self

    begin = connect

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, stmt, params=None):
        rows = self.rows

        class R:
            rowcount = 1

            def __iter__(self):
                return iter(rows)

            def scalar_one(self):
                return len(rows)
        return R()


def test_a_walled_text_page_is_reported_and_its_host_left_alone(monkeypatch, capsys):
    rows = [SimpleNamespace(id=n, source_body="echa", portal_url=f"https://echa.europa.eu/{n}", is_new=True)
            for n in (1, 2)]
    asked = []

    def urlopen(req, timeout=None, context=None):
        asked.append(req.get_header("User-agent"))

        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return CHECK.encode()
        return Resp()
    monkeypatch.setattr(pages, "create_engine", lambda *a, **k: _Engine(rows))
    monkeypatch.setattr(pages, "_db_url", lambda: "x")
    monkeypatch.setattr(pages.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(pages.time, "sleep", lambda s: None)
    monkeypatch.setitem(sys.modules, "playwright", None)   # any browser use would fail loudly
    monkeypatch.setattr(sys, "argv", ["x", "--apply"])
    assert pages.main() == 0
    out = capsys.readouterr().out
    assert len(asked) == 1 and asked[0].startswith("BrubruBot/")
    assert "[SYNC_STATUS] degraded: 2 consultation page(s)" in out and "browser" not in out


def test_echa_is_read_without_a_browser(monkeypatch):
    import services.scrapers.waf_browser_fetcher as waf
    monkeypatch.setattr(waf, "WafBrowserFetcher", lambda *a, **k: pytest.fail("a browser was used"))
    asked = _web(monkeypatch, lambda u: (200, '<dt>CLH</dt><dd><a href="/x">3</a> 01/12/2026 to 31/01/2027</dd>'))
    [item] = ac.ingest_echa_consultations()
    assert item.title == "CLH consultations" and asked[0][1].startswith("BrubruBot/")
