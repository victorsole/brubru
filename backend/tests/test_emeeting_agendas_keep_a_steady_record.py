"""O276 (15 Dec 2026): ep_emeeting_agendas gets a change date, so a re-read must not look like a change.

Migration 329 puts the brubru_touch_if_changed trigger on the table: `updated_at` moves when a content
column differs. Re-reading eMeeting changed three things with nothing changed at the source:
- the meeting date of a meeting with several days or sittings: the archive stub gives one sitting,
  a different one from call to call (ITRE(2026)1130_1 stored 1 Dec, read again 30 Nov); the date
  is now the one two of three agree on (the OJ's date field, its first sitting, its reference);
- the event reference, for the same reason (ignored by the trigger, see the migration);
- the committee of a joint meeting, filed under whichever committee's window still listed it.
A joint meeting keeps its first committee.
"""
from __future__ import annotations

import pathlib
from datetime import date
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from scripts import sync_ep_emeeting as sync
from services.scrapers import ep_emeeting_client as em

MIGRATION = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "329_ep_emeeting_agendas_change_signal.sql"


def _sitting(title):
    return {"type": {"code": "SITT", "value": "1"}, "title": title, "number": None, "document_sets": []}


def _item(n, title):
    return {"type": None, "title": title, "number": n, "document_sets": [], "procedure_ref": None}


def test_the_first_sitting_day_is_the_meeting_date():
    items = [_sitting("1 December 2026, 09.00 - 12.30"), _sitting("30 November 2026, 15.00 - 18.30"),
             _item(1, "Adoption of agenda"), _sitting("1 December 2026, 14.30 - 18.30")]
    assert em.first_sitting_day(items) == date(2026, 11, 30)
    assert em.first_sitting_day([_sitting("7 December 2026, 14.30 - 19.15"),
                                 _sitting("7 December 2026, 19.15 - 19.30")]) == date(2026, 12, 7)


def test_no_readable_sitting_gives_no_date():
    assert em.first_sitting_day([]) is None
    assert em.first_sitting_day([_item(1, "4 November 2026 is not a sitting")]) is None
    assert em.first_sitting_day([_sitting("4 Novembre 2026, 09.00")]) is None     # not an English month
    assert em.first_sitting_day([_sitting("31 November 2026, 09.00")]) is None    # no such day


_DRAFT = {"type": "PR", "actors": [], "documents": [{"geproCode": "PR", "reference": "PE000.001", "visualReference": "PE000.001",
          "title": "Draft report", "documentLinks": [{"languages": [{"code": "EN", "url": "https://example.invalid/pe1.pdf"}]}]}]}


def _ms(day, hour=9):
    """Epoch milliseconds of `day` at `hour` Brussels time in winter (UTC+1), as eMeeting sends it."""
    from datetime import datetime, timezone, timedelta
    return int((datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc) - timedelta(hours=1)).timestamp() * 1000)


def _raw(sittings, day=None):
    return {"date": _ms(day) if day else None,
            "items": [{"type": {"code": "SITT", "value": "1"}, "title": t} for t in sittings]
            + [{"type": None, "title": "Adoption of agenda", "number": 1, "documentSets": [_DRAFT]}],
            "ojDocument": {"documentLinks": []}, "meetingReference": "ITRE(2026)1130_1"}


def test_the_row_takes_the_agendas_own_day_not_the_stubs():
    # The stub said 1 Dec on one read and 30 Nov on the next; the agenda itself says 30 Nov three times.
    stub = {"date": "01.12.2026", "ojReference": "ITRE(2026)1130_1", "eventReference": "24396268"}
    row = em.normalise_oj(stub, _raw(["30 November 2026, 15.00 - 18.30", "1 December 2026, 09.00 - 12.30"],
                                     day=date(2026, 11, 30)),
                          "ITRE", "Committee on Industry, Research and Energy")
    assert row["meeting_date"] == date(2026, 11, 30)
    assert row["title"].endswith("2026-11-30") and "2026-11-30" in row["body_txt"].splitlines()[0]


