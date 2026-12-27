"""O314 / B090: a vote id that is not a UUID answered a plain-text 500."""
import asyncio
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from api.v1 import ep_entities


@pytest.mark.parametrize("call", [
    lambda db: ep_entities.get_vote_detail(vote_id="c534b4a5", user=MagicMock(), db=db),
    lambda db: ep_entities.list_member_votes(vote_id="c534b4a5", group=None, country=None, position=None,
                                             limit=100, page=1, user=MagicMock(), db=db),
])
def test_a_malformed_id_is_a_json_404_and_never_reaches_the_database(call):
    db = MagicMock()
    with pytest.raises(HTTPException) as err:
        asyncio.run(call(db))
    assert err.value.status_code == 404 and err.value.detail["reason_code"] == "not_found"
    db.query.assert_not_called()
