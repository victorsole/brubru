"""B224 (29 December 2026): what brings a file near adoption depends on its procedure type."""
import json

import pytest
from sqlalchemy import text

from models.legislative_train import CarriageStatusEnum
from scripts import recompute_carriage_statuses as recompute
from services.scrapers.oeil_procedure_parser import infer_carriage_status
from tests.pg_cluster import cluster, needs_postgres

REFERRAL = "Committee referral announced in Parliament"
VOTE = "Vote in committee"
REPORT = "Committee report tabled for plenary"
PLENARY = "Decision by Parliament"
AGREED = "Approval in committee of the text agreed at 1st reading interinstitutional negotiations"
BACK = "Matter referred back to the committee responsible for interinstitutional negotiations"


def status(ref, *events, stage=None):
    return infer_carriage_status(list(events), stage, ref)


@pytest.mark.parametrize("kind", ["INI", "INL", "RSP"])
def test_parliaments_own_texts(kind):
    ref = f"2026/0001({kind})"
    assert status(ref, REFERRAL) == "tabled"
    assert status(ref, REFERRAL, VOTE) == "close_to_adoption"
    for awaiting in ("Awaiting Parliament's vote", "Awaiting Parliament’s vote"):
        assert status(ref, REFERRAL, stage=awaiting) == "close_to_adoption"
    assert status(ref, REFERRAL, stage="Awaiting committee decision") == "tabled"
    assert status(ref, REFERRAL, VOTE, REPORT) == "close_to_adoption"
    assert status(ref, REFERRAL, REPORT, PLENARY) == "adopted"
    assert status(ref, PLENARY, stage="Procedure completed") == "adopted"
    assert status(ref, "Debate in Parliament", stage="Procedure completed") == "completed"
    assert status(ref, REPORT, PLENARY, stage="Procedure rejected") is None
    assert status(ref, "Results of vote in Parliament", REPORT) == "close_to_adoption"


@pytest.mark.parametrize("kind", ["COD", "CNS", "APP", "NLE"])
def test_legislative_files(kind):
    ref = f"2026/0001({kind})"
    assert status(ref, "Legislative proposal published", VOTE, f"{REPORT}, 1st reading") == "tabled"
    assert status(ref, "Committee recommendation tabled for plenary, 2nd reading") == "tabled"
    assert status(ref, VOTE, AGREED) == "close_to_adoption"
    assert status(ref, VOTE, f"{PLENARY}, 1st reading") == "close_to_adoption"
    assert status(ref, f"{PLENARY}, 1st reading", BACK) == "tabled"
    assert status(ref, f"{PLENARY}, 1st reading", BACK, AGREED) == "close_to_adoption"
    assert status(ref, PLENARY, "Act adopted by Council after consultation of Parliament") == "completed"
    assert status(ref, PLENARY, "Final act published in Official Journal") == "adopted"


def test_other_types_and_unknown_references_keep_the_previous_rule():
    for ref in ("2026/0001(DEC)", "2026/0001(RPS)", None):
        assert status(ref, VOTE) == "close_to_adoption", ref
        assert status(ref, PLENARY) == "close_to_adoption", ref
        assert status(ref, "Legislative proposal published") == "tabled", ref


def test_a_tracked_procedure_and_the_train_scraper_follow_the_same_rule():
    from api.legislative_train import _status_of_tracked_procedure as tracked
    from services.scrapers.legislative_train_scraper import LegislativeTrainScraper

    page = lambda stage, *events: {"basic_info": {"status": stage},
                                   "key_events": {"events": [{"event_type": e} for e in events]}}
    assert tracked(page("Awaiting Parliament's position in plenary", VOTE, REFERRAL), "2026/0001(COD)") \
        == CarriageStatusEnum.TABLED
    assert tracked(page("Procedure completed", REPORT, PLENARY), "2026/0001(INI)") == CarriageStatusEnum.ADOPTED
    assert tracked(page("Procedure rejected", PLENARY), "2026/0001(INI)") == CarriageStatusEnum.WITHDRAWN
    assert tracked(page(""), "2026/0001(COD)") == CarriageStatusEnum.ANNOUNCED
    mapping = LegislativeTrainScraper().status_mapping
    assert {mapping["close to adoption"].value, mapping["near completion"].value} == {"tabled"}