def test_the_meeting_day_is_the_one_two_of_three_agree_on():
    sit = lambda d: [_sitting(f"{d.day} {d.strftime('%B')} {d.year}, 09.30 - 12.30")]
    d12, d13, d17, d18 = date(2025, 5, 12), date(2025, 5, 13), date(2025, 3, 17), date(2025, 3, 18)
    # Measured cases (15 Dec 2026): ECON(2025)0512_1 lists its sittings on the 13th; OJ date and reference say the 12th.
    assert em.meeting_day({"date": _ms(d12)}, sit(d13), "ECON(2025)0512_1", None) == d12
    # JURI(2025)0317_1: OJ date and sittings say the 18th, the reference the 17th.
    assert em.meeting_day({"date": _ms(d18)}, sit(d18), "JURI(2025)0317_1", d17) == d18
    # PECH(2025)0318_1: the OJ date alone says the 17th.
    assert em.meeting_day({"date": _ms(d17)}, sit(d18), "PECH(2025)0318_1", d17) == d18
    # All three differ: the OJ's own date. Only the reference: that. Nothing readable: the stub's.
    assert em.meeting_day({"date": _ms(d12)}, sit(d13), "ECON(2025)0517_1", None) == d12
    assert em.meeting_day({}, [], "ECON(2025)0512_1", d13) == d12
    assert em.meeting_day({"date": "x"}, [], "not a reference", d13) == d13


def test_the_oj_date_is_read_as_a_brussels_day():
    # 23:30 UTC on 11 May is 01:30 on 12 May in Brussels (summer time).
    from datetime import datetime, timezone
    ms = int(datetime(2025, 5, 11, 23, 30, tzinfo=timezone.utc).timestamp() * 1000)
    assert em._oj_day(ms) == date(2025, 5, 12)
    assert em._oj_day(None) is None and em._oj_day("soon") is None


def _row(oj, code, name):
    stub = {"date": "14.12.2026", "ojReference": oj, "eventReference": "1"}
    return em.normalise_oj(stub, _raw(["14 December 2026, 09.00 - 12.30"]), code, name)


def test_with_committee_names_the_other_committee_everywhere():
    row = _row("CJ13(2026)1214_1", "CONT", "Committee on Budgetary Control")
    moved = em.with_committee(row, "BUDG", "Committee on Budgets")
    assert (moved["committee_code"], moved["committee_name"]) == ("BUDG", "Committee on Budgets")
    assert moved["title"].startswith("Committee on Budgets:") and moved["body_txt"].startswith("Committee on Budgets")
    assert "Budgetary Control" not in moved["body_html"]
    assert {k: v for k, v in moved.items() if k not in ("committee_code", "committee_name", "title", "body_txt", "body_html")} \
        == {k: v for k, v in row.items() if k not in ("committee_code", "committee_name", "title", "body_txt", "body_html")}


