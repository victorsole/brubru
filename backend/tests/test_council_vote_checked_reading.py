"""B098/O323: a Council vote is stored only when the rows read match the totals the sheet prints.

The six sheets below were read by eye from their own page 2 (28 Dec 2026)."""
import json
import pathlib
import sys
from datetime import date

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import reread_council_votes as reread  # noqa: E402
from services.scrapers import council_votes_client as client  # noqa: E402

EU = [c for c in client.EU27 if c != "GR"]


@pytest.fixture(autouse=True)
def _every_engine_is_listed(monkeypatch):
    monkeypatch.setattr(client, "usable_engines", lambda key: client.ENGINES)
    monkeypatch.setattr(reread, "usable_engines", lambda key: client.ENGINES)
# Population share per State as printed on the 2026 sheets, BE to SE. Two columns: all 27 voting, and
# Denmark not taking part (its cell is blank and the others are shares of the 26).
def _pop(figures, states):
    return dict(zip(states, figures.split()))


POP27 = _pop("2.63 1.42 2.42 1.32 18.47 0.30 1.20 2.30 10.86 15.18 0.86 13.19 0.22 0.41 0.64 0.15 2.11 "
             "0.13 4.02 2.03 8.29 2.38 4.21 0.47 1.21 1.24 2.34", EU)
POP26 = _pop("2.67 1.44 2.45 18.72 0.31 1.22 2.33 11.00 15.38 0.87 13.37 0.22 0.42 0.65 0.15 2.14 "
             "0.13 4.08 2.06 8.40 2.41 4.27 0.48 1.22 1.26 2.37", [c for c in EU if c != "DK"])

# key: (no, abstain, not participating, printed Yes / No / Abstain population)
SHEETS = {
    "ST-17479": ([], ["AT"], [], (97.97, 0, 2.03)),
    "ST-7886": ([], ["HU", "NL"], ["DK"], (93.78, 0, 6.22)),
    "ST-10337": ([], ["MT", "SK"], ["DK"], (98.65, 0, 1.35)),
    "ST-11288": (["LV", "NL", "SE"], ["DK", "DE", "EE"], [], (73.13, 6.78, 20.09)),
    "ST-8508": (["HR", "HU", "AT", "RO", "SI", "SK"], ["BE", "BG", "DE"], [], (66.59, 10.88, 22.52)),
    "ST-9144": (["SE"], ["AT", "PL"], [], (87.34, 2.34, 10.32)),
}
EXPECTED = {"ST-17479": (26, 0, 1, 0), "ST-7886": (24, 0, 2, 1), "ST-10337": (24, 0, 2, 1),
            "ST-11288": (21, 3, 3, 0), "ST-8508": (18, 6, 3, 0), "ST-9144": (24, 1, 2, 0)}


def sheet(key, **wrong):
    """What a model returns for a sheet read correctly; `wrong` = {code: vote} misreadings."""
    no, abstain, out, (p_yes, p_no, p_abs) = SHEETS[key]
    votes = {c: "against" if c in no else "abstain" if c in abstain else "not_participating" if c in out
             else "for" for c in EU}
    totals = {"yes": {"members": str(27 - len(no) - len(abstain) - len(out)), "population_pct": p_yes},
              "no": {"members": len(no), "population_pct": p_no},
              "abstain": {"members": len(abstain), "population_pct": p_abs},
              "not_participating": {"members": len(out)}}
    votes.update(wrong)
    return {"countries": [{"code": c, "vote": v, "population_pct": None if c in out else (POP26 if out else POP27)[c]}
                          for c, v in votes.items()], "totals": totals}


def read(monkeypatch, *answers):
    asked = []
    queue = list(answers)
    monkeypatch.setattr(client, "_vision_call",
                        lambda b64, model, key, answered=None: asked.append(model) or (queue.pop(0) if len(queue) > 1 else queue[0]))
    return client.vision_extract(b"png", "key", day=date(2026, 6, 29)), asked


@pytest.mark.parametrize("key", list(SHEETS))
def test_a_right_reading_of_a_real_sheet_is_stored(monkeypatch, key):
    got, asked = read(monkeypatch, sheet(key))
    assert got["confidence"] == "high" and got["problems"] == [] and len(asked) == 1
    assert (got["votes_for"], got["votes_against"], got["votes_abstention"], got["not_participating"]) == EXPECTED[key]
    store = client.stored_form(got)
    f, a, ab, out = EXPECTED[key]
    assert (store["votes_for"], store["votes_against"], store["votes_abstention"]) == (f, a, ab)
    # A State not taking part is in the breakdown and has no record (the table holds + - 0 only).
    assert len(store["records"]) == 27 - out and {s for _, s in store["records"]} <= {"+", "-", "0"}
    assert len(store["breakdown"]["votes"]) == 27 and "review" not in store["breakdown"]
    assert store["breakdown"]["qmv"]["member_states_pct"] == round(f / (27 - out) * 100, 3)
    assert store["breakdown"]["qmv"]["population_pct"] == SHEETS[key][3][0]


