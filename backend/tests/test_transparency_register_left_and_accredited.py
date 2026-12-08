"""The Transparency Register endpoint says who has LEFT the register, and who holds the passes.

Measured 8 Dec 2026 against the register's official daily file (18,197 organisations): Brubru held
19,796 rows. Nothing was missing, and 1,599 organisations that had left since May were still served
as if registered, because the nightly job only added and updated (O263). The same job rewrote all
18,000 rows every night with updated_at = now(), so `updated_date` said the whole register changed
nightly. The register's second daily file, the persons holding a European Parliament pass, was not
loaded at all.

Two halves: the job's own decisions (when a file may be trusted to say who is gone), and the routes
driven through FastAPI with a fake session that records the SQL they send.
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
for _p in (str(_BACKEND), str(_BACKEND / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from core.database import get_db  # noqa: E402
from api.v1._deps import api_user_with_rate_limit  # noqa: E402
from api.v2 import transparency_register as v2_tr  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "backfill_eu_transparency_register", _BACKEND / "scripts" / "backfill_eu_transparency_register.py")
job = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(job)

EXPORT = datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc)


# ----------------------------- the job -----------------------------

def test_the_upsert_writes_only_when_something_changed():
    sql = job.UPSERT_SQL
    assert "IS DISTINCT FROM" in sql
    # every data column is compared, so no change can be missed
    for col in job._DATA_COLUMNS:
        assert f"eu_transparency_register.{col}" in sql and f"EXCLUDED.{col}" in sql
    assert len(job._DATA_COLUMNS) >= 45
    assert "last_update_date" in job._DATA_COLUMNS and "body_text" in job._DATA_COLUMNS
    assert "{" not in sql, "an unfilled placeholder would reach PostgreSQL"


def test_an_organisation_that_comes_back_is_registered_again():
    sql = job.UPSERT_SQL
    assert "removed_from_register_at = NULL" in sql
    # a returning organisation whose data did not change must still be written
    assert "eu_transparency_register.removed_from_register_at IS NOT NULL" in sql


def test_a_complete_file_is_trusted():
    job.check_complete(18197, 18197, 0, EXPORT, 18200)


@pytest.mark.parametrize("parsed,declared,errors,export,known,why", [
    (9000, 18197, 0, EXPORT, 18200, "cut download"),
    (18197, 18197, 3, EXPORT, 18200, "records that failed"),
    (18197, None, 0, EXPORT, 18200, "no declared count"),
    (18197, 18197, 0, None, 18200, "no export date"),
    (100, 100, 0, EXPORT, 18200, "a file that agrees with itself and holds a fraction of the register"),
])
def test_a_file_that_cannot_be_trusted_marks_nobody(parsed, declared, errors, export, known, why):
    with pytest.raises(job.IncompleteFile):
        job.check_complete(parsed, declared, errors, export, known)


def test_the_first_load_of_an_empty_table_is_allowed():
    job.check_complete(8950, 8950, 0, EXPORT, 0)


def test_departed_organisations_get_the_files_export_date():
    class Db:
        def __init__(self):
            self.calls = []
            self.cur = type("C", (), {"rowcount": 7})()

        def execute(self, sql, params=None):
            self.calls.append((sql, params))

    db = Db()
    assert job.mark_departed(db, ["a-1", "b-2"], EXPORT) == 7
    sql, params = db.calls[0]
    assert params == {"seen": ["a-1", "b-2"], "export_date": EXPORT}
    assert "removed_from_register_at IS NULL" in sql, "an earlier departure date must not be overwritten"
    assert "NOT (identification_code = ANY(%(seen)s))" in sql
    assert "updated_at = NOW()" in sql, "a client syncing on updated_date must see the departure"


ACCREDITED = b"""<?xml version='1.1' encoding='UTF-8'?>
<ListOfAccreditedPerson xmlns="http://intragate.ec.europa.eu/transparencyregister/odp">
  <metaData xmlns=""><exportDate>2026-12-07T21:01:44.915+00:00</exportDate><numberOfIR>2</numberOfIR></metaData>
  <resultList xmlns="">
    <accreditedPerson><firstName>Test</firstName><lastName>Person One</lastName>
      <orgIdentificationCode>000000000000-01</orgIdentificationCode><orgName>Example &amp; Partners</orgName>
      <accreditationStartDate>25/02/2026</accreditationStartDate><accreditationEndDate>24/02/2027</accreditationEndDate>
    </accreditedPerson>
    <accreditedPerson><firstName>Test</firstName><lastName>Person Two</lastName>
      <orgIdentificationCode>000000000000-02</orgIdentificationCode><orgName>Example Association</orgName>
      <accreditationStartDate>03/11/2026</accreditationStartDate><accreditationEndDate>02/11/2027</accreditationEndDate>
    </accreditedPerson>
  </resultList>