class _Db:
    """Answers the one lookup keep_home_committee makes, after compiling it for Postgres."""
    def __init__(self, home):
        self.home, self.asked = home, []

    def query(self, *cols):
        db = self

        class _Q:
            def filter(self, *crit):
                db.asked.extend(str(c.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
                                for c in crit)
                return self

            def first(self):
                return db.home
        return _Q()


def test_a_joint_meeting_keeps_the_committee_it_was_first_filed_under():
    row = _row("CJ13(2026)1214_1", "CONT", "Committee on Budgetary Control")
    db = _Db(SimpleNamespace(committee_code="BUDG", committee_name="Committee on Budgets"))
    kept = sync.keep_home_committee(db, row)
    assert kept["committee_code"] == "BUDG" and kept["title"].startswith("Committee on Budgets:")
    assert db.asked == ["ep_emeeting_agendas.oj_reference = 'CJ13(2026)1214_1'"]
    # The documents follow the agenda they are built from.
    docs = em.documents_from_agenda(kept)
    assert len(docs) == 1 and docs[0]["committee_code"] == "BUDG"


def test_a_new_joint_meeting_a_same_committee_read_and_a_committees_own_agenda_are_left_alone():
    joint = _row("CJ13(2026)1214_1", "CONT", "Committee on Budgetary Control")
    assert sync.keep_home_committee(_Db(None), joint) is joint
    assert sync.keep_home_committee(_Db(SimpleNamespace(committee_code="CONT", committee_name="x")), joint) is joint
    own = _row("ITRE(2026)1214_1", "ITRE", "Committee on Industry, Research and Energy")
    db = _Db(SimpleNamespace(committee_code="BUDG", committee_name="Committee on Budgets"))
    assert sync.keep_home_committee(db, own) is own and db.asked == []


def test_the_sync_refiles_before_it_writes_the_agenda_and_its_documents(monkeypatch):
    """Behaviour, not source order: the agenda AND its documents are written under the home committee."""
    calls = []
    joint = _row("CJ13(2026)1214_1", "CONT", "Committee on Budgetary Control")
    refiled = {**joint, "committee_code": "BUDG"}
    monkeypatch.setattr(sync, "keep_home_committee", lambda db, r: calls.append(("refile", r["committee_code"])) or refiled)
    monkeypatch.setattr(sync, "upsert", lambda db, r: calls.append(("agenda", r["committee_code"])) or (SimpleNamespace(id=1), False))
    monkeypatch.setattr(sync, "documents_from_agenda", lambda r: calls.append(("documents", r["committee_code"])) or [{"document_key": "k"}])
    monkeypatch.setattr(sync, "upsert_document", lambda db, d: calls.append(("document", d["agenda_id"])) or True)

    class _Session:
        def query(self, *a):
            return self

        def filter(self, *a):
            return self

        def scalar(self):
            return ["CONT"]

        def flush(self):
            pass

        def commit(self):
            calls.append(("commit",))

        def rollback(self):
            calls.append(("rollback",))

    stats = {"agendas": 0, "agendas_new": 0, "docs": 0, "docs_new": 0}
    outcome = {"skipped": 0}
    sync.write_agenda(_Session(), joint, {"CJ13(2026)1214_1": {"BUDG", "CONT"}}, True, stats, outcome)
    assert calls == [("refile", "CONT"), ("agenda", "BUDG"), ("documents", "BUDG"), ("document", 1), ("commit",)]
    assert stats == {"agendas": 1, "agendas_new": 0, "docs": 1, "docs_new": 1} and outcome["skipped"] == 0


def test_migration_329_dates_changes_and_ignores_what_a_re_read_rewrites():
    sql = MIGRATION.read_text()
    assert "brubru_touch_if_changed('updated_at', 'fetched_at,event_reference', 'first_seen')" in sql
    # Migration 332 adds committee_codes to the ignored columns, and changes the trigger BEFORE its fill.
    sql332 = (MIGRATION.parent / "332_ep_emeeting_agendas_committee_codes.sql").read_text()
    assert "brubru_touch_if_changed('updated_at', 'fetched_at,event_reference,committee_codes', 'first_seen')" in sql332
    assert sql332.index("CREATE TRIGGER") < sql332.index("UPDATE public.ep_emeeting_agendas")
    assert "BEFORE UPDATE ON public.ep_emeeting_agendas" in sql
    assert "max(doc.first_seen)" in sql and "greatest(a.fetched_at" in sql    # existing rows: newest document
    assert "SET NOT NULL" in sql and "SET DEFAULT now()" in sql
    from models.ep_emeeting_agenda import EpEmeetingAgenda
    col = EpEmeetingAgenda.__table__.c.updated_at
    assert col.nullable is False and col.server_default is not None
