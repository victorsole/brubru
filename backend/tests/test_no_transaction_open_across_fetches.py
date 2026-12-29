"""No cron job holds a transaction open while it waits on the network or on a model.

The 5-minute idle-in-transaction cap ends such a connection, and the next statement fails: a
finished transcription or analysis was then thrown away while the job reported success.
Every stubbed fetch below records whether a transaction was open when it was called.
"""
from __future__ import annotations

import asyncio
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime
from types import SimpleNamespace

import psycopg2
import pytest
from sqlalchemy import Enum, text
from sqlalchemy.exc import DBAPIError, InternalError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateTable

from tests import pg_cluster


# ------------------------------------------------------------- what the cap raises
@pg_cluster.needs_postgres
def test_what_a_session_killed_by_the_cap_raises():
    with pg_cluster.cluster() as engine:
        with Session(engine) as db:
            db.execute(text("SET idle_in_transaction_session_timeout = '1s'"))
            db.commit()
            db.execute(text("SELECT 1"))
            time.sleep(2)
            with pytest.raises(DBAPIError) as caught:
                db.execute(text("SELECT 2"))
            # OperationalError ("server closed the connection") here; InternalError (25P03) where
            # the server's message is still read. Handlers must take both.
            assert isinstance(caught.value, (OperationalError, InternalError))
            assert caught.value.connection_invalidated
            db.rollback()
            assert db.execute(text("SELECT 3")).scalar() == 3


def test_psycopg2_names_the_cap_an_internal_error():
    assert issubclass(psycopg2.errors.IdleInTransactionSessionTimeout, psycopg2.InternalError)
    assert not issubclass(psycopg2.errors.IdleInTransactionSessionTimeout, psycopg2.OperationalError)


@pytest.mark.parametrize("module", ["scripts.fetch_institutional_news_bodies", "scripts.fetch_general_publication_bodies"])
@pytest.mark.parametrize("error", [OperationalError, InternalError])
def test_a_dropped_write_is_replayed_on_a_new_session(monkeypatch, module, error):
    import importlib
    mod = importlib.import_module(module)

    class Dropped:
        def execute(self, *a, **k): raise error("x", {}, Exception("gone"))
        def rollback(self): pass
        def close(self): pass

    fresh = FakeDB()
    monkeypatch.setattr(mod, "SessionLocal", lambda: fresh)
    session, saved = mod._commit(Dropped(), [("UPDATE a", {}), ("UPDATE b", {})])
    assert session is fresh and saved == [0, 0]
    monkeypatch.setattr(mod, "SessionLocal", Dropped)
    assert mod._commit(Dropped(), [("UPDATE a", {})])[1] is None


# ------------------------------------------------------------- helpers
class Rows(list):
    rowcount = 0

    def fetchall(self): return list(self)
    def fetchone(self): return self[0] if self else None
    def all(self): return list(self)
    def first(self): return self.fetchone()
    def mappings(self): return self

    def scalar(self):
        return self[0] if self else 0


class FakeDB:
    """A session that only knows whether a transaction is open."""

    def __init__(self, answers=()):
        self.answers = list(answers)   # (fragment of SQL, rows)
        self.open = False
        self.at_fetch: list[bool] = []

    def execute(self, sql, params=None):
        self.open = True
        for fragment, rows in self.answers:
            if fragment in str(sql):
                return Rows(rows)
        return Rows()

    def commit(self): self.open = False
    def rollback(self): self.open = False
    def close(self): self.open = False

    def fetched(self, value=None):
        self.at_fetch.append(self.open)
        return value


def row(**kw):
    return SimpleNamespace(**kw)


def run_main(monkeypatch, module, argv):
    monkeypatch.setattr(sys, "argv", ["x", *argv])
    out = module.main()
    return asyncio.run(out) if asyncio.iscoroutine(out) else out


