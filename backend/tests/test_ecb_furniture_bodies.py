"""B243: the ECB's press pages put their list of other items before <main>."""
from scripts import backfill_agency_news_history as backfill
from scripts import refetch_ecb_furniture_bodies as refetch
from services.news.page_widgets import is_site_furniture
from services.scrapers import economy_ecb
from services.scrapers.economy_common import extract_html

PROSE = ("The Governing Council today decided to raise the three key ECB interest rates by 25 basis points, "
         "so that inflation stabilises at its target in the medium term. ") * 6
# The shape of an ECB press page: menus, then one wrapper holding the aside and <main>.
PAGE = f"""<html><body>
<a>Skip to:</a><div id="menu">Skip to navigation</div>
<div id="main-wrapper">
  <aside><div class="related-publications"><h2>You may also be interested in:</h2>
    <p>11 June 2026</p><p>Monetary policy statement</p><p>30 April 2026</p><p>Economic Bulletin</p></div></aside>
  <main><div class="title"><h1>Monetary policy decisions</h1></div><div class="section"><p>11 June 2026</p>
    <p>{PROSE}</p></div></main>
</div>
<div class="filler">{"<p>Our website uses cookies to remember your preferences.</p>" * 3}{"<p>More</p>" * 2000}</div>
</body></html>"""

FURNITURE = ("Skip to:\nSkip to\nnavigation\nSkip to\ncontent\nANYTIME\nPAST MONTH\nSearch Options\n"
             "Our website uses cookies\nWe use functional cookies to store user preferences\n") * 8


def test_the_article_is_read_when_the_other_items_come_before_main():
    text, html = extract_html(PAGE)
    assert "raise the three key ECB interest rates" in text
    assert "You may also be interested" not in text
    assert not is_site_furniture(text)


def test_the_guard_knows_menus_from_prose():
    assert is_site_furniture(FURNITURE)
    assert is_site_furniture("Our website uses cookies\nWe use cookies to store preferences.\nAccept\nRefuse")
    assert not is_site_furniture(PROSE + "\nOur website uses cookies")          # EDA articles end so
    assert is_site_furniture("\n".join(["Latest news", "Events", "Contacts"] * 10))
    assert not is_site_furniture(PROSE)
    # a text about cookies, the banner quoted in it: short in one paragraph, and long, every line about cookies
    assert not is_site_furniture('The EDPS finds that a banner reading "Our website uses cookies" is not consent.')
    assert not is_site_furniture("\n".join(["Our website uses cookies is the usual wording of a cookie banner."] * 40))
    assert not is_site_furniture("Monetary policy decisions\n11 June 2026\n" + PROSE)
    assert not is_site_furniture(None)


def test_the_history_writer_leaves_a_furniture_page_unwritten(monkeypatch):
    monkeypatch.setattr(backfill.ec, "fetch_detail", lambda url: (FURNITURE, "<p>x</p>", "html"))
    assert backfill.read_item("ecb", "https://www.ecb.europa.eu/x") == (None, None, "unreachable")


def test_the_refetch_keeps_only_real_bodies():
    rows = [(1, "good"), (2, "menus"), (3, "none")]
    answers = {"good": (PROSE, "<p/>", "html"), "menus": (FURNITURE, "<p/>", "html"), "none": (None, None, "unreachable")}
    good, bad = refetch.fetch(rows, detail=answers.__getitem__, pause=lambda s: None)
    assert [g[0][0] for g in good] == [1]
    assert [b[0] for b in bad] == ["menus", "none"]


def test_the_daily_writer_stores_no_body_for_a_furniture_page(monkeypatch):
    class Entry:
        link, title, summary = "https://www.ecb.europa.eu/x.en.html", "A page", "s"

    monkeypatch.setattr(economy_ecb, "_feed_entries", lambda url: [Entry()])
    monkeypatch.setattr(economy_ecb, "fetch_detail", lambda url: (FURNITURE, "<p>menus</p>", "html"))
    (item,) = economy_ecb.ingest_feeds("ecb", "news", ["feed"])
    assert (item.body_txt, item.body_html) == (None, None)

    monkeypatch.setattr(economy_ecb, "fetch_detail", lambda url: (PROSE, "<p>a</p>", "html"))
    (item,) = economy_ecb.ingest_feeds("ecb", "news", ["feed"])
    assert item.body_txt == PROSE
