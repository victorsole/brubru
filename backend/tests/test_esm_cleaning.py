"""ESM pages: the banner and the press contacts go, the article stays; what is not news is not listed.

The markup is ESM's own (29 Dec 2026), with placeholder people and numbers: the repo is public."""
from datetime import datetime, timezone

import pytest

from scripts import backfill_agency_news_history as walk
from scripts import reclean_esm_bodies as reclean
from services.scrapers import economy_esm as esm

BANNER = ('<div class="region region-notification-banner"><div class="block block-esm-notifications-banner">'
          '<p>Safety measures concerning the Coronavirus COVID-19. Read more about the measures.</p></div></div>')
PROSE = ("<p>The ESM is the lender of last resort for the euro area and stands ready to support its members. "
         "Member states may contact the institution when market access is at risk, and the programme "
         "database records every disbursement made since 2010.</p>") * 3
CARD = ('<div class="section-footer"><div class="field field--name-field-editor"><h3>Contact</h3>'
        '<div class="card_profile_group card_profile_group--contact"><div class="card_profile card_profile--contact">'
        '<div class="card_profile--name"><a href="/profile/x">Alex Example</a></div>'
        '<div class="card_profile--position">Head of Communications</div>'
        '<div class="card_profile--phone">+352 000 000 001</div></div></div></div></div>')
OLD_CONTACTS = ('<div class="nrautowide" id="contacts"><h2>Contacts</h2><div class="nrmodule"><div class="other-details">'
                '<div class="nr-contact-name">Sam Sample</div><div class="nr-contact-tel">+352 000 000 002</div>'
                '<div class="nr-contact-email">s.sample@esm.europa.eu</div></div></div></div>')
JOINT = ("<p><strong>For more information, please contact:</strong><br/>Robin Stand<br/>Manager</p>"
         "<p>Email:<br/>robin@example.org</p><p>DID: +00 00000000</p>")
TYPED = "<p>Contacts</p><p>Kim Placeholder</p><p>Spokesperson</p><p>+352 000 000 003</p><p>k.p@esm.europa.eu</p>"


def _page(tail, body=PROSE, title="Remarks on the euro area at a conference"):
    return (f'<main id="main-content">{BANNER}<article class="node node--type-news"><h1>{title}</h1>'
            f'<div class="section-text">{body}</div>{tail}</article></main>')


@pytest.mark.parametrize("tail", [CARD, OLD_CONTACTS, TYPED, JOINT])
def test_banner_and_contacts_go_and_the_article_stays(tail):
    txt, html = esm.clean_esm("x", _page(tail))
    for gone in ("Safety measures", "+352", "@esm.europa.eu", "Alex Example", "Sam Sample", "Kim Placeholder",
                 "Robin Stand", "@example.org"):
        assert gone not in txt and gone not in html
    assert txt.count("lender of last resort") == 3 and "may contact the institution" in txt


def test_the_word_contacts_inside_an_article_is_not_a_contact_block():
    body = "<p>Contacts</p><p>between the institutions continued all week.</p>" + PROSE
    txt, _ = esm.clean_esm("x", _page("", body))
    assert "continued all week" in txt


def test_a_short_page_keeps_what_it_says_and_the_disclaimer_is_no_article():
    txt, _ = esm.clean_esm("x", _page(CARD, "<p>Start here.</p>", "A short note"))
    assert "Start here." in txt and "+352" not in txt
    gate = _page("", "<p>ESM/EFSF DISCLAIMER Any person who offers or sells securities...</p>" + PROSE, "ESM")
    assert esm.clean_esm("x", gate) == (None, None)