def row(n, ref, stored, events, source="OEIL_DIRECT", stage=None):
    return {"id": f"00000000-0000-0000-0000-00000000000{n}", "ref": ref, "status": stored.upper(),
            "source": source, "events": [{"event_type": e} for e in events], "oeil_status": stage,
            "procedure_events": None, "tracks": 0, "last_updated": None}


def test_the_plan_moves_up_and_lowers_only_an_unproved_close_to_adoption():
    changes, left = recompute.plan([
        row(1, "2026/0001(COD)", "close_to_adoption", [REFERRAL, VOTE]),
        row(2, "2026/0002(INI)", "completed", [REPORT, PLENARY], source="LEGISLATIVE_TRAIN", stage="Procedure completed"),
        row(7, "2026/0007(INI)", "completed", [REPORT, PLENARY]),  # no Status stored: the vote may be lost
        row(3, "2026/0003(COD)", "completed", [REFERRAL, VOTE]),
        row(4, "2026/0004(COD)", "adopted", []),
        row(5, "2026/0005(COD)", "withdrawn", [VOTE]),
        row(6, "2026/0006(COD)", "close_to_adoption", [VOTE], stage="Procedure lapsed or withdrawn"),
    ])
    assert [(c["ref"][5:9], c["old"], c["new"], c["origin"], c["direction"]) for c in changes] == [
        ("0001", "close_to_adoption", "tabled", "rule", "down"),
        ("0002", "completed", "adopted", "train", "up"),
        ("0006", "close_to_adoption", "withdrawn", "rule", "withdrawn")]
    assert left["stored further along, not lowered: completed"] == 1


@needs_postgres
def test_apply_backs_up_and_resets_the_baseline_so_no_tracker_is_told(tmp_path):
    rows = [row(1, "2026/0001(COD)", "close_to_adoption", [VOTE]), row(2, "2026/0002(COD)", "close_to_adoption", [VOTE])]
    changes, _ = recompute.plan(rows)
    with cluster() as engine:
        with engine.begin() as c:
            c.execute(text("""
                CREATE TYPE st AS ENUM ('TABLED', 'CLOSE_TO_ADOPTION', 'ADOPTED');
                CREATE TABLE legislative_carriages (id uuid PRIMARY KEY, current_status st, last_updated timestamptz);
                CREATE TABLE user_carriage_tracks (id serial, carriage_id uuid, last_notified_status text);
            """))
            c.execute(text("INSERT INTO legislative_carriages VALUES (:a, 'CLOSE_TO_ADOPTION'), (:b, 'ADOPTED')"),
                      {"a": rows[0]["id"], "b": rows[1]["id"]})  # the second moved after the read
            c.execute(text("INSERT INTO user_carriage_tracks (carriage_id, last_notified_status) VALUES "
                           "(:a, 'CLOSE_TO_ADOPTION'), (:a, NULL), (:b, 'CLOSE_TO_ADOPTION')"),
                      {"a": rows[0]["id"], "b": rows[1]["id"]})
        assert recompute.apply(engine, rows, changes, tmp_path) == 1
        with engine.connect() as c:
            statuses = [r[0] for r in c.execute(text(
                "SELECT current_status::text FROM legislative_carriages ORDER BY id"))]
            baselines = [r[0] for r in c.execute(text(
                "SELECT last_notified_status FROM user_carriage_tracks ORDER BY id"))]
    assert statuses == ["TABLED", "ADOPTED"]
    assert baselines == ["TABLED", None, "CLOSE_TO_ADOPTION"]
    saved = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert [t["last_notified_status"] for t in saved["tracks"]].count("CLOSE_TO_ADOPTION") == 2


def test_events_alone_never_adopt_parliaments_own_text():
    from types import SimpleNamespace
    from services.scrapers.oeil_sync_service import OEILSyncService

    carriage = SimpleNamespace(oeil_procedure_ref="2026/0001(INI)", current_status=CarriageStatusEnum.TABLED,
                               oeil_key_events=[{"event_type": PLENARY}], last_updated=None)
    assert OEILSyncService.__new__(OEILSyncService)._refresh_status_from_events(carriage) is False
    assert carriage.current_status == CarriageStatusEnum.TABLED
