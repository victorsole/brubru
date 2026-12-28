"""The TED list states what its daily read takes, and what earlier months lack.

27 Dec 2026: 27,513 of November's 75,459 notices were held (open procedure, deadline 14 days or
more away) and the route said nothing of it. 28 Dec: the daily read takes every notice."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_the_description_states_what_is_read_and_what_older_months_lack():
    from api.v2.funding.ted_tenders import tenders_router
    from scripts import fetch_tenders
    route = next(r for r in tenders_router.routes if r.path == "/tenders")
    cron = (Path(__file__).resolve().parents[1] / "api" / "cron.py").read_text()
    assert '["--days", "2", "--all-notices"]' in cron
    assert "**every TED notice**" in route.description and "**Earlier publication dates**" in route.description
    assert fetch_tenders.DEFAULT_MIN_DEADLINE_DAYS == 14 and "14 days or more to bid" in route.description
