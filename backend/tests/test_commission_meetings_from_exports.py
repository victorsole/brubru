"""O275 (16 Dec 2026): Commission meetings come from the Commission's four exports, not from 1,383 pages.

The page scraper stored a meeting once per host page that listed it (a Commissioner's page and the cabinet's),
never the organisation's register id, and none of the 2019-24 Commission. The exports give one record per
meeting with every organisation and its register id and every Commission person present. These tests run the
job's own functions on small files shaped like the real ones, the REAL v1 and v2 handlers over a fake session
that compiles every filter for PostgreSQL, and read the migration, the scraper and the schedule. The load itself
was rehearsed on a copy of the production table in a rolled-back transaction (every old id still resolves; a
second run changes nothing).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql
from starlette.requests import Request

from scripts import sync_commission_meetings_exports as job

BACKEND = Path(__file__).resolve().parents[1]
RIBERA_COM, RIBERA_CAB = "2db18618-0000-4000-8000-000000000001", "5b0b3cd9-0000-4000-8000-000000000002"
DOMBROVSKIS_CAB = "55555555-0000-4000-8000-000000000007"
TIMMERMANS_CAB, BUDG, ERCEA = "11111111-0000-4000-8000-000000000003", "22222222-0000-4000-8000-000000000004", "33333333-0000-4000-8000-000000000005"


def _list(*links):
    return "<html><body>" + "".join(f'<a href="meeting/{k}?id={u}">Information on meetings held by {t}</a>' for k, u, t in links) + "</body></html>"


LISTS = {
    "college0": _list(("commissioner", RIBERA_COM, "Executive Vice-President Teresa Ribera Rodríguez"),
                      ("cabinet", RIBERA_CAB, "Executive Vice-President Teresa Ribera Rodríguez's cabinet")),
    "college1": _list(("cabinet", TIMMERMANS_CAB, "Executive Vice-President Frans Timmermans's cabinet"),
                      ("cabinet", DOMBROVSKIS_CAB, "Executive Vice-President Valdis Dombrovskis's cabinet")),
    "college2": _list(("cabinet", "44444444-0000-4000-8000-000000000006", "First Vice-President Frans Timmermans's cabinet")),
    "listdg": _list(("dg", BUDG, "Directorate-General for Budget")),
    "listea": _list(("ea", ERCEA, "European Research Council Executive Agency (ERCEA)")),
}
PAGES = job.host_pages(LISTS)


def _meeting(head, date, subject, orgs, staff, location="Brussels"):
    ents = "".join(f"<entity><name>{n}</name><id>{i}</id></entity>" for n, i in orgs)
    reps = "".join(f"<representative><name>{n}</name><title>{t}</title></representative>" for n, t in staff)
    return (f"<meeting>{head}<date>{date}</date><location>{location}</location><subject>{subject}</subject>"
            f"<entities>{ents}</entities><representatives>{reps}</representatives></meeting>")


def _file(*meetings, generated="2026-12-12"):
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n<meetings file_generated_on="{generated}">'
            + "".join(meetings) + "</meetings>").encode()


RIBERA = "<cabinet>Cabinet of Executive Vice-President Teresa Ribera Rodríguez</cabinet>"
GFANZ = [("Glasgow Financial Alliance for Net Zero", "862029697231-57"), ("Bloomberg L.P.", "214140728444-40")]
CAB_STAFF = [("Terhi Lehtonen", "Cabinet member"), ("Valvanera Ulargui Aparicio", "Cabinet member")]
F2429 = _file(
    _meeting(RIBERA, "2026-04-21", "Mobilizing investment &#13;\nfor clean energy", GFANZ, CAB_STAFF, location="Online"),
    _meeting(RIBERA, "2026-04-21", "Mobilizing investment &#13;\nfor clean energy", GFANZ, CAB_STAFF, location="Online"),  # listed twice
    _meeting(RIBERA, "2026-05-02", "Clean Industrial Deal", [("Eurelectric", "4271427696-87")],
             [("Teresa Ribera Rodríguez", "Executive Vice-President"), ("Terhi Lehtonen", "Cabinet member")]),
)
F1924 = _file(_meeting("<cabinet>Cabinet of Executive Vice-President Frans Timmermans</cabinet>", "2019-12-03",
                       "European Green Deal", [("WWF", "1414929419-24")], [("Diederik Samsom", "Cabinet member")]),
              # Dombrovskis is in the 2024-29 map (ECFIN); his 2019-24 cabinet must not borrow it.
              _meeting("<cabinet>Cabinet of Executive Vice-President Valdis Dombrovskis</cabinet>", "2022-02-02",
                       "Capital Markets Union", [("Insurance Europe", "33213703459-54")], [("Michael Hager", "Cabinet member")]))
F1419 = _file(
    _meeting("<cabinet>Cabinet of First Vice-President Frans Timmermans</cabinet>", "2019-12-03",
             "European Green Deal", [("WWF", "1414929419-24")], [("Diederik Samsom", "Cabinet member")]),
    _meeting("<cabinet>Cabinet of First Vice-President Frans Timmermans</cabinet>", "2018-06-01",
             "Better regulation", [("BusinessEurope", "3978240953-79")], [("Diederik Samsom", "Cabinet member")]),
)
FDG = _file(
    _meeting("<dgname>Budget</dgname><dgacronym>BUDG</dgacronym>", "2025-03-03", "MFF", [("Eurocities", "16422461497-54")],
             [("Stephanie Riso", "Director-General")]),
    _meeting("<dgname>European Research Council Executive Agency</dgname><dgacronym>ERCEA</dgacronym>", "2025-03-04",
             "Frontier research", [("Science Europe", "41363114277-77")], [("Alban Kellerbauer", "Head of Unit")]),
    _meeting("<dgname>Task Force for Strategic Issues related to the UK</dgname><dgacronym>UKTF</dgacronym>", "2019-05-02",
             "Withdrawal", [("Airlines for Europe", "34976618806-56")], [("Clara Martinez Alberola", "Head of Task Force")]),
)
FILES = {"meetingscommissionrepresentatives2429": F2429, "meetingscommissionrepresentatives1924": F1924,
         "meetingscommissionrepresentatives1419": F1419, "meetingsdirectorgenerals": FDG}


def _rows(name):
    return job.build_rows(job.parse_export(FILES[name], name)[1], PAGES)[0]


def _by(rows, **kw):
    out = [r for r in rows if all(r[k] == v for k, v in kw.items())]
    assert len(out) == 1, out
    return out[0]


# ---------------------------------------------------------------- reading the files

def test_parse_reads_every_organisation_and_person_and_cleans_the_text():
    generated, meetings = job.parse_export(F2429, "meetingscommissionrepresentatives2429")
    assert generated == "2026-12-12" and len(meetings) == 3
    m = meetings[0]
    assert m["subject"] == "Mobilizing investment for clean energy"  # the &#13; and the line break are gone
    assert m["organisations"] == [{"name": "Bloomberg L.P.", "register_id": "214140728444-40"},
                                  {"name": "Glasgow Financial Alliance for Net Zero", "register_id": "862029697231-57"}]
    assert [s["title"] for s in m["staff"]] == ["Cabinet member", "Cabinet member"]


@pytest.mark.parametrize("declaration", [b'<!DOCTYPE meetings [<!ENTITY x "y">]>', b'<!DOCTYPE meetings SYSTEM "x.dtd">'])
def test_a_file_that_declares_a_dtd_or_an_entity_is_refused(declaration):
    data = F2429.replace(b"<meetings ", declaration + b"<meetings ", 1)
    with pytest.raises(ValueError, match="refused"):
        job.parse_export(data, "meetingscommissionrepresentatives2429")


def test_an_empty_host_list_stops_the_run():
    with pytest.raises(ValueError, match="no host"):
        job.host_pages({**LISTS, "listdg": "<html>Service unavailable</html>"})


# ---------------------------------------------------------------- rows

def test_a_cabinet_meeting_without_a_member_is_hosted_by_the_cabinet():
    r = _by(_rows("meetingscommissionrepresentatives2429"), meeting_date="2026-04-21")
    assert (r["host_role"], r["host_name"], r["representatives"]) == ("CABINET", "Terhi Lehtonen", "Valvanera Ulargui Aparicio")
    assert r["host_uuid"] == RIBERA_CAB and r["source_url"].endswith(f"meeting/cabinet?id={RIBERA_CAB}")
    assert r["host_cabinet"] == "Cabinet of Executive Vice-President Teresa Ribera Rodríguez"
    assert r["host_department"] == "Executive Vice-President Teresa Ribera Rodríguez's cabinet"
    assert r["host_dg"] == "COMP"  # the 2024-29 College's map
    # Organisations in a fixed order (by name), not the file's: the file lists them in a new order each time.
    assert r["register_ids"] == ["214140728444-40", "862029697231-57"] and r["transparency_register_id"] == "214140728444-40"
    assert r["organisation_met"] == "Bloomberg L.P.; Glasgow Financial Alliance for Net Zero"
    assert r["source"] == "commission_export" and r["source_file"] == "meetingscommissionrepresentatives2429"


def test_a_file_that_lists_organisations_in_a_new_order_builds_the_same_rows():
    """The 16 Dec 1419 file listed the organisations of 13 meetings in another order than the 14 Dec one, nothing
    else changed. The rows, their keys and their content hashes must not change, or every regeneration rewrites them."""
    name = "meetingscommissionrepresentatives2429"
    swapped = F2429.replace(b"<entity><name>Glasgow Financial Alliance for Net Zero</name><id>862029697231-57</id></entity>"
                            b"<entity><name>Bloomberg L.P.</name><id>214140728444-40</id></entity>",
                            b"<entity><name>Bloomberg L.P.</name><id>214140728444-40</id></entity>"
                            b"<entity><name>Glasgow Financial Alliance for Net Zero</name><id>862029697231-57</id></entity>")
    assert swapped != F2429
    def rows(data):
        built, _ = job.build_rows(job.parse_export(data, name)[1], PAGES)
        return sorted((r["export_key"], r["content_hash"], r["organisation_met"], r["transparency_register_id"]) for r in built)
    assert rows(swapped) == rows(F2429)


def test_a_meeting_a_member_attended_is_hosted_by_the_members_page():
    r = _by(_rows("meetingscommissionrepresentatives2429"), meeting_date="2026-05-02")
    assert (r["host_role"], r["host_name"], r["host_uuid"]) == ("COMMISSIONER", "Teresa Ribera Rodríguez", RIBERA_COM)
    assert r["source_url"].endswith(f"meeting/commissioner?id={RIBERA_COM}") and r["representatives"] == "Terhi Lehtonen"


def test_an_earlier_college_carries_no_guessed_dg():
    assert job.COMMISSIONER_DG_2024["valdis-dombrovskis"] == "ECFIN"  # the instrument: he IS in the 2024-29 map
    r = _by(_rows("meetingscommissionrepresentatives1924"), meeting_date="2022-02-02")
    assert r["host_uuid"] == DOMBROVSKIS_CAB and r["host_dg"] is None
    assert _by(_rows("meetingscommissionrepresentatives1924"), meeting_date="2019-12-03")["host_uuid"] == TIMMERMANS_CAB


def test_dg_agency_and_pageless_service_meetings():
    rows = _rows("meetingsdirectorgenerals")
    budg, ercea, uktf = (_by(rows, host_dg=a) for a in ("BUDG", "ERCEA", "UKTF"))
    assert (budg["host_role"], budg["host_department"], budg["host_uuid"]) == ("DG", "Directorate-General for Budget", BUDG)
    assert ercea["host_role"] == "EA" and ercea["source_url"].endswith(f"meeting/ea?id={ERCEA}")
    assert uktf["host_uuid"] is None and uktf["source_url"] == job.DATASET_PAGE
    assert uktf["host_department"] == "Task Force for Strategic Issues related to the UK"


def test_rows_start_at_the_floor_and_a_meeting_listed_twice_is_kept_once():
    assert {r["meeting_date"] for r in _rows("meetingscommissionrepresentatives1419")} == {"2019-12-03"}
    assert len(_rows("meetingscommissionrepresentatives2429")) == 2


def test_keys_are_stable_unique_and_never_shared_across_files():
    a, b = _rows("meetingscommissionrepresentatives2429"), _rows("meetingscommissionrepresentatives2429")
    assert [(r["export_key"], r["content_hash"]) for r in a] == [(r["export_key"], r["content_hash"]) for r in b]
    both = _rows("meetingscommissionrepresentatives1419") + _rows("meetingscommissionrepresentatives1924")
    green = [r for r in both if r["subject"] == "European Green Deal"]
    assert len(green) == 2 and len({r["export_key"] for r in both}) == len(both)
    assert {r["export_key"][:5] for r in green} == {"c1419", "c1924"}


def test_a_corrected_subject_updates_the_meeting_in_place():
    name = "meetingscommissionrepresentatives1924"
    fixed = job.build_rows(job.parse_export(F1924.replace(b"European Green Deal", b"The European Green Deal"), name)[1], PAGES)[0]
    before, after = _by(_rows(name), meeting_date="2019-12-03"), _by(fixed, meeting_date="2019-12-03")
    assert after["export_key"] == before["export_key"] and after["content_hash"] != before["content_hash"]


# ---------------------------------------------------------------- plan

def _page_row(role, day, subject, *, host_name=None, cabinet=None, dg=None, dept=None, seen="2026-05-01", merged=()):
    return {"id": uuid.uuid4(), "meeting_date": dt.date.fromisoformat(day), "subject": subject, "host_role": role,
            "host_name": host_name, "host_cabinet": cabinet, "host_department": dept, "host_dg": dg,
            "first_seen": dt.datetime.fromisoformat(seen), "merged_ids": list(merged)}


CAB_PAGE = dict(cabinet="Cabinet of Executive Vice-President Teresa Ribera Rodríguez")
F = ["meetingscommissionrepresentatives2429"]


def test_a_new_meeting_adopts_its_oldest_page_row_and_folds_the_others():
    rows = _rows(F[0])
    older = _page_row("COMMISSIONER", "2026-05-02", "Clean Industrial Deal", host_name="Teresa Ribera Rodríguez",
                      seen="2026-05-03", merged=[uuid.uuid4()])
    newer = _page_row("CABINET", "2026-05-02", "Clean Industrial Deal", host_name="Terhi Lehtonen", seen="2026-05-04", **CAB_PAGE)
    plan = job.plan_changes(rows, {}, [newer, older], F)
    adopted = [i for i, r in plan["updates"] if r["meeting_date"] == "2026-05-02"]
    assert adopted == [older["id"]] and plan["adopted"] == 1
    assert plan["removed_pages"] == [newer["id"]] and plan["merges"] == [(older["id"], [newer["id"]])]
    assert len(plan["inserts"]) == 1 and plan["pages_kept"] == 0


def test_a_page_row_of_a_meeting_already_held_is_folded_into_it():
    rows = _rows(F[0])
    held = {r["export_key"]: {"id": uuid.uuid4(), "content_hash": r["content_hash"], "source_file": F[0]} for r in rows}
    page = _page_row("CABINET", "2026-04-21", "Mobilizing investment for clean energy", host_name="Terhi Lehtonen",
                     merged=[uuid.uuid4()], **CAB_PAGE)
    plan = job.plan_changes(rows, held, [page], F)
    target = held[_by(rows, meeting_date="2026-04-21")["export_key"]]["id"]
    assert plan["updates"] == [] and plan["inserts"] == [] and plan["unchanged"] == 2
    assert plan["merges"] == [(target, [page["id"], *page["merged_ids"]])] and plan["removed_pages"] == [page["id"]]


def test_only_changed_rows_are_updated_and_only_files_read_lose_rows():
    rows = _rows(F[0])
    held = {r["export_key"]: {"id": uuid.uuid4(), "content_hash": r["content_hash"], "source_file": F[0]} for r in rows}
    first = rows[0]["export_key"]
    held[first]["content_hash"] = "stale"
    gone = {"id": uuid.uuid4(), "content_hash": "x", "source_file": F[0]}
    other_file = {"id": uuid.uuid4(), "content_hash": "y", "source_file": "meetingsdirectorgenerals"}
    plan = job.plan_changes(rows, {**held, "c2429-gone-0": gone, "dg-other-0": other_file}, [], F)
    assert [i for i, _ in plan["updates"]] == [held[first]["id"]] and plan["unchanged"] == 1
    assert plan["removed_exports"] == [gone["id"]]


def test_a_page_row_fits_only_its_own_host_day_and_subject():
    budg = _by(_rows("meetingsdirectorgenerals"), host_dg="BUDG")
    assert job.page_row_fits(_page_row("DG", "2025-03-03", "MFF", dg="BUDG"), budg)
    assert job.page_row_fits(_page_row("DG", "2025-03-03", "MFF", dept="Directorate-General for Budget"), budg)
    assert not job.page_row_fits(_page_row("CABINET", "2025-03-03", "MFF", dg="BUDG"), budg)
    assert not job.page_row_fits(_page_row("DG", "2025-03-04", "MFF", dg="BUDG"), budg)
    assert not job.page_row_fits(_page_row("DG", "2025-03-03", "MFF review", dg="BUDG"), budg)


def test_two_built_rows_sharing_a_key_stop_the_plan():
    rows = _rows(F[0])
    rows[1]["export_key"] = rows[0]["export_key"]
    with pytest.raises(ValueError, match="share a key"):
        job.plan_changes(rows, {}, [], F)


def test_writing_a_plan_skips_empty_merges_and_refuses_a_strange_table(monkeypatch):
    calls = []

    class Cur:
        rowcount = 2
        def execute(self, sql, params=None): calls.append(("execute", sql, params))
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr("psycopg2.extras.execute_values", lambda cur, sql, rows, **kw: calls.append(("values", sql, rows, kw)))
    conn = SimpleNamespace(cursor=lambda: Cur())
    rows = _rows(F[0])
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    plan = {"updates": [(a, rows[0])], "inserts": [rows[1]], "merges": [(a, [b]), (c, [])], "removed_pages": [b],
            "removed_exports": [c]}
    done = job.apply_plan(conn, plan)
    assert done == {"deleted": 2, "updated": 1, "inserted": 1, "merged_into": 1}
    delete = next(x for x in calls if x[0] == "execute" and "DELETE" in x[1])
    assert set(delete[2][0]) == {str(b), str(c)}
    merge = next(x for x in calls if x[0] == "values" and "merged_ids" in x[1])
    assert merge[2] == [(str(a), [str(b)])]
    insert = next(x for x in calls if x[0] == "values" and "INSERT" in x[1])
    assert "'{}'::text[]" in insert[3]["template"]
    with pytest.raises(ValueError):
        job.apply_plan(conn, plan, table="transparency_meetings; DROP TABLE users")


# ---------------------------------------------------------------- the route

class _Query:
    def __init__(self, rows, log):
        self.rows, self.log = rows, log
        from models.w4_entities import TransparencyMeeting
        self.column_descriptions = [{"entity": TransparencyMeeting}]

    def filter(self, *clauses):
        self.log += [str(c.compile(dialect=postgresql.dialect())) for c in clauses]
        return self

    def order_by(self, *a): return self
    def offset(self, n): return self
    def limit(self, n): return self
    def count(self): return len(self.rows)
    def all(self): return list(self.rows)
    def first(self): return self.rows[0] if self.rows else None


class _Session:
    def __init__(self, *answers):
        self.answers, self.log = list(answers), []

    def query(self, *a):
        return _Query(self.answers.pop(0), self.log)


def _stored(**kw):
    base = dict(id=uuid.uuid4(), host_uuid=None, host_name="Terhi Lehtonen", host_role="CABINET", host_dg="COMP",
                host_cabinet="Cabinet of Executive Vice-President Teresa Ribera Rodríguez", meeting_date=dt.date(2026, 4, 21),
                location="Online", subject="Mobilizing investment for clean energy",
                organisation_met="Glasgow Financial Alliance for Net Zero; Bloomberg L.P.",
                transparency_register_id="862029697231-57", organisation_type=None, representatives="Valvanera Ulargui Aparicio",
                organisations=[{"name": n, "register_id": i} for n, i in GFANZ],
                staff=[{"name": n, "title": t} for n, t in CAB_STAFF], source="commission_export",
                source_file="meetingscommissionrepresentatives2429", source_url=job.DATASET_PAGE, policy_areas=[],
                related_celex=[], first_seen=dt.datetime(2026, 5, 1), scraped_at=None, last_updated=dt.datetime(2026, 12, 16),
                merged_ids=[])
    base.update(kw)
    return SimpleNamespace(**base)


def _request(path):
    return Request({"type": "http", "method": "GET", "path": path, "query_string": b"", "headers": []})


def _list_args(**kw):
    args = dict(host_uuid=None, host_dg=None, organisation_met=None, transparency_register_id=None, q=None,
                published_from=None, published_to=None, updated_from=None, updated_to=None, limit=50, page=1, user=None)
    args.update(kw)
    return args


@pytest.mark.parametrize("module", ["api.v1.w4_endpoints", "api.v2.commission.meetings"])
def test_the_register_id_filter_matches_any_organisation_met(module):
    import importlib
    handler = importlib.import_module(module).list_meetings
    db = _Session([_stored()])
    env = asyncio.run(handler(request=_request("/api/v1/meetings"), db=db, **_list_args(transparency_register_id=" 214140728444-40 ")))
    assert any("register_ids @> " in sql for sql in db.log), db.log
    item = env.data[0] if hasattr(env, "data") else env["data"][0]
    item = item if isinstance(item, dict) else item.model_dump()
    assert [o["register_id"] for o in item["organisations"]] == ["862029697231-57", "214140728444-40"]
    assert item["staff"][0] == {"name": "Terhi Lehtonen", "title": "Cabinet member"}
    assert item["source"] == "commission_export" and item["host_uuid"] is None
    assert "Bloomberg L.P. (Transparency Register 214140728444-40)" in item["body_txt"]


@pytest.mark.parametrize("module", ["api.v1.w4_endpoints", "api.v2.commission.meetings"])
@pytest.mark.parametrize("ref", ["not-an-id", "123", "' OR 1=1 --"])
def test_a_reference_that_is_not_an_id_is_not_found_without_asking_the_database(module, ref):
    import importlib
    handler = importlib.import_module(module).get_meeting_detail
    with pytest.raises(HTTPException) as e:
        asyncio.run(handler(meeting_id=ref, user=None, db=_Session()))  # no answer queued: a query would fail
    assert e.value.status_code == 404 and e.value.detail["reason_code"] == "not_found"


def test_an_id_folded_into_a_meeting_still_opens_it():
    from api.v1 import w4_endpoints as v1
    survivor, old = _stored(), uuid.uuid4()
    db = _Session([], [survivor])
    item = asyncio.run(v1.get_meeting_detail(meeting_id=str(old), user=None, db=db))
    assert item.id == str(survivor.id)
    assert "merged_ids @> ARRAY[CAST(" in db.log[1] and "AS UUID)]" in db.log[1]


# ---------------------------------------------------------------- migration, scraper, schedule, model

def test_migration_330_adds_the_columns_and_keeps_page_rows_unique():
    sql = (BACKEND / "migrations/330_transparency_meetings_from_exports.sql").read_text()
    assert "SET LOCAL lock_timeout" in sql
    for col in ("organisations jsonb", "register_ids text[]", "staff jsonb", "source text", "source_file text",
                "export_key text", "content_hash text", "merged_ids uuid[]"):
        assert f"ADD COLUMN IF NOT EXISTS {col}" in sql, col
    assert "ALTER COLUMN host_uuid DROP NOT NULL" in sql
    assert "CREATE UNIQUE INDEX ux_transparency_meetings_meeting_key ON public.transparency_meetings (meeting_key) WHERE source = 'page'" in sql
    assert "brubru_touch_if_changed('last_updated', 'scraped_at,merged_ids', 'first_seen')" in sql
    assert "CHECK (source IN ('page', 'commission_export'))" in sql


def test_the_scraper_conflicts_on_the_page_rows_index():
    src = (BACKEND / "scripts/ingest_transparency_meetings.py").read_text()
    assert "ON CONFLICT (meeting_key) WHERE source = 'page' DO NOTHING" in src
    assert "ON CONFLICT (meeting_key) DO NOTHING" not in src


def test_the_schedule_runs_the_exports_job_and_not_the_page_scraper():
    from services.sync.source_registry import MEUB_SOURCES
    scripts = {s.key: s.script for s in MEUB_SOURCES}
    assert scripts["transparency_meetings"] == "scripts/sync_commission_meetings_exports.py"
    assert "scripts/ingest_transparency_meetings.py" not in scripts.values()


def test_the_model_has_the_new_columns_and_leaves_the_generated_key_to_the_database():
    from models.w4_entities import TransparencyMeeting as TM
    cols = TM.__table__.columns
    for c in ("organisations", "register_ids", "staff", "source", "source_file", "export_key", "content_hash", "merged_ids"):
        assert c in cols, c
    assert cols["host_uuid"].nullable and cols["register_ids"].type.compile(dialect=postgresql.dialect()) == "TEXT[]"
    assert "meeting_key" not in cols  # GENERATED in the database (migration 283): the ORM must never write it


def test_the_calendar_and_the_meetings_job_read_one_commissioner_dg_map():
    from knowledge_base.eu_calendar_institutions import COMMISSIONER_DG_2024
    from services.scrapers.eu_calendar_sync_service import EUCalendarSyncService
    assert EUCalendarSyncService.COMMISSIONER_DG is COMMISSIONER_DG_2024 is job.COMMISSIONER_DG_2024
