"""B186 (29 Dec 2026): the Tenderator feed answers from what can still be applied to, soonest first,
and pages notices without a deadline after the dated ones."""
import asyncio
import inspect
import types
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from api import tenderator as t
from models.funding_tenders import FtCallForProposals, FtCallForTenders, FtFundedProject
from models.tender import Tender, TenderMatch, TenderProfile
from tests.test_sync_reference_catalogues import server  # noqa: F401

SOON = datetime.utcnow() + timedelta(days=5)
LATER = SOON + timedelta(days=5)
PAST = datetime.utcnow() - timedelta(days=5)


@pytest.fixture()
def db(server):  # noqa: F811
    engine = create_engine("postgresql+psycopg2://", connect_args=server)
    tables = [m.__table__ for m in (Tender, TenderProfile, TenderMatch, FtCallForProposals, FtCallForTenders, FtFundedProject)]
    with engine.begin() as c:
        c.execute(text("CREATE OR REPLACE FUNCTION brubru_fold(text) RETURNS text LANGUAGE sql IMMUTABLE AS "
                       "$$ SELECT translate(lower($1), 'éèÉÈ', 'eeee') $$"))
        c.execute(text("DROP TABLE IF EXISTS tender_matches, tender_profiles, tenders, ft_calls_for_proposals, ft_calls_for_tenders, "
                       "ft_funded_projects, economy_items CASCADE"))
        c.execute(text("CREATE TABLE IF NOT EXISTS users (id uuid PRIMARY KEY)"))
        Tender.metadata.create_all(c, tables=tables)
        c.execute(text("CREATE TABLE economy_items (id serial PRIMARY KEY, body_code text, item_type text, title text, "
                       "summary text, public_url text, document_date timestamptz, creation_date timestamptz, "
                       "detected_lang text, status text, deadline timestamptz, removed_at timestamptz, "
                       "superseded_by int, body_html text, body_txt text, source_kind text, guid text)"))
    session = sessionmaker(bind=engine)()
    rows = [("open-later", "open", LATER, "competition"), ("open-soon", "open", SOON, "competition"),
            ("planned", "forthcoming", None, "planning"), ("unknown", "unknown", None, "competition"),
            ("over", "open", PAST, "competition"), ("award", "open", None, "result"),
            ("closed", "closed", None, "competition")]
    for i, (name, status, deadline, form) in enumerate(rows):
        session.add(Tender(publication_number=f"{i}-2026", notice_id=name, source="ted_api", title=f"Énergie {name}",
                           status=status, submission_deadline=deadline, form_type=form,
                           publication_date=datetime.utcnow()))
    session.commit()
    t._ted_open_cache.clear()      # each test has its own notices
    yield session
    session.close()


def _feed(db, **kw):
    args = dict(source="ted", match_source="all", q=None, programme=None, eic_programme=None, body=None,
                framework_only=False, status_filter=None, lang=None, client_filter=False, personalised=False,
                external_action=False, beneficiary_country=None, limit=20, page=1, include_totals=True,
                current_user=types.SimpleNamespace(id=None, private_guide_slug=None), db=db)
    args.update(kw)
    return t.get_unified_feed(**args)


def _names(answer):
    return [i["title"].split()[1] for i in answer["items"]]


def test_the_default_feed_is_open_then_undated_forthcoming(db):
    answer = _feed(db)
    assert _names(answer) == ["open-soon", "open-later", "planned"]
    assert answer["totals"]["ted"] == 3


def test_pages_cross_from_dated_to_undated_without_repeats(db):
    pages = [_names(_feed(db, limit=2, page=p)) for p in (1, 2, 3)]
    assert pages == [["open-soon", "open-later"], ["planned"], []]
    assert [_names(_feed(db, limit=1, page=p)) for p in (2, 3)] == [["open-later"], ["planned"]]


def test_status_and_text_filters(db):
    assert _names(_feed(db, status_filter="open")) == ["open-soon", "open-later"]
    assert _names(_feed(db, status_filter="forthcoming")) == ["planned"]
    assert _names(_feed(db, status_filter="closed")) == ["over"]
    assert _names(_feed(db, q="energie open-soon")) == ["open-soon"]       # accents ignored