@contextmanager
def tables(*models):
    with pg_cluster.cluster() as engine:
        for model in models:
            # The table alone: no indexes or foreign keys (NULLS NOT DISTINCT needs PostgreSQL 15).
            for column in model.__table__.columns:
                if isinstance(column.type, Enum):
                    column.type.create(engine, checkfirst=True)
            with engine.begin() as con:
                con.execute(CreateTable(model.__table__, include_foreign_key_constraints=[]))
        yield sessionmaker(bind=engine)


# ------------------------------------------------------------- 1. transcription
def _transcribe(monkeypatch, result, sabotage=None):
    """One PENDING meeting through transcribe_batch; returns (unsaved, the stored row, state at the call)."""
    from scripts import transcribe_pending_committees as job
    from services import committee_transcription_service as svc_mod
    from models.committee_meeting_transcript import CommitteeMeetingTranscript as T, TranscriptStatusEnum

    seen = {}
    with tables(T) as factory:
        with factory() as db:
            db.add(T(event_id="ev1", committee_code="ENVI", meeting_date=datetime(2026, 12, 1),
                     title="m", video_url="https://v.example/a", status=TranscriptStatusEnum.PENDING))
            db.commit()
        session = factory()
        monkeypatch.setattr(job, "SessionLocal", lambda: session)
        monkeypatch.setattr(job, "_priority_committees", lambda s: ["ENVI"])

        async def transcribe_meeting(**kw):
            seen["open"] = session.in_transaction()
            seen["video_url"] = kw["video_url"]
            if sabotage:
                with factory() as other:
                    other.execute(text(sabotage))
                    other.commit()
            return result

        monkeypatch.setattr(svc_mod, "get_committee_transcription_service",
                            lambda: SimpleNamespace(transcribe_meeting=transcribe_meeting))
        monkeypatch.setattr(sys, "argv", ["x", "--committee", "ENVI"])
        code = job.main()
        with factory() as db:
            stored = db.query(T).one()
            db.expunge(stored)
    return code, stored, seen


@pg_cluster.needs_postgres
def test_transcription_holds_no_transaction_and_is_saved(monkeypatch):
    code, stored, seen = _transcribe(monkeypatch, {"status": "completed", "transcript_text": "words", "word_count": 1})
    assert seen == {"open": False, "video_url": "https://v.example/a"}
    assert code == 0 and stored.status.value.lower() == "completed" and stored.transcript_text == "words"


@pg_cluster.needs_postgres
def test_a_transcription_that_cannot_be_saved_fails_the_run(monkeypatch):
    refuse = ("ALTER TABLE committee_meeting_transcripts ADD CONSTRAINT no_text "
              "CHECK (transcript_text IS NULL)")
    code, stored, _ = _transcribe(monkeypatch, {"status": "completed", "transcript_text": "words"}, sabotage=refuse)
    assert code == 1
    assert stored.status.value.lower() == "failed"
    assert stored.error_message == "the transcription result could not be saved"


# ------------------------------------------------------------- 2. legislative journey
def _journey(monkeypatch, failures):
    from services.analysis import legislative_journey_service as svc

    db = FakeDB([("FROM legislative_carriages", [{"id": "c1", "oeil_procedure_ref": "2026/0001(COD)"}])])
    writes = []

    def docs(d, ref):
        d.execute("SELECT docs")
        return [{"key": "proposal", "label": "P", "pdf_url": "u"}]

    def upsert(d, *a):
        writes.append(1)
        if len(writes) <= failures:
            raise OperationalError("INSERT", {}, Exception("server closed"))
        return {"status": "ready"}

    async def llm(*a):
        db.fetched()
        return {"summary": "s"}, "e", "m", None

    monkeypatch.setattr(svc, "resolve_doc_set", docs)
    monkeypatch.setattr(svc, "extract_many", lambda d, urls: {})
    monkeypatch.setattr(svc, "get_pdf_text", lambda d, u, **k: (d.execute("SELECT t"), {"text": "t", "char_count": 1})[1])
    monkeypatch.setattr(svc, "_call_llm", llm)
    monkeypatch.setattr(svc, "_upsert", upsert)
    monkeypatch.setattr(svc, "get_journey", lambda d, ref: None)
    monkeypatch.setattr(svc, "current_doc_set_hash", lambda d, ref: "h")
    db.query = lambda *a: SimpleNamespace(filter=lambda *f: SimpleNamespace(
        first=lambda: row(id="c1", oeil_procedure_ref="2026/0001(COD)")))
    return svc, db, writes


