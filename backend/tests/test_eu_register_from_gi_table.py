"""The EU register route is filled from eu_geographical_indications (the daily gi job's table), not
from a second read of eAmbrosia."""
import datetime as dt

import pytest

import core.database
from services.scrapers import eambrosia as e

API = {"giIdentifier": "EUGI1", "protectedNames": ["Tomate Canario"], "giType": "PGI", "productType": "FOOD",
       "countries": ["ES"], "status": "registered", "fileNumber": "PGI-ES-1", "euProtectionDate": "2026-08-12",
       "legalInstrument": {"text": "Reg. X"}, "producerGroupName": "Group", "producerGroupEmail": "a@b.eu",
       "cnClassification": [{"cnTranslation": "07 - VEGETABLES"}], "publications": [{"text": "OJ C 1"}]}


class Session:
    rows, sql = [], []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, statement):
        self.sql.append(str(statement))
        return self

    def mappings(self):
        return self.rows


@pytest.fixture
def table(monkeypatch):
    Session.rows, Session.sql = [API], []
    monkeypatch.setattr(core.database, "SessionLocal", Session)
    monkeypatch.setattr(e.requests, "get", lambda *a, **k: pytest.fail("eAmbrosia was read a second time"))
    return Session


def test_a_table_row_becomes_the_same_item_with_the_same_key(table):
    [item] = e.ingest_eambrosia_gis(fetch_bodies=True)
    assert item.public_url == e._REGISTER + "EUGI1" and item.guid == "EUGI1" and item.source_kind == "eambrosia"
    assert item.title == "Tomate Canario (PGI)"
    assert item.document_date == dt.datetime(2026, 8, 12, tzinfo=dt.timezone.utc)
    for line in ("Country: ES", "Publications: OJ C 1", "CN classification: 07 - VEGETABLES",
                 "Legal instrument: Reg. X", "Producer group e-mail: a@b.eu"):
        assert line in item.body_txt
    assert "source IN ('eambrosia', 'merged')" in table.sql[0]
    # every key the item is built from is selected under the API's own name
    assert all(f'"{k}"' in table.sql[0] or f" {k}," in table.sql[0] or table.sql[0].count(k) for k in API)


def test_an_empty_table_fails_instead_of_reading_nothing(table):
    table.rows = []
    with pytest.raises(RuntimeError):
        e.ingest_eambrosia_gis()