def test_the_personalised_lens_matches_title_or_cpv(db):
    db.add(Tender(publication_number="90-2026", notice_id="cpv", source="ted_api", title="Plain works",
                  description="energy", cpv_main="09310000", status="open", submission_deadline=SOON,
                  form_type="competition", publication_date=datetime.utcnow()))
    db.commit()
    user = types.SimpleNamespace(id=None, private_guide_slug=None, policy_interests=["Energy"])
    answer = _feed(db, personalised=True, current_user=user)
    assert answer["personalised_applied"] is True
    assert [i["title"] for i in answer["items"]] == ["Plain works"]      # CPV 09; the French titles match no keyword


def _agency(db, title, status, deadline, published=PAST, removed=None):
    db.execute(text("INSERT INTO economy_items (body_code, item_type, title, public_url, document_date, status, "
                    "deadline, removed_at) VALUES ('efsa', 'tender', :t, :u, :p, :s, :d, :r)"),
               {"t": title, "u": "https://example.org/" + title, "p": published, "s": status, "d": deadline, "r": removed})
    db.commit()


def test_agency_calls_are_open_by_their_status_and_deadline_not_their_publication_date(db):
    _agency(db, "open", "open", SOON)                     # published in the past, still open
    _agency(db, "shut", "closed", None, published=LATER)
    _agency(db, "late", "open", PAST)
    _agency(db, "gone", "open", SOON, removed=PAST)
    _agency(db, "soon", "forthcoming", None)
    answer = _feed(db, source="agency")
    assert [(i["title"], i["status"]) for i in answer["items"]] == [("open", "open"), ("soon", "forthcoming")]
    assert answer["items"][0]["deadline"].startswith(SOON.date().isoformat())
    assert {i["title"] for i in _feed(db, source="agency", status_filter="closed")["items"]} == {"shut", "late"}


def test_every_chip_equals_the_total_of_the_feed_it_opens(db):
    _agency(db, "open", "open", SOON)
    _agency(db, "soon", "forthcoming", None)
    _agency(db, "shut", "closed", None)
    db.add(Tender(publication_number="FT-EC-X/2026/1", notice_id="copy", source="ft_portal", title="copy",
                  status="open", submission_deadline=SOON, form_type="competition", publication_date=datetime.utcnow()))
    db.add(FtCallForTenders(tender_reference="EC-X/2026/1", title="the portal's own", status="open",
                            deadline=SOON, source_url="https://example.org/x", is_test=False))
    db.add(FtCallForProposals(call_id="C", topic_id="T", title="unknown one", status="unknown",
                              source_url="https://example.org/t", is_test=False))
    db.commit()
    stats = t.get_dashboard_stats(current_user=types.SimpleNamespace(id=None), db=db)
    chips = stats["by_source"]
    assert chips == {"ted": 3, "ft_proposals": 0, "ft_tenders": 1, "ft_projects": 0, "agency": 2}
    for source, chip in chips.items():
        assert _feed(db, source=source)["totals"][source] == chip, source
    assert {k: v for k, v in _feed(db, source="all")["totals"].items() if k != "intl_coop"} == chips
    assert stats["kpis"]["open_opportunities"] == 6
    bodies = t.get_bodies(current_user=None, db=db)["items"]
    assert [(b["body_code"], b["total"], b["open_count"]) for b in bodies] == [("efsa", 3, 2)]


def test_the_closed_total_stops_at_its_limit(db, monkeypatch):
    for i in range(3):
        db.add(Tender(publication_number=f"8{i}-2026", notice_id="old", source="ted_api", title="old",
                      status="closed", submission_deadline=PAST, form_type="competition",
                      publication_date=datetime.utcnow()))
    db.commit()
    for cap, total, capped in ((3, 3, {"ted": True}), (4, 4, {}), (10, 4, {})):
        monkeypatch.setattr(t, "_CLOSED_TOTAL_CAP", cap)
        answer = _feed(db, status_filter="closed")
        assert (answer["totals"]["ted"], answer["totals_capped"]) == (total, capped), cap
    assert _feed(db)["totals_capped"] == {}