def test_the_model_is_called_with_no_transaction_open_and_a_dropped_write_is_retried(monkeypatch):
    svc, db, writes = _journey(monkeypatch, failures=1)
    out = asyncio.run(svc.generate_journey(db, row(id="c1", oeil_procedure_ref="2026/0001(COD)")))
    assert db.at_fetch == [False] and out == {"status": "ready"} and len(writes) == 2


def test_an_analysis_that_cannot_be_saved_fails_the_precompute(monkeypatch):
    svc, db, writes = _journey(monkeypatch, failures=9)
    from scripts import run_scheduled_service as runner

    async def no_pause(_):
        pass

    monkeypatch.setattr(svc.asyncio, "sleep", no_pause)
    monkeypatch.setattr(runner, "SessionLocal", lambda: db)
    out = asyncio.run(svc.precompute_tracked(db, limit=1))
    assert out["lost"] == 1 and out["generated"] == 0 and len(writes) == 2
    assert runner.main(["journey_precompute", "--limit", "1"]) == 1


def test_pdf_downloads_start_with_no_transaction_open(monkeypatch):
    from services.analysis import pdf_text_extractor as ex
    db = FakeDB()
    monkeypatch.setattr(ex, "fetch_pdf_bytes_many", lambda todo: db.fetched({}))
    ex.extract_many(db, ["u1"])
    monkeypatch.setattr(ex, "_fetch_pdf_bytes", lambda u: db.fetched(None))
    ex.get_pdf_text(db, "u1")
    assert db.at_fetch == [False, False]


# ------------------------------------------------------------- 3. general publications
def test_general_publication_batches_are_fetched_with_no_transaction_open(monkeypatch):
    from scripts import fetch_general_publication_bodies as job
    db = FakeDB([("FROM eu_general_publications", [row(id=1, cellar_uri="w1", blen=0, title="t")])])

    class Cellar:
        async def select(self, q):
            return db.fetched([])

    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "CellarSPARQLClient", Cellar)
    asyncio.run(job._run(row(table="eu_general_publications", all=False, limit=5, newest=True,
                             apply=True, workers=1, throttle=0)))
    assert db.at_fetch == [False]


# ------------------------------------------------------------- 4. Have Your Say
def test_have_your_say_reads_records_with_no_transaction_open(monkeypatch):
    from scripts import sync_have_your_say as job
    live = {"initiative_id": "9", "status": "open", "consultation_type": "x", "dg_responsible": "d",
            "title": "t", "end_date": None, "start_date": None}
    db = FakeDB([("SELECT initiative_id FROM public_consultations WHERE source", [("1",), ("2",)])])

    def drop(rows, existing, **k):
        db.fetched()
        return rows, 0, 0

    def fetch_one(iid):
        db.fetched()
        return [iid]

    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "fetch_all", lambda: ["raw"])
    monkeypatch.setattr(job, "SWEEP_COMPLETE", True)
    monkeypatch.setattr(job, "map_initiative", lambda it: dict(live, initiative_id=str(it)))
    monkeypatch.setattr(job, "drop_expired", drop)
    monkeypatch.setattr(job, "fetch_one", fetch_one)
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    run_main(monkeypatch, job, ["--apply"])
    assert db.at_fetch == [False, False, False]


# ------------------------------------------------------------- 5. OJ explanations
@pg_cluster.needs_postgres
def test_oj_explanations_are_asked_with_no_transaction_open(monkeypatch):
    from scripts import sync_oj as job
    from services.scrapers import oj_explainer
    from models.oj_entry import OjEntry

    with tables(OjEntry) as factory:
        db = factory()
        db.add(OjEntry(entry_key="k1", title="t", oj_date=date(2026, 12, 1), series="L", oj_number="1"))
        db.commit()
        seen = []

        async def explain_batch(items):
            seen.append(db.in_transaction())
            return {"k1": "plain words"}

        monkeypatch.setattr(oj_explainer, "explain_batch", explain_batch)
        assert asyncio.run(job._explain_pending(db, True)) == 1
        db.close()
        with factory() as check:
            assert check.query(OjEntry).one().plain_explanation == "plain words"
    assert seen == [False]


