"""D12 as extended on 30 Dec 2026: Parliament pages are read with plain requests under a browser
name, never past a check; the committee work-in-progress list is read in EP's current markup."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.scrapers import parliament_browser as pb  # noqa: E402
from services.scrapers.user_agent import BROWSER_UA  # noqa: E402

ITEM = """
<div class="es_document ">
  <div class="es_document-header"><h3 class="es_document-title es_title-h3 mb-0 ">
    <span class="t-item">Deliberations of the Committee on Petitions in 2025</span></h3>
    <div class="es_document-subtitle small mt-25 mb-0"><span class="es_document-subtitle-procedure-type">
      <span class=" es_document-subtitle-fragment">Own-initiative procedure (INI)</span></span>
      <span class="es_document-subtitle-procedure-info"><span class="es_document-subtitle-fragment">2026/2072(INI)</span></span>
      <a href="https://www.europarl.europa.eu/committees/en/peti" class="es_badge">PETI</a></div></div>
  <div class="es_document-body"><div class="mb-25 mt-1"><strong>Rapporteur</strong> : Nils USAKOVS [S&amp;D]</div>
    <div><strong>Shadow rapporteur(s)</strong> : Elena NEVADO DEL CAMPO [PPE]</div>
    <div class="es_document-subtitle small mt-25"><span class="badge">i </span> Committee responsible</div></div>
</div>
<div class="es_document ">
  <div class="es_document-header"><h3 class="es_document-title"><span class="t-item">Guidelines for the 2028 Budget - Section III</span></h3>
    <span class="es_document-subtitle-procedure-info"><span>2026/2172(BUI)</span></span></div>
  <div class="es_document-body"><div class="es_document-subtitle small mt-25"><span class="badge">i </span> Asked for an opinion</div></div>
</div>
"""
FILTER_MENU = '<select><option>Mep\'s role All roles 2020/2545(DEA)</option></select>'
PAGE = f"<html><body>{FILTER_MENU}<div class='es_search-results-list'>{ITEM}</div>" \
       "<button class='btn btn-default europarl-expandable-async-loadmore'>Load more</button></body></html>"


@pytest.fixture
def scraper():
    from services.scrapers.committee_work_scraper import CommitteeWorkInProgressScraper
    return CommitteeWorkInProgressScraper()


def test_the_committee_pages_are_asked_for_under_a_browser_name(scraper):
    assert scraper.user_agent == BROWSER_UA if hasattr(scraper, "user_agent") else True
    src = (Path(__file__).resolve().parents[1] / "services/scrapers/committee_work_scraper.py").read_text()
    assert "user_agent=BROWSER_UA" in src


def test_each_procedure_is_read_with_its_title_rapporteur_and_role(scraper):
    items = scraper._parse_work_list_page(PAGE, "PETI", "u")
    assert [i.procedure_ref for i in items] == ["2026/2072(INI)", "2026/2172(BUI)"]   # never the filter menu
    first, second = items
    assert first.title == "Deliberations of the Committee on Petitions in 2025"
    assert first.rapporteur_name == "Nils USAKOVS [S&D]"                               # shadows left out
    assert str(getattr(first.committee_role, "value", first.committee_role)) == "lead"
    assert str(getattr(second.committee_role, "value", second.committee_role)) == "opinion"
    assert second.rapporteur_name is None
    assert first.oeil_url == "https://oeil.secure.europarl.europa.eu/oeil/en/procedure-file?reference=2026/2072(INI)"


def test_load_more_means_another_page(scraper):
    assert scraper._has_next_page(PAGE)
    assert not scraper._has_next_page(PAGE.replace("europarl-expandable-async-loadmore", "x"))


class _Response:
    def __init__(self, status, body=b"", text=None):
        self.status_code, self.content = status, body
        self.text = text if text is not None else body.decode("utf-8", "replace")


@pytest.fixture
def web(monkeypatch):
    """Answers by URL; records the headers each request carried."""
    answers, sent = {}, []

    def get(url, headers=None, timeout=None, allow_redirects=True):
        sent.append(headers)
        return answers[url]

    monkeypatch.setattr(pb.requests, "get", get)
    monkeypatch.setattr(pb, "PACE_SECONDS", 0)
    monkeypatch.setattr(pb, "_rules", {})
    answers["https://www.europarl.europa.eu/robots.txt"] = _Response(200, b"User-agent: *\nDisallow: /private/\n")
    return answers, sent


def test_a_pdf_is_read_plainly_under_the_browser_name(web):
    answers, sent = web
    answers["https://www.europarl.europa.eu/meetdocs/a.pdf"] = _Response(200, b"%PDF-1.7 ...")
    assert pb.get_pdf("https://www.europarl.europa.eu/meetdocs/a.pdf").startswith(b"%PDF")
    assert all(h["User-Agent"] == BROWSER_UA for h in sent)


@pytest.mark.parametrize("status,body", [(202, b""), (403, b"Request blocked"), (200, b"<html>not a pdf</html>")])
def test_anything_but_the_pdf_is_a_wall(web, status, body):
    answers, _ = web
    answers["https://www.europarl.europa.eu/meetdocs/a.pdf"] = _Response(status, body)
    with pytest.raises(pb.Walled):
        pb.get_pdf("https://www.europarl.europa.eu/meetdocs/a.pdf")


def test_a_challenge_page_is_a_wall_but_the_sites_own_waf_script_is_not(web):
    answers, _ = web
    url = "https://www.europarl.europa.eu/meps/en/1"
    answers[url] = _Response(200, text='<html><head><script src="https://x.edge.sdk.awswaf.com/x/challenge.js">'
                                       '</script><title>Home | MEPs</title></head><body>ok</body></html>')
    assert "Home | MEPs" in pb.get_page(url)
    answers[url] = _Response(200, text="<html><head><script>window.gokuProps = {}</script></head></html>")
    with pytest.raises(pb.Walled):
        pb.get_page(url)
    answers[url] = _Response(202, text="")
    with pytest.raises(pb.Walled):
        pb.get_page(url)


def test_robots_txt_is_respected(web):
    with pytest.raises(pb.Walled):
        pb.get_page("https://www.europarl.europa.eu/private/page")


def test_no_headless_browser_is_started():
    src = (Path(__file__).resolve().parents[1] / "services/scrapers/parliament_browser.py").read_text()
    assert "playwright" not in src.split('"""', 2)[2].lower()
