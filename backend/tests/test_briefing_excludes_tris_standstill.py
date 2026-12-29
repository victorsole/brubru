"""The morning brief says an institution "has on its agenda today" the event it
picks, so a TRIS standstill (a member state's deadline filed under COMMISSION)
must never be picked."""
from services.proactive import trigger_engine as te


def test_tris_standstill_is_excluded_from_briefing_queries():
    sql = te._sql("SELECT 1 FROM eu_calendar_events WHERE TRUE {exclude_week_banners}")
    assert "'tris_standstill'" in sql and "NOT IN" in sql