# ------------------------------------------------------------- 6 and the lower-risk loops
def test_news_bodies_are_fetched_with_no_transaction_open(monkeypatch):
    from scripts import fetch_institutional_news_bodies as job
    db = FakeDB([("FROM eu_news_items", [row(id=1, source_url="u", blen=0, src="", title="t")])])
    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "is_institutional", lambda u: True)
    monkeypatch.setattr(job, "fetch", lambda url, **k: db.fetched((None, None, "no")))
    run_main(monkeypatch, job, ["--all-institutions", "--apply", "--workers", "1"])
    assert db.at_fetch == [False]


def test_eprs_full_text_is_fetched_with_no_transaction_open(monkeypatch):
    from scripts import backfill_eprs_full_text as job
    db = FakeDB([("FROM eprs_publications", [row(id=1, html_url="u", pdf_url=None, have=0, title="t")])])
    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "is_institutional", lambda u: True)
    monkeypatch.setattr(job, "best_body", lambda r, render: db.fetched((None, "no")))
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    run_main(monkeypatch, job, ["--apply", "--workers", "1"])
    assert db.at_fetch == [False]


def test_call_budgets_are_read_with_no_transaction_open(monkeypatch):
    from scripts import backfill_call_budgets as job
    db = FakeDB([("ORDER BY deadline", [row(topic_id="A", title="a"), row(topic_id="B", title="b")]),
                 ("SELECT indicative_budget", [row(indicative_budget=5, budget_currency="EUR")])])
    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "fetch_budget", lambda t: db.fetched((5, "", [])))
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    run_main(monkeypatch, job, ["--apply"])
    assert db.at_fetch == [False, False]


def test_short_titles_are_resolved_with_no_transaction_open(monkeypatch):
    from scripts import backfill_carriage_short_titles as job
    db = FakeDB([("FROM legislative_carriages",
                  [{"id": 1, "title": "a", "oeil_procedure_ref": None},
                   {"id": 2, "title": "b", "oeil_procedure_ref": None}])])

    async def resolve(title, ref):
        return db.fetched(("Name", "curated"))

    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "_resolve", resolve)
    run_main(monkeypatch, job, ["--limit", "2"])
    assert db.at_fetch == [False, False]


class _Stop(BaseException):
    pass


def test_vote_pages_are_fetched_with_no_transaction_open(monkeypatch):
    from scripts import sync_ep_votes as job
    db = FakeDB([("FROM texts_adopted", [{"ta_reference": "r", "title": "t", "procedure_ref": None,
                                          "adoption_date": datetime(2026, 12, 1), "committees": [],
                                          "vote_results": None}])])

    class Browser:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False

        def fetch(self, *a, **k):
            db.fetched()
            raise _Stop

    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "WafBrowserFetcher", Browser)
    with pytest.raises(_Stop):
        job.run(None, None, None, 5, True, 1)
    assert db.at_fetch == [False]


def test_cellar_laws_are_confirmed_with_no_transaction_open(monkeypatch):
    from scripts import sync_eu_laws_from_cellar as job
    db = FakeDB()

    def confirm(rows):
        db.fetched()
        raise _Stop

    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "discover_celex", lambda c: [{"celex": "32026R0001"}])
    monkeypatch.setattr(job, "confirm_oj_only", confirm)
    with pytest.raises(_Stop):
        run_main(monkeypatch, job, ["--celex", "32026R0001"])
    assert db.at_fetch == [False]


