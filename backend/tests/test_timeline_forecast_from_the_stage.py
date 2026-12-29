"""B214 (29 Dec 2026): every timeline said the current quarter, because a missing figure became 0 days.
The forecast now comes from the furthest OEIL step and how long finished files took from it."""
from datetime import date, timedelta

import pytest

from services.predictions.stage_timeline import build_reference, forecast, history, quarter_of

TODAY = date(2026, 12, 29)


def _events(*steps):
    return [{"event_type": name, "date": day.isoformat() if isinstance(day, date) else day} for name, day in steps]


def _finished(i, days_from_mandate):
    mandate = date(2023, 1, 1) + timedelta(days=i)
    return (f"2022/{i:04d}(COD)", _events(
        ("Legislative proposal published", mandate - timedelta(days=200)),
        ("Committee decision to enter into interinstitutional negotiations confirmed by plenary (Rule 72)", mandate),
        ("Approval in committee of the text agreed at 1st reading interinstitutional negotiations",
         mandate + timedelta(days=days_from_mandate - 60)),
        ("Final act signed", mandate + timedelta(days=days_from_mandate))))


REFERENCE = build_reference(_finished(i, 100 + 10 * i) for i in range(30))      # 100 to 390 days
TRILOGUE = "Committee decision to enter into interinstitutional negotiations announced in plenary (Rule 72)"
AGREED = "Approval in committee of the text agreed at 1st reading interinstitutional negotiations"


def _f(events, status="tabled", forecasts=(), ref="2025/0001(COD)"):
    return forecast(ref, status, events, list(forecasts), REFERENCE, TODAY)


def test_the_remaining_time_counts_only_files_that_waited_longer():
    waited_200 = _f(_events((TRILOGUE, TODAY - timedelta(days=200))))
    assert waited_200.stage == "negotiations" and waited_200.sample_size == 30
    assert waited_200.days_remaining == 100            # of the 19 files over 200 days, the middle one took 300
    assert waited_200.expected_quarter == quarter_of(TODAY + timedelta(days=100)) == "Q2 2027"
    assert "Of 30 finished COD files, the 19" in waited_200.basis


@pytest.mark.parametrize("waited", [0, 90, 200, 330])
def test_a_quarter_is_never_past_nor_current_before_a_deal(waited):
    found = _f(_events((TRILOGUE, TODAY - timedelta(days=waited))))
    assert found.days_remaining > 0 and found.expected_quarter != quarter_of(TODAY)
    assert found.expected_quarter.split()[1] >= "2027"


def test_an_agreed_text_may_conclude_this_quarter():
    found = _f(_events((AGREED, TODAY - timedelta(days=59))))      # finished files needed 60 days from here
    assert (found.stage, found.expected_quarter, found.days_remaining) == ("agreement", "Q4 2026", 1)


def test_no_measurement_means_no_date():
    assert _f(_events((TRILOGUE, TODAY - timedelta(days=1000)))).expected_quarter is None      # longer than all
    for events, ref in ((_events(("Legislative proposal published", "2026-12-01")), "2026/0001(APP)"), ([], "x")):
        found = _f(events, ref=ref)
        assert (found.days_remaining, found.expected_quarter, found.confidence) == (None, None, 0.0)


def test_a_concluded_or_withdrawn_file_has_nothing_to_forecast():
    done = _f(_events(("Final act signed", "2026-03-01")))
    assert (done.stage, done.expected_quarter, done.days_remaining) == ("concluded", None, None)
    assert "2026-03-01" in done.basis
    assert _f(_events(("Proposal withdrawn by Commission", "2026-03-01"))).stage == "withdrawn"
    assert history("2025/0001(INI)", _events(("Decision by Parliament", "2026-03-01"))).concluded == date(2026, 3, 1)


def test_a_set_plenary_date_is_not_undercut():
    plenary = [{"event_type": "Indicative plenary sitting date, 1st reading", "date": "2028-02-15"}]
    found = _f(_events((TRILOGUE, TODAY - timedelta(days=10))), forecasts=plenary)
    assert found.expected_quarter == "Q1 2028" and "2028-02-15" in found.basis


