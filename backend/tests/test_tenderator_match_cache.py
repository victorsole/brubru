"""B245: the user's TED match rows are read once and kept ten minutes. What the cache answers must be
what an uncached read answers, and any change to the user's matches must be seen at once."""
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from api import tenderator as t
from models.tender import Tender, TenderMatch, TenderProfile
from services.tenders.tender_service import TenderService
from tests.test_sync_reference_catalogues import server  # noqa: F401
from tests.test_tenderator_feed_open_only import LATER, PAST, SOON, db  # noqa: F401


@pytest.fixture()
def user(db):  # noqa: F811
    t._ted_match_cache.clear()
    uid = uuid.uuid4()
    db.execute(text("INSERT INTO users (id) VALUES (:i)"), {"i": str(uid)})
    profile = TenderProfile(user_id=uid, keywords=["solar"])
    db.add(profile)
    db.flush()
    for number, folder, days, deadline, match in (
            ("1", "a", 9, LATER, True), ("2", "a", 2, LATER, True), ("3", "b", 9, PAST, True),
            ("4", "b", 2, LATER, False), ("5", None, 3, SOON, True), ("6", "c", 3, None, True)):
        notice = Tender(publication_number=f"5{number}-2026", notice_id=number, source="ted_api", title="solar " + str(folder),
                        status="open", submission_deadline=deadline, contract_folder_id=folder,
                        notice_subtype="cn-standard", form_type="competition",
                        publication_date=datetime.utcnow() - timedelta(days=days))
        db.add(notice)
        db.flush()
        if match:
            db.add(TenderMatch(tender_id=notice.id, profile_id=profile.id, user_id=uid, match_score=80,
                               created_at=datetime.utcnow()))
    db.commit()
    return uid


def _both(db, uid, q=None):
    now = datetime.utcnow()
    cached = sorted(t._ted_match_rows_cached(db, uid, q, now))
    assert cached == sorted(t._ted_match_rows(db, uid, q, now))
    return cached


def _reads(monkeypatch):
    calls = []
    real = t._ted_match_rows
    monkeypatch.setattr(t, "_ted_match_rows", lambda *a: calls.append(1) or real(*a))
    return calls


def _match(db, uid, number):
    return (db.query(TenderMatch).join(Tender, Tender.id == TenderMatch.tender_id)
            .filter(TenderMatch.user_id == uid, Tender.notice_id == number).one())


def test_the_cached_rows_are_the_uncached_rows(db, user):  # noqa: F811
    first = _both(db, user)
    assert len(first) == 4 and _both(db, user) == first and _both(db, user, q="solar a") != first


def test_the_second_read_comes_from_the_cache_and_expires(db, user, monkeypatch):  # noqa: F811
    calls = _reads(monkeypatch)
    now = datetime.utcnow()
    for _ in range(3):
        t._ted_match_rows_cached(db, user, None, now)
    assert len(calls) == 1
    clock = t.time.monotonic()
    monkeypatch.setattr(t.time, "monotonic", lambda: clock + t._TED_MATCH_SECONDS + 1)
    t._ted_match_rows_cached(db, user, None, now)
    assert len(calls) == 2


@pytest.mark.parametrize("act", ["save", "dismiss", "apply", "rescore", "add", "delete"])
def test_a_change_to_the_matches_is_seen_at_once(db, user, monkeypatch, act):  # noqa: F811
    _both(db, user)
    calls = _reads(monkeypatch)
    match = _match(db, user, "2")
    service = TenderService(db)
    if act == "save":
        service.save_match(match.id, str(user))
    elif act == "dismiss":
        service.dismiss_match(match.id, str(user))
    elif act == "apply":
        match.is_applied = True
        db.commit()
    elif act == "rescore":
        match.match_score = 55
        db.commit()
    elif act == "add":
        other = db.query(Tender).filter(Tender.notice_id == "4").one()
        db.add(TenderMatch(tender_id=other.id, profile_id=match.profile_id, user_id=user, match_score=70,
                           created_at=datetime.utcnow()))
        db.commit()
    else:
        db.delete(match)
        db.commit()
    now = datetime.utcnow()
    t._ted_match_rows_cached(db, user, None, now)
    assert calls, "the change was not noticed"
    _both(db, user)


def test_dismissing_the_later_wording_hides_the_call_through_the_cache(db, user):  # noqa: F811
    before = {r.id for r in _both(db, user)}
    TenderService(db).dismiss_match(_match(db, user, "2").id, str(user))
    assert {r.id for r in _both(db, user)} < before


def test_a_deadline_that_passes_closes_a_cached_row(db, user):  # noqa: F811
    now = datetime.utcnow()
    rows = t._ted_match_rows_cached(db, user, None, now)
    later = t._ted_match_rows_cached(db, user, None, SOON + timedelta(hours=1))
    assert {r.id for r in rows} - {r.id for r in later} == {_match(db, user, "5").id}
    assert sorted(later) == sorted(t._ted_match_rows(db, user, None, SOON + timedelta(hours=1)))


def test_other_interests_are_read_again(db, user, monkeypatch):  # noqa: F811
    calls = _reads(monkeypatch)
    now = datetime.utcnow()
    for interests in ((), ("Energy",), ("Energy",), ("Energy", "Trade")):
        t._ted_match_rows_cached(db, user, None, now, interests)
    assert len(calls) == 3


def test_the_cache_keeps_the_32_entries_used_last(db, user):  # noqa: F811
    now = datetime.utcnow()
    for n in range(t._TED_MATCH_ENTRIES):
        t._ted_match_rows_cached(db, user, None, now, (str(n),))
    t._ted_match_rows_cached(db, user, None, now, ("0",))          # the oldest is used again
    t._ted_match_rows_cached(db, user, None, now, ("new",))        # entry 33
    kept = {key[2][0] for key in t._ted_match_cache}
    assert len(kept) == 32 and {"0", "new"} <= kept and "1" not in kept


def test_expired_entries_are_dropped_when_one_is_added(db, user, monkeypatch):  # noqa: F811
    now = datetime.utcnow()
    for name in ("a", "b"):
        t._ted_match_rows_cached(db, user, None, now, (name,))
    clock = t.time.monotonic()
    monkeypatch.setattr(t.time, "monotonic", lambda: clock + t._TED_MATCH_SECONDS + 1)
    t._ted_match_rows_cached(db, user, None, now, ("c",))
    assert [key[2] for key in t._ted_match_cache] == [("c",)]
