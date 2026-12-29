"""
B213 (29 December 2026): no 2027 calendar file was filed, so no European Parliament sitting after
17 December 2026 was in eu_calendar_events, and the sync asked for Council and ECB dates of 2026 only.
"""

import datetime as dt
import json
import shutil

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
    from models.eu_calendar import InstitutionEnum

    class Row:
        def __init__(self, day, institution, configuration):
            self.start_date, self.institution, self.council_configuration = day, institution, configuration

    class Query:
        def filter(self, *a):
            return [Row(D(2027, 5, 10), InstitutionEnum.COUNCIL, "EYCS"),
                    Row(D(2027, 3, 18), InstitutionEnum.EUROPEAN_COUNCIL, None)]

    class Db:
        def query(self, *a):
            return Query()

    events = load_council_meetings(2027)
    missing, held = sync.EUCalendarSyncService()._without_meetings_already_held_live(Db(), 2027, events)
    assert held == 2 and len(missing) == len(events) - 2
    assert not [e for e in missing if e["start_date"] in (D(2027, 5, 10), D(2027, 3, 18))]
