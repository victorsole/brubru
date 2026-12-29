"""One carriage shape from both OEIL paths (B208), Train stub merge (B207), classifier gaps."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api import legislative_train as api
from models.legislative_train import CarriageStatusEnum, LegislativeCarriage, UserCarriageTrack
from scripts import merge_train_stubs as merge
from scripts import sync_oeil_carriages_from_procedures as sync
from services.scrapers import oeil_carriage_builder as builder
from services.tracking.policy_area_classifier import classify

REF = "2020/0265(COD)"
TITLE = "Digital finance: Markets in Crypto-assets (MiCA)"
PAGE = f"""<html><head><title>Procedure File: {REF}</title></head><body>
<h2>{REF}</h2><h2>{TITLE}</h2>
<div id="section1"><div class="col-6"><p class="font-weight-bold">{REF}</p>
<p>COD - Ordinary legislative procedure</p><p>Regulation</p></div>
<div class="col-6"><p>Status</p><p>Procedure completed</p></div></div>
<h2>Key events</h2><table><tr><th>Date</th><th>Event</th></tr>
<tr><td>24/09/2020</td><td>Legislative proposal published</td><td>COM(2020)0593</td></tr>
<tr><td>09/06/2023</td><td>Final act published in Official Journal</td><td></td></tr></table></body></html>"""
NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)
SKIP = {"id", "scraped_at", "first_seen", "last_updated", "oeil_body_fetched_at"}


def shape(c):
    return {col.name: getattr(c, col.name) for col in LegislativeCarriage.__table__.columns if col.name not in SKIP}


class _Db:
    def __init__(self):
        self.added = []

    def query(self, *a):
        return SimpleNamespace(filter=lambda *f: SimpleNamespace(first=lambda: None))

    def add(self, row):
        self.added.append(row)

    def flush(self):
        pass

    commit = rollback = flush


def _track(ref):
    db = _Db()
    out = asyncio.run(api.track_oeil_procedure(procedure_ref=ref, db=db, current_user=SimpleNamespace(id=None)))
    return out, db


def test_the_route_builds_the_stand_in_jobs_row(monkeypatch):
    monkeypatch.setattr(api, "stored_row", lambda db, ref: None)
    monkeypatch.setattr(api, "fetch_row", lambda ref: builder.row_from_page(ref, PAGE))
    out, db = _track(REF)
    carriage, track = db.added
    assert isinstance(track, UserCarriageTrack)
    assert shape(carriage) == shape(sync.carriage_from(builder.row_from_page(REF, PAGE), NOW))
    assert carriage.title == TITLE and carriage.file_id == "2020-0265-cod"
    assert out["status"] == "adopted" and carriage.current_status == CarriageStatusEnum.ADOPTED


@pytest.mark.parametrize("error,code", [(builder.NotOnOeil, 404), (builder.PageUnread, 503)])
def test_no_page_no_row(monkeypatch, error, code):
    def fail(ref):
        raise error(ref)
    monkeypatch.setattr(api, "stored_row", lambda db, ref: None)
    monkeypatch.setattr(api, "fetch_row", fail)
    with pytest.raises(HTTPException) as caught:
        _track(REF)
    assert caught.value.status_code == code


def test_a_page_without_the_title_is_never_given_a_placeholder():
    with pytest.raises(builder.PageUnread):
        builder.row_from_page(REF, PAGE.replace(f"<h2>{TITLE}</h2>", ""))


def test_a_reference_of_no_known_type_is_refused():
    with pytest.raises(HTTPException) as caught:
        _track("2020/0265(XYZ)")
    assert caught.value.status_code == 422


def _c(**kw):
    base = dict.fromkeys(merge.TRAIN_FIELDS)
    base.update(id=kw.get("title"), title="", description=None, url=None, oeil_procedure_ref="2020/0265(COD)")
    base.update(kw)
    return SimpleNamespace(**base)


def test_stub_matches_the_one_carriage_with_the_same_words():
    stub = _c(title="Proposal for a regulation of the European Parliament and of the Council on markets in crypto-assets")
    target = _c(title=TITLE)
    other = _c(title="Markets in financial instruments")
    assert merge.propose([stub], [target, other]) == [(stub, target, "same words")]


def test_amending_act_and_two_candidates_are_not_proposed():
    stub = _c(title="Markets in crypto-assets")
    assert merge.propose([stub], [_c(title="Markets in crypto-assets: amendment")]) == []
    assert merge.propose([stub], [_c(title="Markets in crypto-assets"), _c(title="Markets in Crypto-assets (MiCA)")]) == []


def test_a_parliament_resolution_is_never_the_stubs_file():
    stub = _c(title="Packaging waste directive")
    assert merge.propose([stub], [_c(title="Packaging waste directive", oeil_procedure_ref="2026/2878(RSP)")]) == []


def test_train_fields_fill_only_what_is_empty():
    url = "https://www.europarl.europa.eu/legislative-train/package-x/file-y"
    stub = _c(url=url, package_slug="package-x")
    assert merge.train_changes(stub, _c()) == {"legislative_train_url": url, "package_slug": "package-x"}
    assert merge.train_changes(stub, _c(package_slug="kept")) == {"legislative_train_url": url}


def test_classifier_gaps():
    assert classify("European maritime single window environment", committee="TRAN") == [
        "Maritime Affairs and Fisheries", "Transport"]
    assert {"Single Market", "Digital Policy and Digital Economy"} <= set(
        classify("Standard essential patents", committee="JURI"))
    assert "Justice and Fundamental Rights" not in classify("Standard essential patents", committee="JURI")
    assert classify("Simplification of requirements for chemical products", committee="ENVI") == ["Environment"]
    assert classify("Protection of the environment") == ["Environment"]


def _snapshots():
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    db = Session(create_engine("sqlite://"))
    db.execute(text("CREATE TABLE procedure_snapshots (carriage_id TEXT, snapshot_date TEXT, note TEXT, "
                    "UNIQUE (carriage_id, snapshot_date))"))
    db.execute(text("INSERT INTO procedure_snapshots VALUES ('stub','2026-12-29','stub today'), "
                    "('stub','2026-12-28','stub yesterday'), ('full','2026-12-29','full today')"))
    return db


@pytest.mark.parametrize("write", [True, False])
def test_a_colliding_snapshot_is_dropped_and_returned_for_the_backup(write):
    from sqlalchemy import text

    db = _snapshots()
    deleted = merge.move_references(
        db, "stub", "full", [("procedure_snapshots", "carriage_id")],
        [("procedure_snapshots", ["carriage_id", "snapshot_date"], None)], write=write)
    assert [d["row"]["note"] for d in deleted] == ["stub today"]
    rows = sorted(tuple(r) for r in db.execute(text("SELECT carriage_id, note FROM procedure_snapshots")))
    if write:
        assert rows == [("full", "full today"), ("full", "stub yesterday")]
    else:
        assert len(rows) == 3


def test_a_partial_unique_index_only_clashes_inside_its_predicate():
    db = _snapshots()
    deleted = merge.move_references(
        db, "stub", "full", [("procedure_snapshots", "carriage_id")],
        [("procedure_snapshots", ["carriage_id"], "note LIKE 'full%'")], write=False)
    assert deleted == []
