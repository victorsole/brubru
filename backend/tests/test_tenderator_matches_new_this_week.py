"""The "+N this week" under Your matches counts the matches the tab holds, not every stored one."""
import types
import uuid
from datetime import datetime, timedelta

from sqlalchemy import text

from api import tenderator as t
from models.funding_tenders import FtCallForProposals, FtCallForTenders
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
    # New, but not a match: it must not be counted as one of the week's matches.
    db.add(FtCallForProposals(call_id="x", topic_id="x", title="fisheries", status="forthcoming", is_test=False,
                              source_url="https://example.org/x", first_seen_at=NEW))
    db.add(FtCallForTenders(tender_reference="EC-S/2026/1", title="solar panels", status="open", is_test=False,
                            source_url="https://example.org/s", first_seen_at=NEW))
    db.commit()
    _agency(db, "solar study", "open", LATER)
    db.execute(text("UPDATE economy_items SET creation_date = :d"), {"d": NEW})
    db.commit()

    answer = _feed(db, source="matches", current_user=types.SimpleNamespace(id=user, private_guide_slug=None))

    assert answer["totals"] == {"ted": 2, "ft_proposals": 2, "ft_tenders": 1, "ft_projects": 0, "agency": 1}
    assert answer["new_this_week"] == 4          # one TED match, one call, one tender, one agency item


def test_a_republished_call_is_one_match_shown_under_its_latest_notice(db):  # noqa: F811
    user = uuid.uuid4()
    db.execute(text("INSERT INTO users (id) VALUES (:i)"), {"i": str(user)})
    profile = TenderProfile(user_id=user, keywords=["solar"])
    db.add(profile)
    db.flush()
    # (number, call, published days ago, deadline, the match: None, "plain", "saved", "applied" or "dismissed")
    for number, folder, days, deadline, match in (
            ("1", "both", 9, LATER, "plain"), ("2", "both", 2, LATER, "plain"),
            ("3", "saved", 9, LATER, "saved"), ("4", "saved", 2, LATER, "plain"),
            ("5", "applied", 9, LATER, "applied"), ("6", "applied", 2, LATER, "plain"),
            ("7", "moved", 9, PAST, "plain"), ("8", "moved", 2, LATER, None),
            ("9", "twice", 9, LATER, "plain"), ("10", "twice", 5, LATER, "plain"), ("11", "twice", 2, LATER, None),
            ("12", "ended", 9, LATER, "plain"), ("13", "ended", 2, PAST, None),
            ("14", "chain", 9, LATER, "plain"), ("15", "chain", 5, LATER, None), ("16", "chain", 2, LATER, None),
            ("17", "refused", 9, LATER, "plain"), ("18", "refused", 2, LATER, "dismissed"),
            ("19", "refused-saved", 9, LATER, "saved"), ("20", "refused-saved", 2, LATER, "dismissed")):
        notice = Tender(publication_number=f"6{number}-2026", notice_id=number, source="ted_api", title="solar " + folder,
                        status="open", submission_deadline=deadline, contract_folder_id=folder,
                        notice_subtype="cn-standard", form_type="competition",
                        publication_date=datetime.utcnow() - timedelta(days=days))
        db.add(notice)
        db.flush()
        if match:
            db.add(TenderMatch(tender_id=notice.id, profile_id=profile.id, user_id=user, match_score=80,
                               created_at=NEW, is_saved=match == "saved", is_applied=match == "applied",
                               is_dismissed=match == "dismissed"))
    db.commit()

    answer = _feed(db, source="matches", match_source="ted",
                   current_user=types.SimpleNamespace(id=user, private_guide_slug=None))

    items = {i["external_id"]: i for i in answer["items"]}
    # "both": the later match only. "saved"/"applied": the user's own match stays beside the later one.
    # "moved", "twice" and "chain": matched on an earlier wording, listed under the latest. "ended": its latest has closed.
    assert sorted(items) == sorted(f"6{n}-2026" for n in ("2", "3", "4", "5", "6", "8", "11", "16", "19"))
    assert len(answer["items"]) == len(items)
    # "refused": dismissed under its later wording, so listed under neither notice; a saved match stays.
    assert items["68-2026"]["deadline"].startswith(LATER.date().isoformat())
    assert answer["totals"]["ted"] == 9 and answer["new_this_week"] == 9
