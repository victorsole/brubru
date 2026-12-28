"""Vote sheets are read by Mistral only, an unchecked count is never called high, and an unreadable
sheet is given up after three readings (27 Dec 2026)."""
import pathlib
import sys
from datetime import date, datetime

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import sync_council_votes as job  # noqa: E402
from services.scrapers import council_votes_client as client  # noqa: E402

EU = [c for c in client.EU27 if c != "GR"]


@pytest.fixture(autouse=True)
def _every_engine_is_listed(monkeypatch):
    monkeypatch.setattr(client, "usable_engines", lambda key: client.ENGINES)


def _reading(yes):
    """27 States in favour; `yes` is the count the sheet prints, None when the table was not read."""
    totals = None if yes is None else {"yes": {"members": yes, "population_pct": 100}, "no": {"members": 0},
                                       "abstain": {"members": 27 - yes, "population_pct": 0},
                                       "not_participating": {"members": 0}}
    return {"countries": [{"code": c, "vote": "for"} for c in EU], "totals": totals}


@pytest.mark.parametrize("yes, confidence, calls", [(27, "high", 1), (None, "low", 3), (26, "low", 3)])
def test_a_second_paid_call_is_made_only_for_a_reading_that_does_not_check_out(monkeypatch, yes, confidence, calls):
    models = []
    monkeypatch.setattr(client, "_vision_call", lambda b64, model, key, answered=None: models.append(model) or _reading(yes))
    assert client.vision_extract(b"png", "key", day=date(2026, 6, 29))["confidence"] == confidence
    assert models == list(client.ENGINES)[:calls]


def test_no_openai_model_is_left():
    source = pathlib.Path(client.__file__).read_text()
    assert "api.openai.com" not in source and "gpt-4o" not in source


class _Result(list):
    def scalar(self): return datetime(2026, 12, 18)
    def mappings(self): return self
    def scalars(self): return self


class _Db:
    def __init__(self, dropped): self.sql, self.dropped, self.commits = [], dropped, 0
    def close(self): pass
    def commit(self): self.commits += 1

    def execute(self, statement, params=None):
        sql = str(statement)
        self.sql.append(sql)
        if sql.lstrip().startswith("SELECT s.external_id, s.url"):
            return _Result([{"external_id": "ST-1-2026-INIT", "url": "u", "title": "t",
                             "published_date": datetime(2026, 12, 18)}])
        if sql.lstrip().startswith("SELECT s.external_id FROM"):
            return _Result(self.dropped)
        return _Result()


def _run(monkeypatch, replied, dropped=()):
    db = _Db(list(dropped))
    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "fetch_pdf", lambda url: b"pdf")
    monkeypatch.setattr(job, "parse_pdf", lambda pdf: {"has_vote_image": True, "vote_image": b"png"})
    monkeypatch.setattr(job, "vision_extract",
                        lambda png, key, answered=None, day=None: answered.extend(["m"] if replied else []) or None)
    return job.main(["--apply"], today=date(2026, 12, 27)), db


def test_an_unreadable_sheet_is_counted_and_a_silent_service_is_not(monkeypatch):
    _, db = _run(monkeypatch, replied=True)
    assert [s for s in db.sql if "jsonb_build_object" in s] and db.commits == 1
    _, db = _run(monkeypatch, replied=False)
    assert not [s for s in db.sql if s.lstrip().startswith("UPDATE")]


def test_given_up_sheets_leave_the_work_list_and_the_run_says_degraded(monkeypatch, capsys):
    _, db = _run(monkeypatch, replied=False, dropped=["ST-9-2026-INIT"])
    assert "[SYNC_STATUS] degraded: 1 voting-result sheet(s) given up" in capsys.readouterr().out
    assert any("vote_read_attempts')::int" in s and "< 3" in s for s in db.sql)
