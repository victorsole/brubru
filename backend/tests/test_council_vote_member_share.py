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
