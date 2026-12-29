"""A row marked removed_at or superseded_by is not served by any reader outside the v2 list factory (B189).

A real PostgreSQL (a throwaway cluster on a free port), three rows per case: one live, one removed,
one superseded. Each reader is the production function, not a copy of its SQL; only the live row may
come back. Skipped where no PostgreSQL binaries are installed.
"""
from __future__ import annotations

import asyncio
import glob
import os
import shutil
import socket
import subprocess
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from api.v2 import _removed_column


def _binary(name: str):
    found = shutil.which(name)
    if found:
        return found
    hits = sorted(glob.glob(f"/usr/lib/postgresql/*/bin/{name}"))
    return hits[-1] if hits else None


INITDB, PG_CTL = _binary("initdb"), _binary("pg_ctl")
pytestmark = pytest.mark.skipif(not (INITDB and PG_CTL), reason="no PostgreSQL binaries")

SOON = datetime.now(timezone.utc) + timedelta(days=20)
MARKS = {"Livemark": (None, None), "Removedmark": (datetime(2026, 12, 29, tzinfo=timezone.utc), None),
         "Replacedmark": (None, 1)}

# (body_code, item_type, extra title words, guid)
KINDS = [("dpp", "news", "ecodesign", "n"), ("dpp", "event", "ecodesign workshop", "jrc-pb-e"),
         ("dpp", "jrc_report", "ecodesign", "jrc-pb-r"), ("commission", "expert_group", "ecodesign", "x"),
         ("eba", "publication", "banking supervision handbook", "p"), ("enisa", "tender", "cyber", "t"),
         ("ftportal", "event", "info day", "fe"), ("ftportal", "news", "programme", "fn"),
         ("commission", "funding_recipient", "Horizon", "fr"), ("acer", "consultation", "energy", "c"),
         ("ecb", "speech", "policy", "s")]


