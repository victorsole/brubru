"""Every notice status the tenders table stores validates in the API schemas (B226, 29 Dec 2026).

TenderStatus listed four states; production stores six (forthcoming and unknown too), so My Matches
answered 500 for 9 users with an 'unknown' match on the page, as did the detail of such a notice.
"""
import pytest

from schemas.tender_schemas import TenderStatus

STORED = ["open", "closed", "awarded", "cancelled", "forthcoming", "unknown"]


@pytest.mark.parametrize("value", STORED)
def test_every_stored_status_validates(value):
    assert TenderStatus(value).value == value
