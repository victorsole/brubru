"""B111 and two EDPS rows (28 Dec 2026)."""
import asyncio

import pytest
from fastapi import HTTPException

from api import amendments
from services.scrapers.economy_edps import _parse_nodes


def test_a_failed_amendment_list_filtered_by_status_answers_500_not_an_attribute_error():
    class _Broken:
        def execute(self, *a, **k):
            raise RuntimeError("database down")

    with pytest.raises(HTTPException) as err:
        asyncio.run(amendments.list_amendments(page=1, page_size=10, document_id=None, carriage_id=None, celex=None, amendment_type=None, status="draft",
                                               current_user=type("U", (), {"id": 1})(), db=_Broken()))
    assert err.value.status_code == 500


@pytest.mark.parametrize("href", ["  https:/www.edps.europa.eu/data-protection/x_en ",
                                  "https://www.edps.europa.eu/data-protection/x_en", "/data-protection/x_en"])
def test_a_card_link_is_one_address(href):
    html = (f'<div class="node--type-edpsweb_events"><h3 class="node__title"><a href="{href}">A workshop</a></h3></div>')
    assert [u for u, *_ in _parse_nodes(html)] == ["https://www.edps.europa.eu/data-protection/x_en"]
