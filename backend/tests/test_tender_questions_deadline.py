"""O329 (Victor, 30 Dec 2026): TED's questions deadline (BT-13) has its own column, never the submission deadline."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from services.tenders.eforms_parser import EFormsParser
from services.tenders.search_fields import FIELDS, from_search, questions_deadline

FIXTURE = Path(__file__).parent / "fixtures" / "ted" / "sek_local_726269-2026.xml"


def test_the_search_asks_for_bt13():
    assert "BT-13(d)-Lot" in FIELDS and "BT-13(t)-Lot" in FIELDS


def test_bt13_is_read_with_its_time_and_zone():
    # 871259-2026 on TED, 30 Dec 2026: BT-13 22 Jan 11:00 (+01:00), tenders due 1 Feb
    notice = {"BT-13(d)-Lot": ["2027-01-22+01:00"], "BT-13(t)-Lot": ["11:00:00+01:00"],
              "deadline-receipt-tender-date-lot": ["2027-02-01+01:00"], "DD": ["2027-01-22T11:00:00+01:00"]}
    q = questions_deadline(notice)
    assert q == datetime(2027, 1, 22, 10, 0, tzinfo=timezone.utc)
    found = from_search(notice)
    assert found["questions_deadline"] == q
    assert found["submission_deadline"].date().isoformat() == "2027-02-01"


def test_no_bt13_means_no_questions_deadline_even_with_dd():
    # DD alone is never read: its meaning is TED's, BT-13's is the standard's
    assert questions_deadline({"DD": ["2027-01-08T14:00:00Z"]}) is None
    assert "questions_deadline" not in from_search({"DD": ["2027-01-08T14:00:00Z"]})


def test_the_first_lot_is_taken():
    q = questions_deadline({"BT-13(d)-Lot": ["2027-01-08Z", "2027-02-08Z"], "BT-13(t)-Lot": ["14:00:00Z", "09:00:00Z"]})
    assert q == datetime(2027, 1, 8, 14, 0, tzinfo=timezone.utc)


def test_the_xml_parser_reads_bt13_beside_the_deadline():
    parsed = EFormsParser().parse_to_tender_dict(FIXTURE.read_text(), "726269-2026")
    assert parsed["questions_deadline"] == datetime(2026, 11, 9, 23, 0, tzinfo=timezone.utc)
    assert parsed["submission_deadline"] != parsed["questions_deadline"]


def test_a_tender_item_carries_it_and_its_body_names_it():
    from api.v1 import w5_endpoints as w5
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    r = SimpleNamespace(
        id=1, publication_number="871259-2026", notice_id=None, form_type="competition", notice_subtype="16",
        contract_folder_id=None, title="A call", description="What is bought", official_name="A buyer",
        buyer_country="BEL", buyer_legal_type=None, buyer_level=None, procedure_type="open", cpv_codes=["72000000"],
        cpv_main="72000000", contract_nature="services", estimated_value=None, estimated_value_currency=None,
        publication_date=now, submission_deadline=now + timedelta(days=33), questions_deadline=now + timedelta(days=23),
        has_lots=False, lot_count=None, ted_url="https://ted.europa.eu/en/notice/871259-2026/html", documents_url=None,
        summary=None, sme_suitability_score=None, status="open", last_synced_at=None, updated_at=now, created_at=now,
        source="ted_api")
    item = w5.tender_item(r, {})
    assert item.questions_deadline == now + timedelta(days=23)
    assert item.deadline == now + timedelta(days=33)
    assert "Questions deadline" in item.body_txt


def test_the_model_and_daily_fetch_store_it():
    from models.tender import Tender
    assert "questions_deadline" in Tender.__table__.columns
    src = (Path(__file__).parents[1] / "scripts" / "fetch_tenders.py").read_text()
    assert 'questions_deadline=parsed_data.get("questions_deadline")' in src


def test_the_fill_writes_only_stated_bt13_and_stops_on_a_wall(monkeypatch):
    import importlib
    fill = importlib.import_module("scripts.fill_ted_questions_deadline")
    sets = []

    class Db:
        def execute(self, stmt, params=None):
            sql = str(stmt)
            if sql.lstrip().startswith("SELECT"):
                assert "questions_deadline IS NULL" in sql and "source = 'ted_api'" in sql
                return SimpleNamespace(fetchall=lambda: [SimpleNamespace(id=1, pub="1-2027"),
                                                         SimpleNamespace(id=2, pub="2-2027"),
                                                         SimpleNamespace(id=3, pub="3-2027")])
            assert "questions_deadline IS NULL" in sql      # never overwrites
            sets.append(params)
            return SimpleNamespace(rowcount=1)

        def commit(self):
            pass

        def close(self):
            pass

    answers = {"1-2027": {"BT-13(d)-Lot": ["2027-01-08Z"], "BT-13(t)-Lot": ["14:00:00Z"]},
               "2-2027": {"DD": ["2027-01-09T10:00:00Z"]}}               # DD alone: not a BT-13
    monkeypatch.setattr(fill, "SessionLocal", Db)
    monkeypatch.setattr(fill, "ask", lambda session, numbers: answers)
    monkeypatch.setattr(fill.time, "sleep", lambda s: None)
    assert fill.main(["--apply"]) == 0
    assert sets == [{"id": 1, "q": datetime(2027, 1, 8, 14, 0, tzinfo=timezone.utc)}]

    sets.clear()
    def wall(session, numbers):
        raise fill.Stopped("TED search answered HTTP 429")
    monkeypatch.setattr(fill, "ask", wall)
    assert fill.main(["--apply"]) == 1 and sets == []


def test_matched_scope_reads_only_open_matched_notices(monkeypatch):
    import importlib
    fill = importlib.import_module("scripts.fill_ted_questions_deadline")
    seen = []

    class Db:
        def execute(self, stmt, params=None):
            seen.append(str(stmt))
            return SimpleNamespace(fetchall=lambda: [])

        def commit(self):
            pass

        def close(self):
            pass
    monkeypatch.setattr(fill, "SessionLocal", Db)
    assert fill.main(["--matched"]) == 0
    assert "JOIN tender_matches" in seen[0] and "status = 'open'" in seen[0] and "questions_deadline IS NULL" in seen[0]