</ListOfAccreditedPerson>"""


def test_the_accredited_persons_file_is_read_with_day_first_dates():
    persons, export, declared = job.parse_accredited(ACCREDITED)
    assert declared == 2 and len(persons) == 2
    assert export == datetime(2026, 12, 7, 21, 1, 44, 915000, tzinfo=timezone.utc)
    assert persons[0] == {
        "org_identification_code": "000000000000-01", "org_name": "Example & Partners",
        "first_name": "Test", "last_name": "Person One",
        "accreditation_start_date": "2026-02-25", "accreditation_end_date": "2027-02-24"}
    # 03/11 is 3 November, not 11 March
    assert persons[1]["accreditation_start_date"] == "2026-11-03"


def test_the_metadata_is_read_from_the_files_own_head(tmp_path):
    f = tmp_path / "tr.xml"
    f.write_bytes(b"<?xml version='1.1'?><ListOfIRPublicDetail><metaData>"
                  b"<exportDate>2026-12-07T21:00:00.032+00:00</exportDate><numberOfIR>18197</numberOfIR></metaData>")
    export, declared = job.read_metadata(f)
    assert declared == 18197 and export.date() == date(2026, 12, 7)
    f.write_bytes(b"<html>blocked</html>")
    assert job.read_metadata(f) == (None, None)


# ----------------------------- the routes -----------------------------

NOW = datetime(2026, 12, 8, 3, 0, tzinfo=timezone.utc)
ORG_IN = {"id": 1, "identification_code": "000000000000-01", "original_name": "Example & Partners",
          "registration_category": "Companies & groups", "head_office_country": "BELGIUM",
          "public_url": "https://transparency-register.europa.eu/search-detail_en?id=000000000000-01",
          "registration_date": NOW, "last_update_date": NOW, "updated_at": NOW, "has_body": True,
          "removed_from_register_at": None, "body_text": "Goals " + "x" * 600, "body_html": "<p>Goals</p>",
          "fetched_at": NOW}
ORG_LEFT = {**ORG_IN, "id": 2, "identification_code": "000000000000-02", "original_name": "Example Association",
            "removed_from_register_at": datetime(2026, 9, 19, 21, 0, tzinfo=timezone.utc)}
PERSON = {"id": 5, "org_identification_code": "000000000000-01", "org_name": "Example & Partners",
          "first_name": "Test", "last_name": "Person One", "accreditation_start_date": date(2026, 2, 25),
          "accreditation_end_date": date(2027, 2, 24), "removed_from_file_at": None,
          "first_seen": NOW, "last_updated": NOW}


class _Result:
    def __init__(self, rows=None, scalar=None):
        self._rows, self._scalar = rows or [], scalar

    def scalar(self):
        return self._scalar

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


class FakeSession:
    """Answers the shapes the routes send, and filters on the SQL they actually wrote."""

    def __init__(self):
        self.sql: list[str] = []

    def execute(self, stmt, params=None):
        sql = " ".join(str(stmt).split())
        self.sql.append(sql)
        params = params or {}
        if "eu_transparency_register_accredited_persons" in sql:
            rows = [PERSON]
            if "COUNT(*)" in sql:
                return _Result(scalar=len(rows))
            return _Result(rows)
        orgs = [ORG_IN, ORG_LEFT]
        if "removed_from_register_at IS NULL" in sql:
            orgs = [o for o in orgs if o["removed_from_register_at"] is None]
        elif "removed_from_register_at IS NOT NULL" in sql:
            orgs = [o for o in orgs if o["removed_from_register_at"] is not None]
        if "identification_code = :code" in sql:
            orgs = [o for o in [ORG_IN, ORG_LEFT] if o["identification_code"] == params["code"]]
        if "COUNT(*)" in sql and "GROUP BY" not in sql:
            return _Result(scalar=len(orgs))
        if "GROUP BY registration_category" in sql:
            return _Result([{"registration_category": "Companies & groups", "organisations": len(orgs),
                             "ep_passes": 1, "median_costs": None}])
        return _Result(orgs)


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(v2_tr.router, prefix="/api/v2")
    db = FakeSession()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[api_user_with_rate_limit] = lambda: object()
    c = TestClient(app)
    c.db = db
    return c


def _items(resp):
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body.get("items") or body.get("data") or body.get("results")


def test_the_list_serves_registered_organisations_by_default(client):
    items = _items(client.get("/api/v2/transparency-register"))
    assert [i["identification_code"] for i in items] == ["000000000000-01"]
    assert items[0]["in_register"] is True and items[0]["removed_from_register_at"] is None
    assert items[0]["updated_date"] is not None, "the list must carry the row's own change date"


def test_the_list_can_return_those_that_left_with_the_date(client):
    items = _items(client.get("/api/v2/transparency-register?register_status=left"))
    assert [i["identification_code"] for i in items] == ["000000000000-02"]
    assert items[0]["in_register"] is False
    assert items[0]["removed_from_register_at"].startswith("2026-09-19")
    assert "Left the register" in items[0]["body_txt"]


def test_all_returns_both_and_an_unknown_status_is_refused(client):
    assert len(_items(client.get("/api/v2/transparency-register?register_status=all"))) == 2
    assert client.get("/api/v2/transparency-register?register_status=gone").status_code == 422


def test_the_category_counts_leave_out_those_that_left(client):
    r = client.get("/api/v2/transparency-register/categories")
    assert r.status_code == 200 and r.json()[0]["organisations"] == 1
    assert any("WHERE removed_from_register_at IS NULL" in s for s in client.db.sql)


def test_an_organisation_that_left_is_still_found_and_says_so(client):
    r = client.get("/api/v2/transparency-register/000000000000-02")
    assert r.status_code == 200
    assert r.json()["in_register"] is False and r.json()["removed_from_register_at"].startswith("2026-09-19")


def test_the_detail_names_the_accredited_persons(client):
    body = client.get("/api/v2/transparency-register/000000000000-01").json()
    assert body["in_register"] is True
    assert [(p["first_name"], p["last_name"]) for p in body["accredited_persons"]] == [("Test", "Person One")]
    assert any("removed_from_file_at IS NULL" in s and "org_identification_code = :code" in s for s in client.db.sql)


def test_accredited_persons_is_a_route_of_its_own_not_an_organisation_code(client):
    items = _items(client.get("/api/v2/transparency-register/accredited-persons?q=person"))
    p = items[0]
    assert p["last_name"] == "Person One" and p["in_file"] is True
    assert p["self"] == "/api/v2/transparency-register/000000000000-01"
    assert p["public_url"].endswith("id=000000000000-01")
    assert p["document_date"] == "2026-02-25" and p["updated_date"]
    assert "Example & Partners" in p["body_txt"] and "Example &amp; Partners" in p["body_html"]
    # the three datapoints every item carries, never null
    assert p["public_url"] and p["body_txt"] and p["body_html"]


def test_no_email_field_is_served_because_the_register_publishes_none(client):
    body = client.get("/api/v2/transparency-register/000000000000-01").json()
    person = body["accredited_persons"][0]
    assert not [k for k in list(body) + list(person) if "email" in k.lower()]
