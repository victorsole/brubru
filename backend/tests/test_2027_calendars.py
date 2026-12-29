"""
B213 (29 December 2026): no 2027 calendar file was filed, so no European Parliament sitting after
17 December 2026 was in eu_calendar_events, and the sync asked for Council and ECB dates of 2026 only.
"""

import datetime as dt
import json
import shutil

import pytest

from scripts.check_next_year_calendars import CALENDAR_DIR, problems
from services.scrapers import eu_calendar_sync_service as sync
from services.scrapers.council_calendar_loader import load_council_meetings, load_ecb_meetings
from services.scrapers.ep_calendar_loader import load_ep_calendar

D = dt.date


def _plenary(year):
    return sorted(e["start_date"] for e in load_ep_calendar(year) if e["event_type"] == "plenary_session")


def test_2027_sitting_days_include_the_two_half_days_of_the_short_session():
    days = _plenary(2027)
    assert days[0] == D(2027, 1, 18) and days[-1] == D(2027, 12, 16)
    # 28 April and 10 November are half sitting, half something else in the Parliament's PDF
    assert {D(2027, 4, 28), D(2027, 4, 29), D(2027, 11, 10), D(2027, 11, 11)} <= set(days)


def test_2027_council_and_ecb_dates_load_with_their_marks():
    council = load_council_meetings(2027)
    by_key = {(e["start_date"], e["title"]): e for e in council}
    assert by_key[(D(2027, 3, 18), "European Council")]["end_date"] == D(2027, 3, 19)
    assert by_key[(D(2027, 12, 16), "European Council")]["end_date"] == D(2027, 12, 17)
    assert by_key[(D(2027, 4, 20), "General Affairs Council")]["status"] == "tentative"
    assert by_key[(D(2027, 1, 26), "General Affairs Council")]["status"] == "confirmed"
    assert len({e["external_id"] for e in council}) == len(council)
    assert len(load_ecb_meetings(2027)) == 8


def test_the_sync_reads_council_and_ecb_files_of_every_year_it_covers(monkeypatch):
    service = sync.EUCalendarSyncService(db=object())
    asked = []
    empty = {"added": 0, "updated": 0, "skipped": 0, "errors": 0}
    for name in ("sync_ep_calendar", "sync_ec_college", "sync_council_meetings", "sync_tris_standstills",
                 "sync_jrc_product_bureau_workshops", "sync_dg_events", "sync_commissioner_agendas"):
        monkeypatch.setattr(service, name, lambda *a, **k: dict(empty))

    async def none():
        return dict(empty)

    monkeypatch.setattr(service, "sync_college_agendas", none)
    monkeypatch.setattr(service, "sync_council_json", lambda y: asked.append(("council", y)) or dict(empty))
    monkeypatch.setattr(service, "sync_ecb_meetings", lambda y: asked.append(("ecb", y)) or dict(empty))
    service.sync_all()
    years = sync.ep_calendar_years()
    assert asked == [("council", y) for y in years] + [("ecb", y) for y in years]


def test_the_check_fails_from_1_november_without_next_years_files(tmp_path):
    for name in ("ep_calendar_2027.json", "council_meetings_2027.json"):
        shutil.copy(CALENDAR_DIR / name, tmp_path / name)
    assert problems(D(2027, 10, 31), tmp_path) == [
        "council_meetings_2027.json covers Council meetings only to 2027-06-30"]
    assert problems(D(2027, 11, 1), tmp_path) == [
        "ep_calendar_2028.json is not filed", "council_meetings_2028.json is not filed"]


def test_the_check_passes_for_2027_now_and_names_what_is_missing(tmp_path):
    assert problems(D(2026, 12, 29)) == []
    assert problems(D(2027, 6, 30)) == []
    assert len(problems(D(2026, 12, 29), tmp_path)) == 2
    (tmp_path / "ep_calendar_2027.json").write_text(json.dumps({"months": {}}))
    assert "ep_calendar_2027.json has no months" in problems(D(2026, 12, 29), tmp_path)