def test_the_celex_audit_asks_cellar_with_no_transaction_open(monkeypatch):
    from scripts import audit_celex_exists as job
    db = FakeDB([("FROM eu_laws", [("32026R0001",)])])

    async def exists(celexes):
        return db.fetched(set(celexes))

    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "_exists", exists)
    run_main(monkeypatch, job, [])
    assert db.at_fetch == [False]


def test_the_sanctions_delta_asks_cellar_with_no_transaction_open(monkeypatch):
    from scripts import sync_sanctions_oj_delta as job
    db = FakeDB()

    async def acts(cutoff):
        db.fetched()
        raise _Stop

    def cutoff(d):
        d.execute("SELECT max")
        return date(2026, 1, 1)

    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "_commission_cutoff", cutoff)
    monkeypatch.setattr(job, "_acts_since", acts)
    with pytest.raises(_Stop):
        run_main(monkeypatch, job, [])
    assert db.at_fetch == [False]


@pg_cluster.needs_postgres
def test_commission_documents_are_enriched_with_no_transaction_open():
    from services.scrapers.commission_doc_sync_service import CommissionDocSyncService
    from models.commission_document import CommissionDocument

    with tables(CommissionDocument) as factory:
        db = factory()
        for n in (1, 2):
            db.add(CommissionDocument(reference=f"SWD(2026){n}", title=f"SWD document {n}",
                                      doc_type="SWD"))
        db.commit()
        seen = []
        service = CommissionDocSyncService(db=db)

        async def fetch(ref):
            seen.append(db.in_transaction())
            return SimpleNamespace(title="same", reference="same", dg_responsible=None, languages=[])

        service.client = SimpleNamespace(fetch_document_by_reference=fetch)
        service._to_api_reference = lambda ref: ref
        asyncio.run(service.enrich_documents(limit=5))
        db.close()
    assert seen == [False, False]


@pg_cluster.needs_postgres
def test_minutes_pdfs_are_fetched_with_no_transaction_open(monkeypatch):
    from services.scrapers.committee_minutes_sync_service import CommitteeMinutesSyncService
    from models.committee_minutes import CommitteeMinutes
    from scripts import extract_committee_minutes_pdfs as pdfs

    with tables(CommitteeMinutes) as factory:
        db = factory()
        for n in (1, 2):
            db.add(CommitteeMinutes(committee_code="ENVI", meeting_date=date(2026, 12, n),
                                    pdf_url=f"u{n}", pe_reference=f"PE{n}", title="m"))
        db.commit()
        seen = []

        def fetch_pdf(url):
            seen.append(db.in_transaction())
            raise ValueError("not a pdf")

        monkeypatch.setattr(pdfs, "fetch_pdf", fetch_pdf)
        CommitteeMinutesSyncService(db)._extract_pending_pdfs()
        db.close()
    assert seen == [False, False]


# ------------------------------------------------------------- writes that stay dropped
class RefusesWrites(FakeDB):
    """Reads work; every UPDATE meets a dropped connection, on every new session too."""

    def execute(self, sql, params=None):
        if str(sql).lstrip().upper().startswith("UPDATE"):
            raise OperationalError("UPDATE", {}, Exception("server closed"))
        return super().execute(sql, params)


BODY = "A long enough body. " * 200


def test_news_bodies_that_cannot_be_saved_fail_the_run(monkeypatch, capsys):
    from scripts import fetch_institutional_news_bodies as job
    db = RefusesWrites([("FROM eu_news_items", [row(id=1, source_url="u", blen=0, src="", title="A long enough body")]),
                        ("SELECT count(*)", [(0, 0, 0)])])
    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "is_institutional", lambda u: True)
    monkeypatch.setattr(job, "fetch", lambda url, **k: (BODY, None, None))
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    assert run_main(monkeypatch, job, ["--all-institutions", "--apply", "--workers", "1"]) == 1
    assert "1 fetched body(ies) could not be saved" in capsys.readouterr().out


