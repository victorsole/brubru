"""The TED list states the scope its daily read really has.

27 Dec 2026: 27,513 of November's 75,459 notices are held (open procedure, deadline 14 days
or more away), and the route's description said nothing of it."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_the_description_states_the_reads_filters():
    from api.v2.funding.ted_tenders import tenders_router
    from scripts import fetch_tenders
    route = next(r for r in tenders_router.routes if r.path == "/tenders")
    assert fetch_tenders.DEFAULT_MIN_DEADLINE_DAYS == 14
    assert "**open procedure**" in route.description and "at least **14 days**" in route.description
    assert "ProcedureType.OPEN" in Path(fetch_tenders.__file__).read_text()
