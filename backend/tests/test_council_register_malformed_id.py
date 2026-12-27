"""A malformed id answers 404 in the API's error shape, not a plain-text 500 (O314 / B090)."""
import asyncio
import pathlib
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from api.v2.council import council_register as v2  # noqa: E402


class _Db:
    def query(self, *a):
        raise AssertionError("a malformed id must not reach the database")


@pytest.mark.parametrize("route", [v2.get_council_register_document, v2.get_council_treaty_agreement])
@pytest.mark.parametrize("item_id", ["c534b4a5", "' or 1=1", ""])
def test_a_malformed_id_is_not_found(route, item_id):
    with pytest.raises(HTTPException) as caught:
        asyncio.run(route(item_id=item_id, user=None, db=_Db()))
    assert caught.value.status_code == 404 and caught.value.detail["reason_code"] == "not_found"