def test_eprs_texts_that_cannot_be_saved_fail_the_run(monkeypatch):
    from scripts import backfill_eprs_full_text as job
    db = RefusesWrites([("FROM eprs_publications", [row(id=1, html_url="u", pdf_url=None, have=0, title="t")])])
    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setitem(job._commit.__globals__, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "is_institutional", lambda u: True)
    monkeypatch.setattr(job, "best_body", lambda r, render: (BODY, None))
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    assert run_main(monkeypatch, job, ["--apply", "--workers", "1"]) == 1


@pytest.mark.parametrize("refuse, code", [(True, 1), (False, 0)])
def test_publication_bodies_that_cannot_be_saved_fail_the_run(monkeypatch, refuse, code):
    from scripts import fetch_general_publication_bodies as job
    db = (RefusesWrites if refuse else FakeDB)(
        [("FROM eu_general_publications", [row(id=1, cellar_uri="w1", blen=0, title="t")])])

    class Cellar:
        async def select(self, q):
            return [{"w": {"value": "w1"}, "doc_date": {"value": "2026-01-01"}}]

    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "CellarSPARQLClient", Cellar)
    monkeypatch.setattr(job, "pick", lambda m: ("manif", "pdf"))
    monkeypatch.setattr(job, "fetch_one", lambda m, t: (BODY, "<p>x</p>", None))
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    got = asyncio.run(job._run(row(table="eu_general_publications", all=False, limit=5, newest=True,
                                   apply=True, workers=1, throttle=0)))
    assert got == code


# ------------------------------------------------------------- committee priority, video links
@pg_cluster.needs_postgres
def test_a_failed_priority_lookup_does_not_poison_the_session(caplog):
    from scripts import transcribe_pending_committees as job

    with pg_cluster.cluster() as engine:
        with engine.begin() as con:
            con.execute(text("CREATE TABLE users (policy_interests text)"))   # the carriages table is missing
        with Session(engine) as db:
            assert job._priority_committees(db)
            assert "PI-committee lookup failed" not in caplog.text             # the second lookup still ran
        with engine.begin() as con:
            con.execute(text("DROP TABLE users"))                              # now the second lookup fails
        with Session(engine) as db:
            assert job._priority_committees(db)
            assert db.execute(text("SELECT 1")).scalar() == 1


@pg_cluster.needs_postgres
def test_video_links_are_checked_with_no_transaction_open(monkeypatch):
    import urllib.request
    from scripts import transcribe_pending_committees as job
    from models.committee_meeting_transcript import CommitteeMeetingTranscript as T, TranscriptStatusEnum

    with tables(T) as factory:
        db = factory()
        for n in (1, 2):
            db.add(T(event_id=f"ev{n}", committee_code="ENVI", meeting_date=datetime(2026, 9, n), title="m",
                     multimedia_url=f"https://m/x_2026090{n}-1000-COMMITTEE-ENVI_vd",
                     status=TranscriptStatusEnum.PENDING))
        db.commit()
        seen = []

        def urlopen(url, timeout=0):
            seen.append(db.in_transaction())
            return SimpleNamespace(read=lambda n: b"EXT-X-MEDIA:TYPE=AUDIO")

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        assert job._resolve_video_urls(db) == 2
        db.close()
        with factory() as check:
            assert all(r.video_url for r in check.query(T))
    assert seen == [False, False]


# ------------------------------------------------------------- manual journey backfill
def test_the_journey_backfill_exits_1_on_a_lost_analysis(monkeypatch):
    from scripts import backfill_journeys as job
    carriage = row(id="c1", oeil_procedure_ref="2026/0001(COD)")
    db = FakeDB()
    db.query = lambda *a: SimpleNamespace(filter=lambda *f: SimpleNamespace(first=lambda: carriage))

    async def lose(d, c):
        raise job.JourneyNotSaved("2026/0001(COD)")

    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "_candidate_ids", lambda tracked: ["c1"])
    monkeypatch.setattr(job, "get_journey", lambda d, ref: None)
    monkeypatch.setattr(job, "generate_journey", lose)
    assert run_main(monkeypatch, job, []) == 1

    async def fine(d, c):
        return {"status": "ready"}

    monkeypatch.setattr(job, "generate_journey", fine)
    assert run_main(monkeypatch, job, []) == 0
