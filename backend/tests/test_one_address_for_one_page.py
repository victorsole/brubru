"""One page has one key: "index.php/" goes, trailing slashes and fragments stay (stored keys use them)."""
import pytest

from services.scrapers.economy_common import Item, norm_url


@pytest.mark.parametrize("given", ["https://x.europa.eu/index.php/en/news/a", "https://x.europa.eu/index%2Ephp/en/news/a",
                                   "https://x.europa.eu//index%2ephp/en//news/a"])
def test_the_index_php_forms_are_the_plain_address(given):
    plain = "https://x.europa.eu/en/news/a"
    assert norm_url(given) == plain
    item = Item(body_code="eba", item_type="news", title="t", public_url=given, guid=given)
    assert "index" not in item.public_url and item.guid == item.public_url


@pytest.mark.parametrize("kept", ["https://x.europa.eu/en/news/a/", "https://x.europa.eu/list#row-7",
                                  "https://x.europa.eu/index.php?id=3", "https://x.europa.eu/en/index_en"])
def test_what_tells_stored_rows_apart_is_left(kept):
    assert norm_url(kept) == kept
