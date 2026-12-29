"""B168 (29 Dec 2026): notices stored without XML are filled from the search API's own fields."""
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from scripts import refill_ted_from_search as job
from services.tenders.search_fields import from_search
from services.tenders.status import invites
from tests.test_sync_reference_catalogues import server  # noqa: F401

AWARD = {"publication-number": "2-2026", "form-type": "result", "notice-type": "can-standard",
         "main-classification-proc": ["32321200"], "classification-cpv": ["32321200", "31600000", "32321200"],
         "description-proc": {"fra": "Location  de son"}, "description-lot": {"fra": ["Lot A", "Lot B"]},
         "contract-nature": ["supplies", "supplies"], "estimated-value-lot": ["10", "20"],
         "estimated-value-cur-lot": ["SEK", "SEK"]}
CALL = {"publication-number": "1-2026", "form-type": "competition", "notice-type": "cn-standard",
        "estimated-value-proc": "500", "estimated-value-cur-proc": "PLN",
        "deadline-receipt-tender-date-lot": ["2027-03-13+01:00"],
        "deadline-receipt-tender-time-lot": ["12:00:00+01:00"], "buyer-legal-type": ["la"]}


def test_only_the_columns_own_words_are_read():
    got = from_search(AWARD)
    assert got["form_type"] == "result" and got["cpv_codes"] == ["32321200", "31600000"]
    assert got["description"] == "Location de son\n\nLot A\n\nLot B"
    assert (got["estimated_value"], got["estimated_value_currency"]) == (30.0, "SEK")
    odd = from_search({"form-type": "can-new-kind", "contract-nature": ["combined"],
                       "estimated-value-lot": ["10"], "estimated-value-cur-lot": ["EUR"],
                       "description-lot": {"eng": ["a", "b"]}})
    assert "form_type" not in odd and "contract_nature" not in odd and "estimated_value" not in odd
    call = from_search(CALL)
    assert call["submission_deadline"].isoformat() == "2027-03-13T12:00:00+01:00"
    assert call["buyer_level"] == "local"