def test_an_agency_copy_of_a_portal_call_is_not_listed_or_counted(db):
    portal = "https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/opportunities/"
    db.add(FtCallForTenders(tender_reference="EC-Z-1", title="the tender", status="open", deadline=SOON,
                            source_url="https://example.org/y", is_test=False))
    db.add(FtCallForProposals(call_id="C2", topic_id="LIFE-2026-X", title="the call", status="open",
                              deadline=SOON, source_url="https://example.org/c", is_test=False))
    for title, url in (("tender copy", portal + "tender-details/EC-Z-1"),
                       ("call copy", portal + "topic-details/life-2026-x"),
                       ("own call", "https://example.org/own")):
        db.execute(text("INSERT INTO economy_items (body_code, item_type, title, public_url, status, deadline) "
                        "VALUES ('cinea', 'grant', :t, :u, 'open', :d)"), {"t": title, "u": url, "d": SOON})
    db.commit()
    answer = _feed(db, source="agency")
    assert [i["title"] for i in answer["items"]] == ["own call"] and answer["totals"]["agency"] == 1
    stats = t.get_dashboard_stats(current_user=types.SimpleNamespace(id=None), db=db)
    assert stats["by_source"]["agency"] == 1


def test_no_tenderator_route_reads_the_database_on_the_event_loop():
    """An `async def` route with nothing to await runs its queries on the loop: every other request waits."""
    blocking = [r.path for r in t.router.routes
                if asyncio.iscoroutinefunction(r.endpoint) and "await " not in inspect.getsource(r.endpoint)
                and r.path.rsplit("/", 1)[-1] != "health"]
    assert blocking == []


def test_a_republished_call_is_listed_once_in_its_latest_wording(db):
    for number, folder, title, days, deadline in (("1", "p", "oils", 9, SOON), ("2", "p", "oils", 2, LATER),
                                                  ("3", "p", "another lot", 9, SOON), ("4", None, "oils", 9, SOON)):
        db.add(Tender(publication_number=f"90{number}-2026", notice_id=number, source="ted_api", title=f"z {title} {number}"
                      if title != "oils" else "z oils", status="open", submission_deadline=deadline,
                      contract_folder_id=folder, notice_subtype="cn-standard", form_type="competition",
                      publication_date=datetime.utcnow() - timedelta(days=days)))
    db.commit()
    listed = {i["external_id"] for i in _feed(db, q="z ")["items"]}
    assert listed == {"902-2026", "903-2026", "904-2026"}
    assert _feed(db, q="z ")["totals"]["ted"] == 3


@pytest.mark.parametrize("form_type, subtype", [("result", "cn-standard"), ("competition", "pin-cfc-standard")])
def test_a_later_notice_of_another_kind_does_not_hide_the_call(db, form_type, subtype):
    for number, form, kind, days in (("1", "competition", "cn-standard", 9), ("2", form_type, subtype, 2)):
        db.add(Tender(publication_number=f"91{number}-2026", notice_id=number, source="ted_api", title="z oils",
                      status="open", submission_deadline=SOON, contract_folder_id="p", notice_subtype=kind,
                      form_type=form, publication_date=datetime.utcnow() - timedelta(days=days)))
    db.commit()
    assert "911-2026" in {i["external_id"] for i in _feed(db, q="z ")["items"]}


def test_a_stale_open_count_is_served_while_a_thread_counts_again(db):
    """B245: past its ten minutes the card's TED count is served at once and counted again off the page
    load; more than an hour past them, the page waits for a fresh count."""
    import time as _time
    key = str(db.get_bind().url)
    fresh = t._ted_open_count(db, datetime.utcnow())
    assert fresh == 3                                       # open-soon, open-later, planned

    t._ted_open_cache[key] = (_time.monotonic() - 1, 999)   # stale, within the hour
    assert t._ted_open_count(db, datetime.utcnow()) == 999
    for _ in range(100):
        if t._ted_open_cache[key][1] != 999 and key not in t._ted_open_recounting:
            break
        _time.sleep(0.05)
    assert t._ted_open_cache[key][1] == fresh
    assert t._ted_open_cache[key][0] > _time.monotonic()

    t._ted_open_cache[key] = (_time.monotonic() - t._TED_OPEN_STALE_SECONDS - 1, 999)
    assert t._ted_open_count(db, datetime.utcnow()) == fresh


def test_the_startup_warm_up_fills_the_open_count(db):
    t._ted_open_cache.clear()
    t._ted_open_recounting.clear()
    t.warm_ted_open_count(db.get_bind())
    assert t._ted_open_cache[str(db.get_bind().url)][1] == 3
    assert not t._ted_open_recounting
