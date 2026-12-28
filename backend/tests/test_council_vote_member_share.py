"""B097/O322: qmv.member_states_pct is a share of Member States or nothing, never a count."""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import fix_council_vote_member_share as fix  # noqa: E402
from services.scrapers import council_votes_client as client  # noqa: E402

EU = [c for c in client.EU27 if c != "GR"]


def _votes(in_favour, read=27):
    return {c: ("for" if n < in_favour else "abstain") for n, c in enumerate(EU[:read])}


@pytest.mark.parametrize("raw, in_favour, read, stored, confidence", [
    (26, 26, 27, 96.296, "high"),          # the count printed on the sheet
    (27, 27, 27, 100.0, "high"),
    ("26", 26, 27, 96.296, "high"),
    (96.3, 26, 27, 96.3, "high"),          # a real share is left as it is
    (100, 27, 27, 100.0, "high"),
    (26, 27, 27, None, "medium"),          # a count that is not the tally
    (93.78, 25, 27, None, "medium"),       # the population figure
    (66.67, 20, 27, None, "medium"),
    ("n/a", 20, 27, None, "medium"),
    (None, 20, 27, None, "unchecked"),
    (24, 24, 26, None, "low"),             # 26 States read: no share of 27 to make
    (92.31, 24, 26, 92.31, "low"),
])
def test_member_share(raw, in_favour, read, stored, confidence):
    assert client.member_share(raw, in_favour, read) == (stored, confidence)


@pytest.mark.parametrize("raw, in_favour, stored, calls", [
    (26, 26, 96.296, 1),                   # was two paid calls
    (93.78, 25, None, 1),                  # rounded to the tally before: still one call
    (50, 26, None, 2),                     # did not fit before: still two
    (None, 26, None, 2),
])
def test_the_reader_stores_the_share_and_buys_no_extra_call(monkeypatch, raw, in_favour, stored, calls):
    asked = []
    reading = {"countries": [{"code": c, "vote": v} for c, v in _votes(in_favour).items()],
               "qmv": {"member_states_pct": raw, "population_pct": 93.78}}
    monkeypatch.setattr(client, "_vision_call", lambda b64, model, key, answered=None: asked.append(model) or reading)
    got = client.vision_extract(b"png", "key")
    assert got["qmv"] == {"member_states_pct": stored, "population_pct": 93.78} and len(asked) == calls


def _row(key, raw, in_favour, confidence="medium"):
    return {"id": f"00000000-0000-0000-0000-{key:012d}", "vote_key": f"council-{key}",
            "country_breakdown": {"votes": _votes(in_favour), "confidence": confidence, "meeting_no": "1",
                                  "qmv": {"member_states_pct": raw, "population_pct": 97.97}}}


ROWS = [_row(1, 26, 26), _row(2, 96.3, 26, "high"), _row(3, 73.13, 23), _row(4, None, 27, "high")]


class _Db:
    def __init__(self, rows):
        self.rows, self.updates, self.commits = rows, [], 0

    def execute(self, statement, params=None):
        db = self

        class R:
            rowcount = 1

            def mappings(self):
                return self

            def all(self):
                return db.rows
        if str(statement).startswith("UPDATE"):
            self.updates.append(params)
        return R()

    def commit(self):
        self.commits += 1

    def close(self):
        pass


@pytest.fixture
def db(monkeypatch, tmp_path):
    db = _Db(ROWS)
    monkeypatch.setattr(fix, "SessionLocal", lambda: db)
    monkeypatch.setattr(fix, "BACKUPS", tmp_path)
    for name in ("vision_extract", "_vision_call"):
        monkeypatch.setattr(client, name, lambda *a, **k: pytest.fail("a model was called"))
    return db


def test_a_dry_run_lists_and_writes_nothing(db, tmp_path, capsys):
    assert fix.main([]) == 0
    assert db.updates == [] and db.commits == 0 and list(tmp_path.iterdir()) == []
    assert "2 of 4 Council votes would change" in capsys.readouterr().out


def test_apply_backs_up_then_rewrites_only_what_changes(db, tmp_path):
    assert fix.main(["--apply"]) == 0
    backup = json.loads(next(tmp_path.iterdir()).read_text())
    assert [b["old"]["qmv"]["member_states_pct"] for b in backup] == [26, 73.13]
    new = [json.loads(u["new"]) for u in db.updates]
    assert [(n["qmv"]["member_states_pct"], n["confidence"]) for n in new] == [(96.296, "high"), (None, "medium")]
    assert new[0]["votes"] == _votes(26) and new[0]["qmv"]["population_pct"] == 97.97 and db.commits == 1


def test_no_backup_no_write(db, monkeypatch):
    def broken(found, folder):
        raise RuntimeError("disk")
    monkeypatch.setattr(fix, "back_up", broken)
    with pytest.raises(RuntimeError):
        fix.main(["--apply"])
    assert db.updates == []


class _ChangingDb(_Db):
    """Another writer rewrites the first row between the read and the update. The update is applied
    as Postgres would: with the guard, only to a row that still reads as it did."""

    def __init__(self, rows):
        super().__init__(rows)
        self.stored = {r["id"]: json.loads(json.dumps(r["country_breakdown"])) for r in rows}
        self.first = rows[0]["id"]

    def execute(self, statement, params=None):
        sql = str(statement)
        if not sql.startswith("UPDATE"):
            return super().execute(statement, params)
        self.stored[self.first]["meeting_no"] = "rewritten since"
        guarded = "AND country_breakdown = CAST(:old AS jsonb)" in sql
        hit = not guarded or self.stored[params["id"]] == json.loads(params["old"])
        if hit:
            self.stored[params["id"]] = json.loads(params["new"])
        return type("R", (), {"rowcount": int(hit)})()


def test_a_row_rewritten_since_the_read_is_left_alone(monkeypatch, tmp_path, capsys):
    db = _ChangingDb(ROWS)
    monkeypatch.setattr(fix, "SessionLocal", lambda: db)
    monkeypatch.setattr(fix, "BACKUPS", tmp_path)
    assert fix.main(["--apply"]) == 1
    changed, other = db.stored[ROWS[0]["id"]], db.stored[ROWS[2]["id"]]
    assert changed["meeting_no"] == "rewritten since" and changed["qmv"]["member_states_pct"] == 26
    assert other["qmv"]["member_states_pct"] is None
    assert "1 of 2 row(s) rewritten" in capsys.readouterr().out


@pytest.mark.parametrize("argv, read_only", [([], True), (["--dry-run"], True), (["--apply"], False)])
def test_only_a_dry_run_opens_its_transaction_read_only(db, argv, read_only):
    ran = []
    real = db.execute
    db.execute = lambda statement, params=None: ran.append(str(statement)) or real(statement, params)
    fix.main(argv)
    assert (ran[0] == "SET TRANSACTION READ ONLY") is read_only
    assert any("READ ONLY" in s for s in ran) is read_only