@pytest.mark.parametrize("key, wrong", [
    ("ST-7886", {"DK": "for"}),                               # the stored reading: 25/0/2
    ("ST-10337", {"DK": "for"}),                              # likewise
    ("ST-11288", {"LV": "for", "DK": "for"}),                 # 23/2/2
    ("ST-8508", {"HR": "for", "AT": "for"}),                  # 20/4/3
    ("ST-17479", {"AT": "for", "PT": "abstain"}),             # counts right, two rows exchanged
])
def test_a_wrong_reading_of_a_real_sheet_is_withheld_and_flagged(monkeypatch, key, wrong):
    got, asked = read(monkeypatch, sheet(key, **wrong), sheet(key, **wrong))
    assert got["confidence"] == "low" and got["problems"] and len(asked) == len(client.ENGINES) and got["qmv"] == {}
    store = client.stored_form(got)
    assert (store["votes_for"], store["votes_against"], store["votes_abstention"], store["records"]) == (None, None, None, [])
    assert store["breakdown"]["votes"] == {} and store["breakdown"]["review"] == got["problems"]
    assert store["breakdown"]["unverified_votes"] == got["country_breakdown"]


def test_the_second_model_is_taken_when_it_checks_out(monkeypatch):
    got, asked = read(monkeypatch, sheet("ST-7886", DK="for"), sheet("ST-7886"))
    assert got["confidence"] == "high" and got["model"] == asked[1] == client.ENGINES[1]


@pytest.mark.parametrize("spoil, says", [
    (lambda d: d.pop("totals"), "printed totals were not all read"),
    (lambda d: d["totals"]["no"].pop("members"), "printed totals were not all read"),
    (lambda d: d["totals"]["yes"].update(members=25), "do not add up to 27"),
    (lambda d: d["countries"].pop(), "26 of 27"),
    (lambda d: d["countries"].append({"code": "SE", "vote": "against"}), "read twice"),
])
def test_anything_unread_or_inconsistent_is_low(monkeypatch, spoil, says):
    data = sheet("ST-17479")
    spoil(data)
    got, _ = read(monkeypatch, data, data)
    assert got["confidence"] == "low" and says in "; ".join(got["problems"])


def test_percent_strings_with_commas_and_greece_as_gr_are_read(monkeypatch):
    data = sheet("ST-17479")
    data["totals"]["yes"]["population_pct"] = "97,97%"
    next(c for c in data["countries"] if c["code"] == "EL")["code"] = "GR"
    got, _ = read(monkeypatch, data)
    assert got["confidence"] == "high" and got["country_breakdown"]["EL"] == "for"


# ---- the official population figures ---------------------------------------

def _swapped():
    """BE and HU abstain; DE and FR are read as the abstainers: every count stays right."""
    SHEETS["T-BEHU"] = ([], ["BE", "HU"], [], (95.26, 0, 4.74))
    right, wrong = sheet("T-BEHU"), sheet("T-BEHU", BE="for", HU="for", DE="abstain", FR="abstain")
    del SHEETS["T-BEHU"]
    return right, wrong


def _without_row_shares(data):
    for c in data["countries"]:
        c.pop("population_pct")
    return data


def _without_printed_shares(data):
    for row in data["totals"].values():
        row.pop("population_pct", None)
    return data


@pytest.mark.parametrize("strip", [lambda d: d, _without_row_shares])
def test_two_states_exchanged_are_caught_without_anything_the_model_says_about_population(monkeypatch, strip):
    right, wrong = _swapped()
    assert read(monkeypatch, strip(right))[0]["confidence"] == "high"
    got, _ = read(monkeypatch, strip(wrong))
    assert got["confidence"] == "low" and "of the population" in "; ".join(got["problems"])


@pytest.mark.parametrize("pick", [0, 1])
def test_a_reading_without_the_sheets_shares_is_never_high(monkeypatch, pick):
    got, _ = read(monkeypatch, _without_printed_shares(_swapped()[pick]))
    assert got["confidence"] == "low" and "share was not read" in "; ".join(got["problems"])


def test_an_empty_group_needs_no_share_and_a_filled_one_does(monkeypatch):
    data = sheet("ST-17479")
    del data["totals"]["no"]["population_pct"]
    assert read(monkeypatch, data)[0]["confidence"] == "high"
    del data["totals"]["abstain"]["population_pct"]
    assert read(monkeypatch, data)[0]["confidence"] == "low"


def test_the_official_tables_add_up_to_the_eu_totals_the_decisions_print():
    assert {y: (len(t), sum(t.values())) for y, t in client.POPULATION.items()} == {
        2026: (27, 452_162_974), 2027: (27, 453_849_003)}


