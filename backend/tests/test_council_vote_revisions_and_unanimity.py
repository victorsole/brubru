"""B142: a re-issued voting sheet (REV) replaces the earlier one. B143: a unanimity sheet prints no
population totals, so only the counts of members can be checked (28 Dec 2026)."""
import json
from datetime import date, datetime, timezone

import pytest

from api.v1._council_votes_from_register import superseded
from scripts import sync_council_votes as sync
from services.scrapers import council_votes_client as client
from tests.test_council_voting_results_from_register import TALLY, _client, _Result, _sheet

UTC = timezone.utc
INIT = _sheet(1, "ST-16648-2026-INIT", datetime(2026, 11, 30, tzinfo=UTC), "DIRECTIVE on VAT")
REV = _sheet(2, "ST-16648-2026-REV-1", datetime(2026, 12, 1, tzinfo=UTC), "DIRECTIVE on VAT")
COR = _sheet(3, "ST-16648-2026-COR-1", datetime(2026, 12, 2, tzinfo=UTC), "DIRECTIVE on VAT")


class _DB:
    def execute(self, statement, *a):
        if "legislative_carriages" in str(statement):
            return _Result([])
        return _Result([{**TALLY, "vote_key": "council-ST-16648-2026-INIT"}]
                       if "ep_roll_call_votes" in str(statement) else [INIT, REV, COR])


def test_the_latest_revision_replaces_the_others_and_a_corrigendum_does_not():
    keys = ["council-ST-1-2026-INIT", "council-ST-1-2026-REV-1", "council-ST-1-2026-REV-2",
            "council-ST-1-2026-COR-1", "council-ST-2-2026-INIT", "ST-3-2026-REV-1"]
    assert superseded(keys) == {"council-ST-1-2026-INIT": "council-ST-1-2026-REV-2",
                                "council-ST-1-2026-REV-1": "council-ST-1-2026-REV-2"}


@pytest.mark.parametrize("base", ["/api/v2/council/council-voting-results"])
def test_the_list_hides_the_replaced_sheet_and_the_item_names_its_replacement(base):
    c = _client(_DB())
    ids = lambda q: [d["id"] for d in c.get(base + q).json()["data"]]
    assert ids("") == [COR["id"], REV["id"]]
    assert ids("?include_removed=true") == [COR["id"], REV["id"], INIT["id"]]
    old = c.get(f"{base}/{INIT['id']}").json()
    assert old["superseded_by"] == REV["id"] and old["updated_date"].startswith("2026-12-08")
    assert c.get(f"{base}/{REV['id']}").json()["superseded_by"] is None


def test_the_replaced_sheet_counts_as_changed_when_its_revision_arrived():
    class _Unread(_DB):
        def execute(self, statement, *a):
            sql = str(statement)
            return _Result([] if "ep_roll_call_votes" in sql or "legislative_carriages" in sql else [INIT, REV])

    old = _client(_Unread()).get(f"/api/v2/council/council-voting-results/{INIT['id']}").json()
    assert old["updated_date"].startswith("2026-12-01")


def test_the_daily_job_does_not_pay_to_read_a_replaced_sheet():
    rows = [{"external_id": k, "url": "u", "title": "t", "published_date": INIT["published_date"]}
            for k in ("ST-16648-2026-REV-1", "ST-16648-2026-INIT")]

    class _Session:
        def execute(self, statement, params=None):
            sql = str(statement)
            return type("R", (), {"scalar": lambda _: INIT["published_date"], "mappings": lambda _: rows,
                                  "scalars": lambda _: [r["external_id"] for r in rows]})()

    work, _ = sync.work_list(_Session(), 120, date(2026, 12, 28))
    assert [r["external_id"] for r in work] == ["ST-16648-2026-REV-1"]


def test_meub_lists_the_latest_revision_only():
    from api.ep_votes import list_council
    from models.ep_vote import EpVote

    votes = [EpVote(vote_key=f"council-ST-16648-2026-{v}", level="council", title=v, country_breakdown={})
             for v in ("INIT", "REV-1")]

    class _Q:
        def __init__(self, what):
            self.what = what

        def filter(self, *a):
            return self

        def all(self):
            return votes

        def __iter__(self):
            return iter([(v.vote_key,) for v in votes])

    db = type("D", (), {"query": lambda _, what: _Q(what)})()
    out = list_council(config=None, search=None, procedure=None, sort_by="date", limit=50, offset=0, db=db)
    assert out["total"] == 1 and [i["title"] for i in out["items"]] == ["REV-1"]


ALL_FOR = {c: "for" for c in client.EU27 if c != "GR"}


def _printed(population=(None, None, None), members=(27, 0, 0, 0)):
    return {c: {"members": n, "population_pct": p}
            for c, n, p in zip(client.CHOICES, members, (*population, None))}


@pytest.mark.parametrize("rule", ["unanimity", "Unanimity*", "simple majority"])
def test_without_population_totals_the_members_are_checked_alone(rule):
    assert client.check_reading(ALL_FOR, _printed(), date(2026, 11, 30), rule) == []
    one_wrong = {**ALL_FOR, "HU": "against"}
    assert client.check_reading(one_wrong, _printed(), date(2026, 11, 30), rule) != []


def test_the_population_check_stays_for_any_other_sheet():
    day = date(2026, 11, 30)
    for rule in (None, "", "qualified majority"):
        assert client.check_reading(ALL_FOR, _printed(), day, rule) != []
    # A rule misread as unanimity on a sheet that prints shares is still checked against them.
    assert client.check_reading(ALL_FOR, _printed(population=(90.0, 0.0, 10.0)), day, "unanimity") != []


def test_the_reading_asks_for_the_rule_and_keeps_it(monkeypatch):
    assert "voting_rule" in client._VISION_PROMPT
    monkeypatch.setattr(client, "usable_engines", lambda key: ("m",))
    data = {"voting_rule": "unanimity", "countries": [{"code": c, "vote": "for"} for c in ALL_FOR],
            "totals": {"yes": {"members": 27}, "no": {"members": 0}, "abstain": {"members": 0},
                       "not_participating": {"members": 0}}}
    monkeypatch.setattr(client, "_vision_call", lambda *a, **k: json.loads(json.dumps(data)))
    got = client.vision_extract(b"x", "key", day=date(2026, 11, 30))
    assert got["confidence"] == "high" and got["votes_for"] == 27
    assert client.stored_form(got)["breakdown"]["voting_rule"] == "unanimity"