def test_related_content_authors_and_the_publication_disclaimer_stay():
    related = ('<div class="block-further-information-and-related-content"><h3>Further information and related '
               'content</h3><a href="/y">Sailing through new storms.pdf 1.06 MB</a></div>')
    authors = ('<div class="block--view-mode-editor"><h3>Authors</h3><div class="card_profile--wrapper"><div '
               'class="card_profile card_profile--contact"><div class="card_profile--name">Alex Writer</div>'
               '<div class="card_profile--position">Senior Economist</div></div></div></div>'
               '<div class="block--view-mode-copyright_disclaimer">Disclaimer: the views are those of the authors.</div>')
    footer = f'<div class="section-footer">{related}{CARD}</div>'
    txt, html = esm.clean_esm("x", _page(footer + authors, "<p>Presentation at a fireside chat.</p>"))
    for kept in ("Sailing through new storms.pdf", "Further information", "Alex Writer", "Senior Economist",
                 "views are those"):
        assert kept in txt
    for gone in ("Alex Example", "+352", "Contact"):
        assert gone not in txt


@pytest.mark.parametrize("head", ["ESM/EFSF DISCLAIMER", "ESM US QIB INVESTORS DISCLAIMER Basis of access",
                                  "EFSD INVESTORS DISCLAIMER", "DISCLAIMER Basis of access"])
def test_no_investor_disclaimer_is_ever_an_article(head):
    gate = _page("", f"<p>{head}</p><p>Access to these materials is being made available.</p>" + PROSE, "ESM")
    assert esm.clean_esm("x", gate) == (None, None)


def test_a_loose_contact_card_goes_too():
    loose = ('<div class="nrmodule"><div class="nr-contact-name">Sam Sample</div>'
             '<div>Spokesperson for markets</div></div>')
    loose = loose.replace("</div></div>", '</div><div>+00 000 000 009</div></div>')
    txt, html = esm.clean_esm("x", _page(loose + PROSE))   # not at the end: only the card rule reaches it
    assert "Sam Sample" not in txt and "Spokesperson for markets" not in html and "lender of last" in txt


def test_a_signature_with_no_heading_goes_and_an_address_in_the_prose_is_replaced():
    signed = ('<p><strong>Robin Stand</strong><br/>Public Relations Officer<br/>Email: '
              '<a href="mailto:r.stand@example.org">r.stand@example.org</a></p><p><a href="mailto:x@example.org"></a></p>')
    txt, html = esm.clean_esm("x", _page(signed))
    assert "Robin Stand" not in txt and "Public Relations" not in html and "@example.org" not in html
    assert "katex@0.16.11" in esm.clean_esm("x", _page("", PROSE + '<link href="https://c.example/katex@0.16.11/k.css"/>'))[1]
    body = ("<p>Applications go to p.person@example.org or (+00) 000 000 004 before the closing date of the "
            "programme, which the board sets each year.</p>") + PROSE
    txt, html = esm.clean_esm("x", _page("", body))
    assert "@example.org" not in html and "000 000 004" not in txt and "closing date" in txt
    assert txt.count("lender of last resort") == 3


def test_a_pdf_body_is_left_alone():
    assert esm.clean_esm("annual report", "<p>PDF document: x</p>") == ("annual report", "<p>PDF document: x</p>")


def test_what_is_not_news_and_translated_copies_are_not_listed():
    day, other = "2026-05-12", "2026-05-13"
    rows = {"https://a/1": ("Ann Person interviewed by Capital (Bulgaria)", day),
            "https://a/9": ("Ann Person in interview with Ta Nea", "2020-01-01"),
            "https://a/2": ("Ann Person interviewed by Capital (Bulgarian version)", day),
            "https://a/3": ("Ann Person interviewed by Politis (Greek version)", day),     # no English twin
            "https://a/4": ("ESM quiz", day), "https://a/5": ("Test scheduler2", day),
            "https://a/videos-and-photos/6": ("Ann Person at the Eurogroup", day),
            "https://a/7": ("Ann Person interviewed by Capital (Bulgarian version)", other),
            "https://a/8": ("Quizzing the markets: a speech", day)}
    assert sorted(esm.news_only(rows)) == ["https://a/1", "https://a/3", "https://a/8", "https://a/9"]


