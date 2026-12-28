"""A curated topic page full of "Read more" cards is that page's content; the same text as a news item's
page is still refused as an index; a bot check is refused either way."""
from services.scrapers import economy_common as ec

CARD = "<div><h3>Plant health area {n}</h3><p>What the Authority assesses in this area of its work.</p><a>Read more</a></div>"
HUB = "<html><body><main><h1>Plant health and protection</h1>" + "".join(CARD.format(n=n) for n in range(5)) + "</main></body></html>"
CHECK = "<html><body><main><p>Please complete the verification below to continue to this website.</p></main></body></html>"


class _R:
    status_code, headers, content, text = 200, {}, b"", HUB


def test_a_topic_snapshot_keeps_an_overview_page(monkeypatch):
    monkeypatch.setattr(ec.requests, "get", lambda url, **kw: _R())
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)
    [item] = ec.snapshot_topics("efsa", "https://x.europa.eu", ["/topic"])
    assert "Plant health area 4" in item.body_txt


def test_an_item_page_that_is_an_index_is_still_refused_and_so_is_a_bot_check():
    assert ec.extract_html(HUB) == (None, None)
    assert ec.extract_html(CHECK, listing_ok=True) == (None, None)
