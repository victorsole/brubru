"""The "+N this week" under Your matches counts the matches the tab holds, not every stored one."""
import types
import uuid
from datetime import datetime, timedelta

from sqlalchemy import text

from api import tenderator as t
from models.funding_tenders import FtCallForProposals
from models.tender import Tender, TenderMatch, TenderProfile
from tests.test_sync_reference_catalogues import server  # noqa: F401
from tests.test_tenderator_feed_open_only import LATER, PAST, _agency, _feed, db  # noqa: F401

OLD = datetime.utcnow() - timedelta(days=30)
NEW = datetime.utcnow() - timedelta(days=1)


def test_new_this_week_counts_only_matches_the_tab_holds(db):  # noqa: F811
    user = uuid.uuid4()
    db.execute(text("INSERT INTO users (id) VALUES (:i)"), {"i": str(user)})
    profile = TenderProfile(user_id=user, keywords=["solar"])
    db.add(profile)
    db.flush()
    for number, deadline, made, dismissed in (("1", LATER, NEW, False), ("2", LATER, OLD, False),
                                              ("3", PAST, NEW, False), ("4", LATER, NEW, True)):
        notice = Tender(publication_number=f"7{number}-2026", notice_id=number, source="ted_api", title="solar",
                        status="open", submission_deadline=deadline, form_type="competition",
                        publication_date=datetime.utcnow())
        db.add(notice)
        db.flush()
        db.add(TenderMatch(tender_id=notice.id, profile_id=profile.id, user_id=user, match_score=80,
                           created_at=made, is_dismissed=dismissed))
    for name, seen in (("a", NEW), ("b", OLD)):
        db.add(FtCallForProposals(call_id=name, topic_id=name, title="solar call", status="open", is_test=False,
                                  source_url="https://example.org/" + name, first_seen_at=seen))
    db.commit()
    _agency(db, "solar study", "open", LATER)
    db.execute(text("UPDATE economy_items SET creation_date = :d"), {"d": NEW})
    db.commit()

    answer = _feed(db, source="matches", current_user=types.SimpleNamespace(id=user, private_guide_slug=None))

    assert answer["totals"] == {"ted": 2, "ft_proposals": 2, "ft_tenders": 0, "ft_projects": 0, "agency": 1}
    assert answer["new_this_week"] == 3          # one TED match, one call, one agency item