def test_the_route_answers_with_the_quarter_and_never_a_default(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from api import predictions as app_api
    from api.v1 import predictions as v1

    found = _f(_events((TRILOGUE, TODAY - timedelta(days=200))))
    monkeypatch.setattr(app_api, "forecast_for", lambda db, ref: ("tabled", found))
    monkeypatch.setattr(v1, "forecast_for", lambda db, ref: ("tabled", found))
    user = SimpleNamespace(subscription_tier="blue", role="user")
    got = asyncio.run(app_api.predict_timeline("2025/0001(COD)", use_ml=True, current_user=user, db=None))
    assert (got.expected_quarter, got.predicted_days_remaining, got.stage) == ("Q2 2027", 100, "negotiations")
    public = asyncio.run(v1.get_timeline("2025/0001(COD)", use_ml=True, user=user, db=None))
    assert public.expected_quarter == "Q2 2027" and "Q2 2027" in public.body_txt and public.public_url
    monkeypatch.setattr(app_api, "forecast_for", lambda db, ref: None)
    unknown = asyncio.run(app_api.predict_timeline("1999/9999(COD)", use_ml=True, current_user=user, db=None))
    assert (unknown.predicted_days_remaining, unknown.expected_quarter, unknown.confidence) == (None, None, 0.0)


def _files(adopted, withdrawn, waiting_longer=0):
    from services.predictions.stage_timeline import build_fates
    done = _events((TRILOGUE, "2024-01-01"), ("Final act signed", "2024-06-01"))       # ran 152 days on
    gone = _events((TRILOGUE, "2024-01-01"), ("Proposal withdrawn by Commission", "2024-06-01"))
    quick = _events((TRILOGUE, "2024-01-01"), ("Final act signed", "2024-01-11"))      # over in 10 days
    old = _events((TRILOGUE, TODAY - timedelta(days=400)))
    new = _events((TRILOGUE, TODAY - timedelta(days=5)))
    moved_on = _events((TRILOGUE, TODAY - timedelta(days=400)),
                       ("Approval in committee of the text agreed at 2nd reading", TODAY - timedelta(days=300)))
    return build_fates([(f"2020/{i:04d}(COD)", "tabled", done) for i in range(adopted)]
                       + [(f"2021/{i:04d}(COD)", "tabled", gone) for i in range(withdrawn)]
                       + [(f"2022/{i:04d}(COD)", "tabled", old) for i in range(waiting_longer)]
                       + [("2023/0001(COD)", "tabled", new),               # there for less long: not counted
                          ("2023/0002(COD)", "completed", new),            # ended, when unknown: not counted
                          ("2023/0003(COD)", "tabled", quick),             # ran shorter: not counted
                          ("2023/0004(COD)", "tabled", moved_on)])         # open, but past this step


def test_the_outcome_counts_one_comparable_set():
    from services.predictions.stage_timeline import outlook
    now = _events((TRILOGUE, TODAY - timedelta(days=30)))
    got = outlook("2025/0001(COD)", "tabled", now, _files(18, 2, 7), TODAY)
    assert (got.outcome, got.adopted, got.withdrawn, got.still_open, got.sample_size) == (None, 18, 2, 7, 27)
    assert "18 adopted, 2 withdrawn, 7 still at this step" in got.basis and "%" not in got.basis
    none = outlook("2025/0001(APP)", "tabled", now, _files(18, 2), TODAY)
    assert (none.outcome, none.sample_size) == (None, 0)



def test_an_ended_file_is_reported_not_estimated():
    from services.predictions.stage_timeline import outlook
    signed = outlook("2025/0001(COD)", "tabled", _events(("Final act signed", "2026-03-01")), {}, TODAY)
    assert (signed.outcome, signed.observed) == ("adopted", True)
    assert outlook("2025/0001(COD)", "withdrawn", [], {}, TODAY).outcome == "withdrawn"


def test_the_outcome_routes_give_counts_and_no_percentage(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from api import predictions as app_api
    from api.v1 import predictions as v1
    from services.predictions.stage_timeline import outlook

    found = outlook("2025/0001(COD)", "tabled", _events((TRILOGUE, TODAY - timedelta(days=30))),
                    _files(18, 2, 7), TODAY)
    monkeypatch.setattr(app_api, "outlook_for", lambda db, ref: ("tabled", found))
    monkeypatch.setattr(v1, "outlook_for", lambda db, ref: ("tabled", found))
    user = SimpleNamespace(subscription_tier="blue", role="user")
    app_got = asyncio.run(app_api.predict_outcome("2025/0001(COD)", current_user=user, db=None))
    public = asyncio.run(v1.get_outcome("2025/0001(COD)", user=user, db=None))
    for got, rows in ((app_got, app_got.probabilities), (public, public.outcomes)):
        assert (got.adopted, got.withdrawn, got.still_open, got.confidence, rows) == (18, 2, 7, None, [])
    assert "%" not in public.body_txt and "7 still at this step" in public.body_txt

def test_the_legislative_train_prediction_has_no_default_date(monkeypatch):
    import uuid
    from datetime import datetime
    from types import SimpleNamespace
    from models.legislative_train import CarriageStatusEnum
    from services.scrapers import legislative_train_analyzer as analyzer

    held = SimpleNamespace(oeil_procedure_ref="2025/0001(COD)", current_status=CarriageStatusEnum.TABLED, title="t")
    db = SimpleNamespace(query=lambda *a: SimpleNamespace(filter=lambda *f: SimpleNamespace(first=lambda: held)))
    run = lambda: analyzer.LegislativeTrainAnalyzer(db).predict_timeline(uuid.uuid4())

    found = _f(_events((TRILOGUE, TODAY - timedelta(days=200))))
    monkeypatch.setattr(analyzer, "forecast_for", lambda db, ref: ("tabled", found))
    got = run()
    assert got.expected_quarter == "Q2 2027" and got.basis == found.basis
    assert got.estimated_completion_date.date() == date.today() + timedelta(days=100)

    monkeypatch.setattr(analyzer, "forecast_for", lambda db, ref: ("tabled", _f([])))
    empty = run()
    assert (empty.estimated_completion_date, empty.expected_quarter, empty.confidence) == (None, None, 0.0)

    done = _f(_events(("Final act signed", "2026-03-01")))
    monkeypatch.setattr(analyzer, "forecast_for", lambda db, ref: ("adopted", done))
    held.current_status = CarriageStatusEnum.ADOPTED
    assert run().estimated_completion_date == datetime(2026, 3, 1)


def test_a_vote_that_sends_the_file_back_is_not_the_final_vote():
    mandate = "Matter referred back to the committee responsible for interinstitutional negotiations"
    events = _events(("Vote in committee, 1st reading", "2026-11-10"),
                     ("Decision by Parliament, 1st reading", "2026-11-25"), (mandate, "2026-11-25"))
    found = history("2025/0405(COD)", events)
    assert max(found.stages) == 3 and found.stages[3] == date(2026, 11, 25) and 5 not in found.stages
    final = history("2025/0405(COD)", events + _events(("Decision by Parliament, 1st reading", "2027-05-01")))
    assert final.stages[5] == date(2027, 5, 1)
    own = history("2025/0001(INI)", _events(("Decision by Parliament", "2026-03-01"),
                                            ("Matter referred back to the committee responsible", "2026-03-01")))
    assert own.concluded is None and 5 not in own.stages


def test_a_forecast_is_never_the_current_quarter_before_an_agreement():
    from services.predictions.stage_timeline import AGREEMENT, NEGOTIATION, forecast
    reference = {("COD", NEGOTIATION): [5] * 20, ("COD", AGREEMENT): [5] * 20}   # five days left: still Q1 2027
    today = date(2027, 2, 1)
    early = forecast("2025/0001(COD)", "tabled", _events((TRILOGUE, today)), [], reference, today)
    assert early.expected_quarter == "Q2 2027" and early.days_remaining == 59
    agreed = _events(("Approval in committee of the text agreed at 2nd reading", today))
    assert forecast("2025/0001(COD)", "tabled", agreed, [], reference, today).expected_quarter == "Q1 2027"
