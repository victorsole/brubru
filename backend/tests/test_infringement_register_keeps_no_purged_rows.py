"""28 Dec 2026: the register sync read the whole register and wrote back every closed pre-2019 case
the retention purge had just deleted, with new ids."""
import asyncio  # noqa: F401
from datetime import date
from pathlib import Path

import psycopg2
import pytest

from scripts import sync_infringement_register as job
from tests.test_cohesion_datasets_gone_are_marked import _Db
from tests.test_sync_reference_catalogues import server  # noqa: F401

MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "233_infringement_register.sql"


def _raw(number, day, active):
    return {"infringementNumber": number, "memberState": "Belgium", "leadDg": "Environment", "decisionType": "Closing",
            "decisionDate": day, "activeInfringementCase": active, "title": number}


RAW = [_raw("OLD-CLOSED", "01/03/2015", "no"), _raw("OLD-OPEN", "01/03/2015", "yes"),
       _raw("NEW-CLOSED", "01/03/2015", "no"), _raw("NEW-CLOSED", "02/04/2024", "no")]
REF = {"memberState": {"Belgium": "BE"}, "dg": {"Environment": "ENV"}, "decisionType": {"Closing": "C"},
       "decisionCategory": {"C": "CLOSING"}}


@pytest.fixture()
def table(server, monkeypatch):  # noqa: F811
    from scripts import _specialised_helpers
    dsn = dict(server)  # the shared fixture yields psycopg2 keywords since 4dfd7730d
    admin = psycopg2.connect(**dsn)
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute("DROP TABLE IF EXISTS infringement_cases, infringement_decisions")
    cur.execute("DO $$ BEGIN CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role; "
                "EXCEPTION WHEN duplicate_object THEN NULL; END $$")
    cur.execute(MIGRATION.read_text())
    monkeypatch.setattr(_specialised_helpers, "ChunkedDb", lambda: _Db(dsn))
    yield cur
    admin.close()


def _run(monkeypatch, raw):
    monkeypatch.setattr(job, "fetch_reference", lambda client: REF)
    monkeypatch.setattr(job, "fetch_register", lambda client: (raw, len(raw)))
    from services.sync import freshness
    monkeypatch.setattr(freshness, "record_run", lambda *a, **k: None)
    monkeypatch.setattr("sys.argv", ["x", "--apply"])
    return job.main()


def test_a_purged_case_is_not_written_back(table, monkeypatch):
    assert _run(monkeypatch, RAW) == 0
    table.execute("SELECT infringement_number, decision_date FROM infringement_decisions ORDER BY 1, 2")
    assert table.fetchall() == [("NEW-CLOSED", date(2015, 3, 1)), ("NEW-CLOSED", date(2024, 4, 2)),
                                ("OLD-OPEN", date(2015, 3, 1))]


def test_rows_waiting_for_the_purge_do_not_stop_the_sync(table, monkeypatch):
    _run(monkeypatch, RAW)
    table.execute("INSERT INTO infringement_decisions (infringement_number, decision_date, decision_type, last_seen_at) "
                  "VALUES ('OLD-CLOSED', '2015-03-01', 'Closing', '2026-01-01')")
    table.execute("INSERT INTO infringement_cases (infringement_number, active_case, latest_decision_date, last_seen_at) "
                  "VALUES ('OLD-CLOSED', false, '2015-03-01', '2026-01-01')")
    assert _run(monkeypatch, RAW) == 0
    table.execute("SELECT count(*) FROM infringement_cases WHERE infringement_number = 'OLD-CLOSED'")
    assert table.fetchone()[0] == 1          # left for the purge, not deleted as "unlisted"