def test_a_meeting_the_live_calendar_holds_is_not_loaded_a_second_time():
    from models.eu_calendar import EventTypeEnum, InstitutionEnum

    def row(day, institution, configuration, event_type=EventTypeEnum.COUNCIL_MEETING, title="Council"):
        return type("R", (), {"start_date": day, "institution": institution, "event_type": event_type,
                              "council_configuration": configuration, "title": title})()

    class Query:
        def filter(self, *a):
            return [row(D(2027, 5, 10), InstitutionEnum.COUNCIL, "EYCS"),
                    row(D(2027, 3, 18), InstitutionEnum.EUROPEAN_COUNCIL, None,
                        EventTypeEnum.EUROPEAN_COUNCIL_SUMMIT, "European Council"),
                    # an informal ministerial on the day of a formal Council must not hide it
                    row(D(2027, 1, 19), InstitutionEnum.COUNCIL, "ECOFIN", title="Informal meeting of finance ministers")]

    class Db:
        def query(self, *a):
            return Query()

    events = load_council_meetings(2027)
    missing, held = sync.EUCalendarSyncService()._without_meetings_already_held_live(Db(), 2027, events)
    assert sorted(e["start_date"] for e in held) == [D(2027, 3, 18), D(2027, 5, 10)]
    assert len(missing) == len(events) - 2


def test_the_other_days_of_a_sitting_week_are_written_as_their_own_type():
    by_day = {}
    for e in load_ep_calendar(2027):
        by_day.setdefault(e["start_date"], set()).add(e["event_type"])
    for day in (D(2027, 1, 25), D(2027, 1, 26), D(2027, 4, 26), D(2027, 4, 27), D(2027, 11, 8)):
        assert by_day[day] == {"committee_week"}, day
    assert by_day[D(2027, 1, 27)] == {"plenary_session"}
    ids = [e["external_id"] for e in load_ep_calendar(2027)]
    assert len(ids) == len(set(ids))


class _Row:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Upsert:
    def __init__(self, existing):
        self.existing = existing

    def query(self, *a):
        return self

    def filter(self, *a):
        return self

    def first(self):
        return self.existing


def test_a_tentative_date_the_source_now_confirms_is_confirmed():
    from models.eu_calendar import EventStatusEnum

    event = next(e for e in load_council_meetings(2027) if e["status"] == "tentative")
    existing = _Row(title=event["title"], start_date=event["start_date"], end_date=event["end_date"],
                    description=event["description"], source_url=event["source_url"], agenda_url=None,
                    policy_areas=None, organiser=None, venue=event["venue"], status=EventStatusEnum.TENTATIVE)
    existing.policy_areas = sync.get_policy_areas_for_event(
        ep_committee_code=None, council_configuration=event["council_configuration"], explicit_areas=None)
    result = {"added": 0, "updated": 0, "skipped": 0, "errors": 0}
    confirmed = {**event, "status": "confirmed", "description": None}
    sync.EUCalendarSyncService()._upsert_event(_Upsert(existing), confirmed, result)
    assert existing.status == EventStatusEnum.CONFIRMED and existing.description is None
    assert result["updated"] == 1


class _FileRows:
    def __init__(self):
        self.deleted = None

    def execute(self, statement, params):
        if str(statement).startswith("DELETE"):
            self.deleted = params["pks"]
            return _Row(fetchall=lambda: [(pk,) for pk in params["pks"]])
        rows = [_Row(_mapping={"id": "0001", "external_id": params["ids"][0], "title": "x"})]
        return _Row(fetchall=lambda: rows)


def test_a_file_row_is_deleted_only_after_its_backup_is_written(monkeypatch):
    service = sync.EUCalendarSyncService()
    held = [{"external_id": "council_x", "start_date": D.today() + dt.timedelta(days=30)}]
    past = [{"external_id": "council_y", "start_date": D.today() - dt.timedelta(days=30)}]

    def cannot_write(rows):
        raise OSError("disk full")

    db = _FileRows()
    monkeypatch.setattr(sync, "_back_up_calendar_rows", cannot_write)
    assert service._remove_file_rows_the_live_calendar_replaces(db, held) == 0 and db.deleted is None

    written = []
    monkeypatch.setattr(sync, "_back_up_calendar_rows", lambda rows: written.extend(rows))
    assert service._remove_file_rows_the_live_calendar_replaces(db, held) == 1
    assert written[0]["title"] == "x" and db.deleted == ["0001"]
    assert service._remove_file_rows_the_live_calendar_replaces(_FileRows(), past) == 0


def test_a_walled_calendar_pdf_stops_the_derivation(monkeypatch, tmp_path):
    from scripts import derive_ep_calendar_from_pdf as derive

    calls = []

    def walled(cmd, **kw):
        calls.append(cmd)
        return _Row(returncode=0, stdout="403", stderr="")

    monkeypatch.setattr(derive.subprocess, "run", walled)
    with pytest.raises(RuntimeError, match="HTTP 403"):
        derive.fetch_pdf(2027, str(tmp_path), None)
    assert len(calls) == 1
