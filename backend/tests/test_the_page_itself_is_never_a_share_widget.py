"""A <body> or <main> whose class mentions "share" is the page, not a share widget (28 Dec 2026).

IHI's <body class="... wt-share--monochrome"> was dropped whole, so every IHI page read as empty."""
from services.news.page_widgets import clean_html
from services.scrapers.economy_common import extract_html

ARTICLE = "Innovative Health Initiative funds research on patient data and new treatments. " * 6


def test_a_body_class_that_mentions_share_keeps_the_page():
    html = (f'<html><body class="page-node wt-share--monochrome"><main class="page"><h1>About IHI</h1>'
            f'<p>{ARTICLE}</p><div class="share">Share on Facebook</div></main></body></html>')
    txt, out = extract_html(html)
    assert txt and "patient data" in txt and "Share on Facebook" not in txt and "Share on Facebook" not in out


def test_a_share_block_inside_the_page_still_goes():
    assert "tweet me" not in clean_html('<body><div class="social-share">tweet me</div><p>kept</p></body>')