@pytest.mark.parametrize("day, confidence", [
    (date(2026, 6, 29), "high"), (date(2026, 1, 15), "high"),
    (date(2027, 1, 8), "high"),       # dated January: a December 2026 vote, checked against 2026 too
    (date(2027, 1, 31), "high"),
    (date(2027, 2, 1), "low"),        # any other month: that year's table only
    (date(2027, 6, 29), "low"), (date(2027, 12, 31), "low"),
    (date(2028, 1, 10), "low"),       # no 2028 table yet
    (date(2025, 6, 1), "low"), (None, "low"),
])
def test_the_figures_are_those_of_the_sheets_year_and_the_year_before_only_in_january(day, confidence):
    data = sheet("ST-11288")          # a 2026 sheet
    votes = {c["code"]: c["vote"] for c in data["countries"]}
    assert ("low" if client.check_reading(votes, client._printed_totals(data), day) else "high") == confidence


@pytest.mark.parametrize("day, says", [(None, "the sheet has no date"), (date(2030, 1, 5), "no official population figures for 2030")])
def test_a_sheet_with_no_date_or_an_unknown_year_says_why(day, says):
    data = sheet("ST-11288")
    votes = {c["code"]: c["vote"] for c in data["countries"]}
    got = client.check_reading(votes, client._printed_totals(data), day)
    assert len(got) == 1 and says in got[0]


def test_a_reading_with_no_date_given_is_never_high(monkeypatch):
    monkeypatch.setattr(client, "_vision_call", lambda *a, **k: sheet("ST-11288"))
    assert client.vision_extract(b"png", "key")["confidence"] == "low"


# ---- the models -----------------------------------------------------------

# docs.mistral.ai/models, "deprecated and retired" table, image-capable entries, read 28 Dec 2026:
# name -> retirement date. A deprecated model may be called until that day, not after.
RETIREMENT = {"pixtral-12b-2409": "2025-12-31", "pixtral-large-2411": "2026-05-31", "pixtral-large-latest": "2026-05-31",
              "mistral-medium-2505": "2026-08-31", "mistral-medium-2508": "2026-08-31",
              "mistral-medium-2604": "2027-04-30", "mistral-medium-3-5": "2027-04-30",
              "mistral-small-2506": "2026-07-31", "mistral-large-2411": "2026-05-31", "mistral-large-2512": "2027-04-30"}


def test_no_model_the_reader_calls_is_retired_and_each_has_a_price():
    assert all(RETIREMENT.get(m, "9999") > "2026-12-28" for m in client.ENGINES)
    assert "mistral-large-4" not in client.ENGINES and set(client.ENGINES) == set(reread.PRICES)


# ---- the re-read script --------------------------------------------------

ROW = {"id": "00000000-0000-0000-0000-000000000001", "vote_key": "council-ST-7886", "source_url": "u",
       "vote_date": "2026-03-30",
       "votes_for": 25, "votes_against": 0, "votes_abstention": 2, "total_records": 27,
       "country_breakdown": {"votes": {c: "abstain" if c in ("HU", "NL") else "for" for c in EU},
                             "confidence": "high", "meeting_no": "4167", "config": "Agriculture", "qmv": {}}}


class _Db:
    def __init__(self, rows, rowcount=1):
        self.rows, self.rowcount, self.sql, self.commits = rows, rowcount, [], 0

    def execute(self, statement, params=None):
        sql, db = str(statement), self
        self.sql.append((sql, params))

        class R:
            rowcount = db.rowcount

            def mappings(self):
                return self

            def all(self):
                if "FROM ep_roll_call_records" in sql:
                    return [{"id": "r1", "country": "DK", "vote_choice": "+"}]
                return [dict(r) for r in db.rows]
        return R()

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass

    def close(self):
        pass

    def writes(self):
        return [(s, p) for s, p in self.sql if s.split()[0] in ("UPDATE", "DELETE", "INSERT")]


@pytest.fixture
def world(monkeypatch, tmp_path):
    db, asked = _Db([ROW]), []
    monkeypatch.setattr(reread, "SessionLocal", lambda: db)
    monkeypatch.setattr(reread, "BACKUPS", tmp_path / "backups")
    monkeypatch.setattr(reread, "fetch_pdf", lambda url: b"pdf")
    monkeypatch.setattr(reread, "parse_pdf", lambda pdf: {"has_vote_image": True, "vote_image": b"png"})
    monkeypatch.setenv("MISTRAL_API_KEY", "k")
    monkeypatch.setattr(client, "_vision_call",
                        lambda b64, model, key, answered=None: asked.append(model) or sheet("ST-7886"))
    return db, asked, tmp_path