@pytest.fixture(scope="module")
def engine():
    root = Path(tempfile.mkdtemp(prefix="brubru_pg_"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "LC_ALL": "C"}
    subprocess.run([INITDB, "-D", str(root / "data"), "-U", "t", "--auth=trust", "-E", "UTF8"],
                   check=True, capture_output=True, env=env)
    subprocess.run([PG_CTL, "-D", str(root / "data"), "-l", str(root / "log"), "-w", "-o",
                    f"-p {port} -h 127.0.0.1 -k ''", "start"], check=True, capture_output=True, env=env)
    eng = create_engine(f"postgresql://t@127.0.0.1:{port}/postgres")
    try:
        _schema(eng)
        yield eng
    finally:
        eng.dispose()
        subprocess.run([PG_CTL, "-D", str(root / "data"), "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(root, ignore_errors=True)


def _schema(eng):
    from models.public_consultation import (ConsultationStatusEnum, ConsultationTypeEnum, PublicConsultation,
                                            UserConsultationTrack)
    from models.funding_tenders import FtCallForProposals, FtCallForTenders, FtFundedProject
    from models.tender import Tender, TenderMatch, TenderProfile
    from models.user import User

    with eng.begin() as c:
        c.execute(text(
            "CREATE TABLE economy_items (id bigserial PRIMARY KEY, body_code text, item_type text, title text, "
            "summary text, public_url text, body_txt text, body_html text, document_date timestamptz, "
            "creation_date timestamptz, updated_at timestamptz DEFAULT now(), detected_lang text, guid text, "
            "status text, deadline date, removed_at timestamptz, superseded_by bigint)"))
        c.execute(text("CREATE TABLE economy_bodies (code text, acronym text, name text, family text, "
                       "mandate text, website text, folder text)"))
        c.execute(text("INSERT INTO economy_bodies VALUES ('ecb','ECB','ECB','f','m','w','ecb'),"
                       "('eba','EBA','EBA','f','m','w','eu_financial_institutions')"))
    for model in (User, PublicConsultation, UserConsultationTrack, Tender, TenderProfile, TenderMatch,
                  FtCallForProposals, FtCallForTenders, FtFundedProject):
        model.__table__.create(eng, checkfirst=True)
    with eng.begin() as c:
        for body, kind, words, guid in KINDS:
            for mark, (removed, superseded) in MARKS.items():
                text_ = (f"Beneficiary country: Kenya. Pre-Accession Assistance (IPA III). Year: {SOON.year - 1}. "
                         f"{words} {mark} product passport")
                item_id = c.execute(text(
                    "INSERT INTO economy_items (body_code,item_type,title,summary,public_url,body_txt,body_html,"
                    "document_date,creation_date,guid,removed_at,superseded_by) VALUES (:b,:k,:t,:t,:u,:x,'',:d,now(),"
                    ":g,:r,:s) RETURNING id"),
                    {"b": body, "k": kind, "t": f"{words} {mark}", "u": f"https://x/{body}/{kind}/{mark}",
                     "x": text_, "d": SOON, "g": f"{guid}-{mark}", "r": removed, "s": superseded}).scalar()
                if kind == "consultation":
                    with sessionmaker(bind=eng)() as orm:
                        orm.add(PublicConsultation(
                            initiative_id=f"99{item_id}", title=f"ecodesign consultation {mark}",
                            consultation_type=ConsultationTypeEnum.PUBLIC_CONSULTATION,
                            status=ConsultationStatusEnum.OPEN, end_date=(SOON - timedelta(days=10)).date(),
                            source="agency", source_body=mark.upper(), feedback_count=0, portal_url="u",
                            policy_areas=[]))
                        orm.commit()


@pytest.fixture()
def db(engine, monkeypatch):
    _removed_column.reset(True)
    _removed_column.reset_superseded(True)
    Session = sessionmaker(bind=engine)
    import core.database
    import services.mcp.dpp_tools as dpp

    monkeypatch.setattr(core.database, "SessionLocal", Session)
    monkeypatch.setattr(dpp, "_get_db", Session)
    session = Session()
    yield session
    session.close()
    _removed_column.reset()
    _removed_column.reset_superseded()


def only_live(served, label=""):
    out = str(served).lower()
    assert "livemark" in out, f"{label}: the live row is missing, so the test proves nothing: {out[:400]}"
    for mark in ("Removedmark", "Replacedmark"):
        assert mark.lower() not in out, f"{label}: serves a {mark} row: {out[:600]}"


# ---- the DPP MCP connector -----------------------------------------------------

def test_dpp_updates(db):
    from services.mcp import dpp_tools

    served = dpp_tools.handle_dpp_updates()
    only_live(served["news"], "news")
    only_live(served["events"], "events")


@pytest.mark.parametrize("call", [
    lambda d: d.handle_search("ecodesign"),
    lambda d: d.handle_dpp_forum(),
    lambda d: d.handle_dpp_jrc(),
    lambda d: d._items("news"),
    lambda d: d.handle_dpp_consultations(),
], ids=["search", "forum", "jrc", "items", "consultations"])
def test_dpp_tools(db, call):
    from services.mcp import dpp_tools

    only_live(call(dpp_tools))


def test_dpp_ask(db):
    from services.mcp import dpp_tools

    only_live(dpp_tools.handle_ask_dpp("ecodesign workshop product passport"))


def test_dpp_fetch_by_id_answers_and_says_the_row_is_marked(db):
    from services.mcp import dpp_tools

    ids = dict(db.execute(text("SELECT title, id FROM economy_items WHERE body_code='dpp' AND item_type='news'")).fetchall())
    live = dpp_tools.handle_fetch(str(ids["ecodesign Livemark"]))["metadata"]
    assert "removed_date" not in live and "superseded_by" not in live
    assert dpp_tools.handle_fetch(str(ids["ecodesign Removedmark"]))["metadata"]["removed_date"] == "2026-12-29"
    assert dpp_tools.handle_fetch(str(ids["ecodesign Replacedmark"]))["metadata"]["superseded_by"] == "dpp:1"


# ---- chat ------------------------------------------------------------------------

def test_research_sources(db):
    from services.research import research_sources

    research_sources._feed_cache.clear()
    only_live(research_sources._fetch_economy_publications("eba", 8))


def test_chat_tender_context(db):
    from services.ai.tender_context_provider import TenderContextProvider

    only_live(TenderContextProvider._fetch_agency_opportunities(None, db, ["cyber"], 10))


def _chat(db, method, *args):
    from services.ai.context_builder import ContextBuilder

    return asyncio.run(getattr(ContextBuilder, method)(SimpleNamespace(db=db), *args))


def test_chat_consultations(db, engine, monkeypatch):
    import services.ai.context_builder

    monkeypatch.setattr(services.ai.context_builder, "SessionLocal", sessionmaker(bind=engine))
    entities = SimpleNamespace(dg_codes=[], policy_areas=[])
    only_live(_chat(db, "_fetch_public_consultations", "which consultations are open?", entities))


def test_chat_consultation_feedback_candidates(db, monkeypatch):
    """The keyword search that picks which consultation to fetch feedback for. No network: the HYS
    client is a stub that records which initiatives it was asked about."""
    from services.api_clients import have_your_say_feedback_client as hys

    asked = []

    class Stub:
        async def resolve_publication_ids(self, initiative_id):
            return [initiative_id]

        async def fetch_feedback(self, publication_id, limit=8):
            asked.append(str(publication_id))
            return []

    monkeypatch.setattr(hys, "get_have_your_say_feedback_client", Stub)
    _chat(db, "_fetch_consultation_feedback", "what did stakeholders say on the ecodesign consultation?", [])
    ids = dict(db.execute(text("SELECT '99' || id::text, title FROM economy_items WHERE item_type = 'consultation'")).fetchall())
    only_live([ids[i] for i in asked])


# ---- the calendar sync (writes what the calendar then shows) ----------------------

def test_calendar_jrc_workshops(db, monkeypatch):
    from services.scrapers.eu_calendar_sync_service import EUCalendarSyncService
    import services.sync.freshness

    monkeypatch.setattr(services.sync.freshness, "record_run", lambda *a, **k: None)
    service = EUCalendarSyncService(db)
    written = []
    monkeypatch.setattr(service, "_upsert_event", lambda _db, event, result: written.append(event))
    service.sync_jrc_product_bureau_workshops()
    only_live(written)


# ---- the Tenderator ----------------------------------------------------------------

def test_tenderator_portal_activity(db):
    from api.tenderator import get_portal_activity

    served = get_portal_activity(news_limit=10, events_limit=10, only_upcoming=True, current_user=None, db=db)
    only_live([served["news"]], "news")
    only_live([served["events"]], "events")


def test_tenderator_calendar(db):
    from api.tenderator import get_calendar_deadlines

    served = get_calendar_deadlines(months_ahead=12, only_open=True, current_user=None, db=db)
    only_live([i for i in served["items"] if i["source"] == "ft_events"])


def test_tenderator_fts_recipients(db):
    from api.tenderator import get_fts_recipients

    only_live(get_fts_recipients(opportunity_id=None, programme="Horizon", q=None, limit=10,
                                 current_user=None, db=db)["items"])


def test_tenderator_intl_coop_summary(db):
    from api.tenderator import get_intl_coop_summary

    served = get_intl_coop_summary(country="Kenya", programme=None, years_back=5, current_user=None, db=db)
    assert served["count"] == 1, served


def _feed(db, source, user_id=None):
    from api.tenderator import get_unified_feed

    user = SimpleNamespace(id=user_id or uuid.uuid4())
    return get_unified_feed(
        source=source, match_source="all", q=None, programme=None, eic_programme=None, body=None,
        framework_only=False, status_filter=None, lang=None, client_filter=None, personalised=False,
        external_action=False, beneficiary_country=None, limit=20, page=1, current_user=user, db=db)


@pytest.mark.parametrize("source", ["agency", "intl_coop"])
def test_tenderator_feed(db, source):
    served = _feed(db, source)
    only_live(served["items"])
    assert served["totals"][source] == 1, served["totals"]


def test_tenderator_matches(db):
    """The "your matches" view scores agency rows against the saved profile's keywords."""
    from models.tender import TenderProfile
    from models.user import User

    user = User(email=f"{uuid.uuid4().hex}@example.eu", password_hash="x", full_name="T")
    db.add(user)
    db.flush()
    db.add(TenderProfile(user_id=user.id, keywords=["cyber"]))
    db.commit()
    only_live(_feed(db, "matches", user.id)["items"])


def test_tenderator_bodies(db):
    from api.tenderator import get_bodies

    served = get_bodies(current_user=None, db=db)
    assert [(i["body_code"], i["total"]) for i in served["items"]] == [("enisa", 1)], served["items"]


def test_tenderator_dashboard_agency_count(db):
    from api.tenderator import get_dashboard_stats

    served = asyncio.run(get_dashboard_stats(current_user=SimpleNamespace(id=uuid.uuid4()), db=db))
    assert served["kpis"]["open_opportunities"] == 1, served


# ---- MEUB pages and the consultation mirror --------------------------------------

def test_public_consultations_page(db, monkeypatch):
    from api import public_consultations as page

    monkeypatch.setattr(page, "check_yellow_tier", lambda user: None)
    listed = page.get_consultations(
        status=None, consultation_type=None, dg=None, source=None, policy_area=None, search=None,
        closing_soon=None, min_relevance=None, my_interests=False, sort_by="end_date", sort_desc=False,
        limit=50, offset=0, current_user=SimpleNamespace(id=uuid.uuid4()), db=db)
    assert listed.total == 1
    only_live([i.title for i in listed.items], "list")
    only_live([d.code for d in page.get_dgs(db=db).dgs], "bodies filter")
    assert asyncio.run(page.get_sync_status(db=db)).total_consultations == 1


def test_dashboard_tile(db, monkeypatch):
    from api import dashboard

    monkeypatch.setattr(dashboard, "_policy_interests_for", lambda user: [])
    only_live(dashboard._tile_voice_opportunities(db, None))


def test_v2_consultations_all(db):
    from api.v2.consultations.consultations_all import _fetch

    only_live([r["title"] for r in _fetch(db, codes=None, institution=None, status=None,
                                           since=None, until=None, q=None)])


def test_mirror_sync_copies_only_live_rows(db):
    from scripts.sync_agency_consultations import _rows

    only_live([r["title"] for r in _rows(db)])


@pytest.mark.parametrize("module,function", [
    ("api.v2.ecb", "ecb_directory"), ("api.v2.eu_financial_institutions", "fin_directory")])
def test_v2_directory_counts(db, module, function):
    import importlib

    served = getattr(importlib.import_module(module), function)(request=None, db=db, user=None)
    counts = [c for b in served for c in b.item_counts.values()]
    assert counts and set(counts) == {1}, [b.item_counts for b in served]