@pytest.mark.parametrize("english,day,dropped", [
    ("Ann Person in interview with Euro Finance", "2019-03-21", True),       # a day apart, same outlet
    ("Ann Person in interview with Euro Finance", "2019-03-20", False),      # two days
    ("Ann Person speaks at the Euro Finance conference", "2019-03-22", False),   # not an interview
    ("Ann Person in interview with Die Zeit", "2019-03-22", False),          # another outlet
    ("Bo Other in interview with Euro Finance", "2019-03-22", False),        # another person
])
def test_a_translation_is_dropped_only_for_its_own_english_twin(english, day, dropped):
    version = "Ann Person in interview with Euro Finance magazine (German version)"
    rows = {"u/speeches/v": (version, "2019-03-22"), "u/x/e": (english, day),
            "u/x/n": ("Ann Person in interview with Kathimerini", "2018-01-01")}
    assert ("u/speeches/v" not in esm.news_only(rows)) is dropped


def test_the_walk_lists_and_stores_esm_clean(monkeypatch):
    class _Resp:
        def __init__(self, text):
            self.text = text

    card = ('<article class="node--type-news"><h3><a href="/{0}">{1}</a></h3>'
            '<time datetime="2026-01-02T00:00:00Z"></time></article>')
    pages = {0: card.format("a", "A speech") + card.format("q", "ESM quiz")}
    found, _ = walk.listed("esm", get=lambda u: _Resp(pages.get(int(u.split("page=")[1]) if "page=" in u else 0, "")))
    assert [v[0] for v in found.values()] == ["A speech"]
    monkeypatch.setattr(walk.ec, "fetch_detail", lambda url: ("Safety measures", _page(CARD), "html"))
    assert "+352" not in walk.read_item("esm", "u")[0] and "Safety measures" not in walk.read_item("esm", "u")[0]
    assert walk.read_item("eba", "u")[0] == "Safety measures"


def test_the_daily_reader_cleans(monkeypatch):
    class _Resp:
        text = ('<article class="node--type-news"><h3><a href="/a">A speech</a></h3></article>'
                '<article class="node--type-news"><h3><a href="/q">ESM quiz</a></h3></article>')

    monkeypatch.setattr(esm, "http_get", lambda url: _Resp())
    monkeypatch.setattr(esm, "fetch_detail", lambda url: ("Safety measures", _page(OLD_CONTACTS), "html"))
    items = esm.ingest_esm_news(max_pages=1)
    body = items[0].body_txt
    assert [i.title for i in items] == ["A speech"] and "Safety measures" not in body and "lender of last" in body


class _Cursor:
    def __init__(self, rows):
        self.rows, self.sql = rows, []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, rows):
        self.cur, self.commits = _Cursor(rows), 0

    def cursor(self):
        return self.cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


@pytest.mark.parametrize("args,writes", [([], 0), (["--apply"], 1)])
def test_the_stored_rows_are_rewritten_only_on_apply(monkeypatch, tmp_path, args, writes):
    monkeypatch.setattr(reclean, "BACKUPS", tmp_path)
    dirty = (1, "news", "https://a/1", None, "Safety measures concerning the Coronavirus +352 000 000 001", _page(CARD))
    clean_txt, clean_html = esm.clean_esm("x", _page(CARD))
    clean = (2, "news", "https://a/2", None, clean_txt, clean_html)
    conn = _Conn([dirty, clean])
    assert reclean.main(args, conn=conn) == 0
    updates = [p for s, p in conn.cur.sql if s.startswith("UPDATE")]
    assert len(updates) == writes and len(list(tmp_path.iterdir())) == writes
    if writes:
        assert updates[0][3] == 1 and "+352" not in updates[0][0]
    else:
        assert conn.cur.sql[0][0] == "SET TRANSACTION READ ONLY"