def test_the_dry_run_calls_no_model_and_writes_nothing(world, capsys):
    db, asked, tmp = world
    assert reread.main(["--pause", "0"]) == 0
    assert not asked and not db.writes() and not (tmp / "backups").exists()
    assert db.sql[0][0] == "SET TRANSACTION READ ONLY"
    assert "1 with a vote picture" in capsys.readouterr().out


def test_read_saves_the_readings_and_prints_the_diff_without_writing(world, capsys):
    db, asked, tmp = world
    assert reread.main(["--read", str(tmp / "r.json"), "--pause", "0"]) == 0
    assert len(asked) == 1 and not db.writes() and db.sql[0][0] == "SET TRANSACTION READ ONLY"
    assert json.loads((tmp / "r.json").read_text())["council-ST-7886"]["confidence"] == "high"
    out = capsys.readouterr().out
    assert "25/0/2 [high]" in out and "24/0/2 [high]" in out and "DK for>not_participating" in out
    assert f"model={client.ENGINES[0]}" in out


def test_apply_from_saved_readings_pays_nothing_backs_up_and_replaces_the_records(world, monkeypatch):
    db, asked, tmp = world
    assert reread.main(["--read", str(tmp / "r.json"), "--pause", "0"]) == 0
    monkeypatch.setattr(reread, "fetch_pdf", lambda url: pytest.fail("fetched again"))
    asked.clear()
    assert reread.main(["--apply", "--from", str(tmp / "r.json")]) == 0
    assert not asked
    backup = json.loads(next((tmp / "backups").glob("o323_council_votes_*.json")).read_text())
    assert backup[0]["votes_for"] == 25 and backup[0]["records"][0]["country"] == "DK"
    writes = db.writes()
    update = writes[0][1]
    assert (update["f"], update["ab"], update["n"]) == (24, 2, 26)
    assert json.loads(update["new"])["meeting_no"] == "4167" and json.loads(update["old"]) == ROW["country_breakdown"]
    assert writes[1][0].startswith("DELETE")
    inserted = [p for s, p in writes if s.startswith("INSERT")]
    assert len(inserted) == 26 and "DK" not in {p["c"] for p in inserted} and db.commits == 1


def test_a_row_written_since_it_was_read_keeps_its_records_and_the_run_fails(world):
    db, _, tmp = world
    db.rowcount = 0
    assert reread.main(["--apply", "--pause", "0"]) == 1
    assert [s.split()[0] for s, _ in db.writes()] == ["UPDATE"] and db.commits == 0


def test_only_high_leaves_an_unchecked_reading_alone(world, monkeypatch):
    db, _, _ = world
    monkeypatch.setattr(client, "_vision_call", lambda *a, **k: sheet("ST-7886", DK="for"))
    assert reread.main(["--apply", "--only-high", "--pause", "0"]) == 0
    assert not db.writes()


def test_an_unfetched_sheet_is_left_and_the_run_fails(world, monkeypatch):
    db, asked, _ = world
    monkeypatch.setattr(reread, "fetch_pdf", lambda url: None)
    assert reread.main(["--apply", "--pause", "0"]) == 1
    assert not asked and not db.writes()


@pytest.mark.parametrize("wrong, tally, records", [({}, (24, 0, 2), 26), ({"DK": "for"}, (None, None, None), 0)])
def test_the_daily_job_stores_by_the_same_rule(monkeypatch, capsys, wrong, tally, records):
    from datetime import date, datetime
    from scripts import sync_council_votes as job

    class Db:
        added: list = []

        def execute(self, statement, params=None):
            sql = str(statement).lstrip()

            class R(list):
                def scalar(self): return datetime(2026, 12, 18)
                def mappings(self): return self
                def scalars(self): return self
            return R([{"external_id": "ST-7886-2026-INIT", "url": "u", "title": "t",
                       "published_date": datetime(2026, 12, 18)}] if sql.startswith("SELECT s.external_id, s.url")
                     else [])

        def add(self, row): self.added.append(row)
        def flush(self): pass
        def commit(self): pass
        def close(self): pass

    db = Db()
    db.added = []
    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "fetch_pdf", lambda url: b"pdf")
    monkeypatch.setattr(job, "parse_pdf", lambda pdf: {"has_vote_image": True, "vote_image": b"png"})
    monkeypatch.setenv("MISTRAL_API_KEY", "k")
    monkeypatch.setattr(client, "_vision_call", lambda *a, **k: sheet("ST-7886", **wrong))
    assert job.main(["--apply"], today=date(2026, 12, 27)) == 0
    vote, rows = db.added[0], db.added[1:]
    assert (vote.votes_for, vote.votes_against, vote.votes_abstention) == tally
    assert vote.total_records == len(rows) == records
    out = capsys.readouterr().out
    assert ("did not match their printed totals" in out) == bool(wrong) and f"model={client.ENGINES[0]}" in out