@pytest.fixture()
def db(server, monkeypatch):  # noqa: F811
    engine = create_engine("postgresql+psycopg2://t@/postgres", connect_args={"host": server})
    with engine.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS tenders"))
        c.execute(text(
            "CREATE TABLE tenders (publication_number varchar PRIMARY KEY, source varchar, xml_content text, "
            "publication_date timestamptz, form_type varchar, notice_subtype varchar, cpv_main varchar, "
            "cpv_codes varchar[], description text, estimated_value float8, estimated_value_currency varchar "
            "DEFAULT 'EUR', contract_nature varchar, submission_deadline timestamptz, buyer_legal_type varchar, "
            "buyer_level varchar, status varchar, updated_at timestamptz)"))
        for pub, cpv, xml, form in (("1-2026", "99999999", None, None), ("2-2026", None, None, None),
                                    ("3-2026", None, "<x/>", None), ("4-2026", None, None, "competition")):
            c.execute(text("INSERT INTO tenders (publication_number, source, xml_content, form_type, cpv_main, "
                           "publication_date, status) VALUES (:p, 'ted_api', :x, :f, :c, '2026-10-15+02', 'unknown')"),
                      {"p": pub, "x": xml, "f": form, "c": cpv})
    monkeypatch.setattr(job, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    return engine


class _Session:
    headers: dict = {}

    def __init__(self, status=200):
        self.status = status

    def post(self, url, json, timeout):
        status = self.status

        class A:
            status_code = status

            def json(_):
                return {"notices": [CALL, AWARD, {"publication-number": "3-2026", "form-type": "result"}],
                        "totalNoticeCount": 3}
        return A()


def _rows(engine):
    with engine.connect() as c:
        return {r.publication_number: r for r in c.execute(text("SELECT * FROM tenders")).fetchall()}


def test_apply_fills_only_empty_columns_and_an_award_is_no_opportunity(db, monkeypatch):
    monkeypatch.setattr(job.requests, "Session", _Session)
    assert job.main(["--apply"]) == 0
    got = _rows(db)
    assert got["1-2026"].cpv_main == "99999999" and got["1-2026"].form_type == "competition"
    assert (got["1-2026"].estimated_value, got["1-2026"].estimated_value_currency, got["1-2026"].status) == (500, "PLN", "open")
    assert got["2-2026"].status == "closed" and got["2-2026"].estimated_value_currency == "SEK"
    assert got["3-2026"].form_type is None and got["4-2026"].description is None     # not targets
    with db.connect() as c:
        from sqlalchemy import column, select, table
        t = table("tenders", column("publication_number"), column("form_type"))
        listed = {r[0] for r in c.execute(select(t.c.publication_number).where(invites(t.c.form_type)))}
    assert "2-2026" not in listed


def test_a_dry_run_writes_nothing_and_a_wall_stops(db, monkeypatch, capsys):
    monkeypatch.setattr(job.requests, "Session", _Session)
    assert job.main([]) == 0
    assert all(r.description is None for r in _rows(db).values())
    assert "found 2 of 2" in capsys.readouterr().out
    monkeypatch.setattr(job.requests, "Session", lambda: _Session(429))
    assert job.main(["--apply"]) == 1
    assert "HTTP 429" in capsys.readouterr().out and _rows(db)["2-2026"].status == "unknown"


def test_the_ingest_keeps_what_the_search_says_when_there_is_no_xml():
    from scripts.fetch_tenders import TenderFetcher
    from services.tenders.sme_scorer import SMEScorer

    fetcher = TenderFetcher.__new__(TenderFetcher)
    fetcher.scorer, fetcher.all_notices = SMEScorer(), True
    tender = fetcher._create_tender({**AWARD, "ND": "2-2026", "PD": "2026-10-15+02:00"}, None)
    assert (tender.form_type, tender.cpv_codes, tender.estimated_value_currency) == ("result", ["32321200", "31600000"], "SEK")
    assert tender.description.startswith("Location de son") and tender.xml_content is None


def test_a_dropped_connection_is_asked_once_more_and_no_more(db, monkeypatch, capsys):
    drops = []

    class Dropping(_Session):
        times = 1

        def post(self, url, json, timeout):
            if len(drops) < self.times:
                drops.append(1)
                raise job.requests.ConnectionError("closed")
            return super().post(url, json, timeout)

    monkeypatch.setattr(job.requests, "Session", Dropping)
    assert job.main([]) == 0 and len(drops) == 1
    drops.clear()
    Dropping.times = 2
    assert job.main([]) == 1 and len(drops) == 2
    assert "Stopped: closed" in capsys.readouterr().out


def test_a_count_one_above_the_pages_warns_and_a_timeout_stops(db, monkeypatch, capsys):
    class Short(_Session):
        extra = {"totalNoticeCount": 4}

        def post(self, url, json, timeout):
            answer = super().post(url, json, timeout)
            body = {**answer.json(), **self.extra}
            answer.json = lambda: body
            return answer

    monkeypatch.setattr(job.requests, "Session", Short)
    assert job.main([]) == 0
    assert "TED sent 3 of the 4 it counts" in capsys.readouterr().out
    Short.extra = {"timedOut": True}
    assert job.main([]) == 1
    assert "TED timed out" in capsys.readouterr().out


def test_a_value_we_hold_is_never_overwritten(db, monkeypatch):
    with db.begin() as c:
        c.execute(text(
            "UPDATE tenders SET description = 'ours', cpv_codes = ARRAY['99999999'], estimated_value = 7, "
            "estimated_value_currency = 'CZK', notice_subtype = 'ours', contract_nature = 'works', "
            "submission_deadline = '2027-01-01+00', buyer_legal_type = 'cga', buyer_level = 'central' "
            "WHERE publication_number = '1-2026'"))
    before = _rows(db)["1-2026"]
    monkeypatch.setattr(job.requests, "Session", _Session)
    assert job.main(["--apply"]) == 0
    after = _rows(db)["1-2026"]
    for column in job.COLUMNS:
        if column != "form_type":
            assert getattr(after, column) == getattr(before, column), column
    assert after.estimated_value_currency == "CZK" and after.form_type == "competition"


def test_a_row_with_xml_or_a_type_is_no_target_and_the_update_itself_refuses_it(db, monkeypatch, capsys):
    monkeypatch.setattr(job.requests, "Session", _Session)
    assert job.main([]) == 0
    assert "[INFO] 2 notices without XML or notice type" in capsys.readouterr().out
    # a row that gained its XML or its type between the read and the write
    found = from_search(AWARD)
    assert job.write([("3-2026", found), ("4-2026", found)]) == 0
    got = _rows(db)
    assert got["3-2026"].form_type is None and got["3-2026"].description is None
    assert got["4-2026"].form_type == "competition" and got["4-2026"].description is None
