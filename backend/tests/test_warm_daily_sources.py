"""The daily and weekly sources of the warm tier: which run takes them, and in what order."""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import api.cron as cron
from services.sync.source_registry import sources_for_tier

BXL = ZoneInfo("Europe/Brussels")
DAILY = ["oeil_stand_ins", "general_publications", "general_publication_bodies",
         "secondary_acts_cellar", "register_bodies"]
ALWAYS_LAST = ["general_publications", "general_publication_bodies", "secondary_acts_cellar", "register_bodies",
               "check_rsb_opinions", "eurovoc_taxonomy"]


def _ran(monkeypatch, at: datetime) -> list[str]:
    """Call the tier route at a given Brussels time and return what it started, in order."""
    started: list[str] = []

    async def fake_run(name, script, args, timeout=900):
        started.append(name)
        return {"status": "success"}

    monkeypatch.setattr(cron, "_brussels_now", lambda: at)
    monkeypatch.setattr(cron, "_run_script_async", fake_run)
    monkeypatch.setattr(cron, "_verify_cron_secret", lambda _: None)
    monkeypatch.setattr(cron, "SessionLocal", lambda: type("S", (), {"close": lambda self: None})())
    monkeypatch.setattr("services.sync.freshness.record_run", lambda *a, **k: None)
    asyncio.run(cron.cron_sync_tier("warm", authorization="x"))
    return started


def test_only_the_afternoon_run_takes_the_daily_sources(monkeypatch):
    for hour in (9, 21):
        ran = _ran(monkeypatch, datetime(2026, 12, 28, hour, 0, tzinfo=BXL))
        assert not set(DAILY + ALWAYS_LAST) & set(ran)
        assert "oeil_roles" in ran and "secondary_act_bodies" in ran
    ran = _ran(monkeypatch, datetime(2026, 12, 29, 15, 4, tzinfo=BXL))          # a Tuesday
    assert set(DAILY) <= set(ran)
    assert "check_rsb_opinions" not in ran and "eurovoc_taxonomy" not in ran


def test_the_weekly_sources_run_on_their_day_only(monkeypatch):
    week = {d: _ran(monkeypatch, datetime(2026, 12, d, 15, 0, tzinfo=BXL)) for d in range(28, 32)}
    week.update({d: _ran(monkeypatch, datetime(2027, 1, d, 15, 0, tzinfo=BXL)) for d in range(1, 4)})
    assert [d for d, r in week.items() if "check_rsb_opinions" in r] == [28]     # Monday
    assert [d for d, r in week.items() if "eurovoc_taxonomy" in r] == [30]       # Wednesday


def test_order(monkeypatch):
    ran = _ran(monkeypatch, datetime(2026, 12, 28, 15, 0, tzinfo=BXL))
    assert ran.index("oeil_procedures") < ran.index("oeil_stand_ins") < ran.index("oeil_roles")
    assert ran.index("oeil_carriages") < ran.index("oeil_roles")
    # The new Cellar jobs close the list, one after the other.
    tail = [k for k in ran if k in ALWAYS_LAST]
    assert tail == [k for k in ALWAYS_LAST if k in ran] and ran[-len(tail):] == tail


def test_each_new_source_writes(monkeypatch):
    by_key = {s.key: s for s in sources_for_tier("warm")}
    for key in DAILY + ["eurovoc_taxonomy"]:
        assert "--apply" in by_key[key].args, key
    assert by_key["check_rsb_opinions"].is_audit
    assert "--limit" in by_key["general_publication_bodies"].args and "--limit" in by_key["register_bodies"].args
