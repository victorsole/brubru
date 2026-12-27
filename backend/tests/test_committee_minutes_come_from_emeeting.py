"""Minutes eMeeting lists and the committee pages never gave: added by one writer, both sets of a
day once the key allows it, PE numbers only in pe_reference, no existing row touched."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

from api.v1 import committees as v1
from scripts import sync_committee_minutes_emeeting as job
from services.scrapers.committee_minutes_sync_service import CommitteeMinutesSyncService

LISTED = [
    ("AFET", "PE797.576", "Extraordinary meeting of AFET of Wednesday, 4 November 2026", "u1"),
    ("AFET", "PE797.576", "Extraordinary meeting of AFET of Wednesday, 4 November 2026", "u1-again"),
    ("BUDG", "PE797.593", "Committee meeting of BUDG from Wednesday, 4 November 2026 to Thursday, 5 November 2026", "u2"),
    ("DEVE", "PE791.000", "Committee meeting of DEVE of Monday, 13 July 2026", "u3"),
    ("AFET", "PE797.999", "Committee meeting of AFET of Wednesday, 4 November 2026", "u4"),
    ("ECON", "PE700.000", "Committee meeting of ECON of Monday, 3 April 2023", "u5"),
    ("ECON", "PE797.001", "Committee meeting of ECON", "u6"),
]
HELD = [("DEVE", "PE791.000v01-00", datetime(2026, 7, 13), None)]
# The joint procedure sorts first in eMeeting and is not a PE number.
INTA = [("INTA", "1308485", "Joint meeting of INTA of Monday, 14 October 2024", "j"),
        ("INTA", "PE765.113", "Committee meeting of INTA of Monday, 14 October 2024", "own")]


def test_only_missing_minutes_are_planned():
    rows, skipped = job.plan(LISTED, HELD, pe_key=False)
    assert [(r["code"], r["pe"]) for r in rows] == [("AFET", "PE797.576"), ("BUDG", "PE797.593")]
    assert rows[0]["day"] == datetime(2026, 11, 4) and rows[1]["day_end"] == datetime(2026, 11, 5)
    assert rows[0]["title"] == "MINUTES - Wednesday, 4 November 2026"
    assert skipped["held"] == 1 and skipped["older"] == 1
    assert skipped["no_date"] == ["ECON PE797.001"] and len(skipped["same_day"]) == 1


def test_until_the_new_key_the_committees_own_minutes_keep_the_day():
    rows, skipped = job.plan(INTA, [], pe_key=False)
    assert [(r["pe"], r["doc"]) for r in rows] == [("PE765.113", None)]
    assert skipped["same_day"] == ["INTA 2024-10-14 1308485"]


def test_with_the_new_key_both_sets_are_held_and_a_non_pe_reference_is_not_a_pe_number():
    rows, _ = job.plan(INTA, [], pe_key=True)
    assert [(r["pe"], r["doc"]) for r in rows] == [("PE765.113", None), (None, "1308485")]
    held = [("INTA", r["pe"], r["day"], r["doc"]) for r in rows]
    assert job.plan(INTA, held, pe_key=True)[0] == []


class Conn:
    def __init__(self, listed, held, new_key=False):
        self.listed, self.held, self.new_key = listed, held, new_key
        self.inserted, self.committed = [], False

    def execute(self, stmt, params=None):
        answers = {id(job.LISTED): self.listed, id(job.HELD): self.held,
                   id(job.NEW_KEY): [(1,)] if self.new_key else []}
        if id(stmt) in answers:
            return SimpleNamespace(fetchall=lambda: answers[id(stmt)])
        self.inserted.append(params["pe"] or params["doc"])

    def commit(self):
        self.committed = True


class Session:
    """The old page listing's view of the same two rows."""
    def __init__(self, rows):
        self.rows, self.added = rows, []

    def query(self, _model):
        return SimpleNamespace(filter=lambda *a: SimpleNamespace(all=lambda: self.rows))

    def add(self, row):
        self.added.append(row)


def test_both_writers_on_a_day_with_two_sets():
    wet = Conn(INTA, [], new_key=True)
    assert job.run(wet, True) == 0 and wet.inserted == ["PE765.113", "1308485"] and wet.committed
    own = SimpleNamespace(pe_reference="PE765.113", pdf_url=None, document_reference=None, doc_url=None,
                          publication_date=None, meeting_date_end=None, title="old", last_updated=None)
    joint = SimpleNamespace(**{**vars(own), "pe_reference": None, "document_reference": "1308485"})
    db = Session([joint, own])
    item = SimpleNamespace(committee_code="INTA", meeting_date=datetime(2024, 10, 14), meeting_date_end=None,
                           pe_reference="PE765.113v01-00", document_reference="INTA_PV", title="new",
                           pdf_url="p", doc_url=None, publication_date=None, source_url="s")
    old = CommitteeMinutesSyncService(db=db)
    assert old._upsert_minutes(item, skip_existing=True) == "updated"
    assert own.title == "new" and joint.title == "old"
    item.pe_reference = "PE999.999"
    assert old._upsert_minutes(item, skip_existing=True) == "skipped" and db.added == []


def test_dry_run_writes_nothing_and_an_empty_list_fails():
    dry = Conn(LISTED, HELD)
    assert job.run(dry, False) == 0 and dry.inserted == [] and not dry.committed
    assert job.run(Conn([], HELD), False) == 1


def test_the_route_says_when_a_text_is_not_extracted_yet(monkeypatch):
    monkeypatch.setattr(v1, "stable", lambda query: query)
    row = SimpleNamespace(
        id="00000000-0000-0000-0000-000000000003", committee_code="INTA", meeting_date=datetime(2026, 11, 4),
        title="MINUTES", pe_reference="PE797.576", document_reference=None, pdf_url="https://example.invalid/a.pdf",
        doc_url=None, source_url=None, agenda_items=[], votes=[], decisions=[], attendees_count=None,
        has_full_text=False, full_text=None, first_seen=datetime(2026, 12, 27), last_updated=datetime(2026, 12, 27))

    class Query:
        def __getattr__(self, name):
            if name == "count":
                return lambda: 1
            if name == "all":
                return lambda: [row]
            return lambda *a, **k: self

    out = asyncio.run(v1.list_committee_minutes(request=None, code="INTA", published_from=None, published_to=None,
                                                limit=10, page=1, user=None,
                                                db=SimpleNamespace(query=lambda _m: Query())))
    assert out.data[0].text_status == "text not extracted yet" and out.data[0].body_txt is None
    row.full_text = "Minutes text"
    out = asyncio.run(v1.list_committee_minutes(request=None, code="INTA", published_from=None, published_to=None,
                                                limit=10, page=1, user=None,
                                                db=SimpleNamespace(query=lambda _m: Query())))
    assert out.data[0].text_status == "extracted"
