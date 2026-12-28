"""EFSA Journal texts from Europe PMC: full text, else the abstract, weekly (Victor, 28 Dec 2026)."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from api import cron
from scripts import fetch_efsa_journal_bodies as s

BACKEND = Path(__file__).resolve().parents[1]
ABSTRACT = "<h4>Summary</h4>The Panel assessed the safety of the additive. " * 6


def test_the_weekly_tier_runs_it_with_apply_and_records_it():
    tree = ast.parse((BACKEND / "api" / "cron.py").read_text())
    fn = next(n for n in tree.body if getattr(n, "name", "") == "cron_sync_weekly")
    [call] = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_run_script_async"
              and n.args[0].value == "efsa_journal_bodies"]
    assert (BACKEND / call.args[1].value).is_file()
    args = ast.literal_eval(call.args[2])
    [timeout] = [k.value.value for k in call.keywords if k.arg == "timeout"]
    assert args[0] == "--apply" and float(args[args.index("--max-seconds") + 1]) < timeout
    assert "efsa_journal_bodies" in cron._WEEKLY_TIER_RECORDED


def test_no_full_text_means_the_abstract_marked_as_such(monkeypatch):
    hit = {"resultList": {"result": [{"title": "Safety of an additive", "abstractText": ABSTRACT}]}}
    monkeypatch.setattr(s, "_get", lambda url: json.dumps(hit).encode())
    txt, why = s.full_text("10.2903/x", "Safety of an additive")
    assert why == "abstract" and txt.startswith(s.ABSTRACT_MARK) and "<h4>" not in txt
    assert s.full_text("10.2903/x", "Another article entirely")[0] is None


class _Db:
    def __init__(self, rows):
        self.rows, self.written = rows, []

    def execute(self, stmt, params):
        if str(stmt).lstrip().startswith("SELECT"):
            return SimpleNamespace(fetchall=lambda: self.rows)
        self.written.append((str(stmt), params))
        return SimpleNamespace(rowcount=1)

    def commit(self):
        pass

    def close(self):
        pass


def _row(n, held=""):
    return SimpleNamespace(id=n, title="T", held=held,
                           public_url=f"https://efsa.onlinelibrary.wiley.com/doi/10.2903/{n}")


def _run(monkeypatch, rows, answers, argv):
    db = _Db(rows)
    monkeypatch.setattr(s, "SessionLocal", lambda: db)

    def full_text(doi, title):
        a = answers[int(doi.rsplit("/", 1)[1])]
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(s, "full_text", full_text)
    return s.main(argv), db


def test_dry_run_writes_nothing(monkeypatch):
    rc, db = _run(monkeypatch, [_row(1)], {1: ("x" * 600, "")}, [])
    assert rc == 0 and db.written == []


def test_apply_stores_new_texts_only_and_never_over_a_longer_or_real_text(monkeypatch):
    held = s.ABSTRACT_MARK + " old"
    rc, db = _run(monkeypatch, [_row(1), _row(2, held), _row(3, held)],
                  {1: ("x" * 600, ""), 2: ("a" * 300, "abstract"), 3: ("y" * 600, "")}, ["--apply"])
    assert rc == 0 and [p["id"] for _, p in db.written] == [1, 3]      # the held abstract is not rewritten
    assert all("length(body_txt) < length(:t)" in q and "body_txt LIKE :mark" in q for q, _ in db.written)


def test_nothing_new_is_a_success_and_a_dead_source_is_not(monkeypatch, capsys):
    assert _run(monkeypatch, [_row(1)], {1: (None, "not in Europe PMC")}, ["--apply"])[0] == 0
    assert _run(monkeypatch, [_row(1)], {1: OSError()}, ["--apply"])[0] == 1
    assert _run(monkeypatch, [_row(1), _row(2)], {1: OSError(), 2: (None, "not in Europe PMC")}, ["--apply"])[0] == 0
    assert "[SYNC_STATUS] degraded: 1 of 2" in capsys.readouterr().out


def test_a_run_cut_short_keeps_what_it_already_read(monkeypatch):
    class Cut(BaseException):
        pass

    db = _Db([_row(1), _row(2)])
    monkeypatch.setattr(s, "SessionLocal", lambda: db)

    def full_text(doi, title):
        if doi.endswith("/2"):
            raise Cut()
        return "x" * 600, ""
    monkeypatch.setattr(s, "full_text", full_text)
    with pytest.raises(Cut):
        s.main(["--apply"])
    assert [p["id"] for _, p in db.written] == [1]


def test_it_stops_at_its_time_budget_and_says_what_is_left(monkeypatch, capsys):
    clock = [0.0]
    monkeypatch.setattr(s.time, "monotonic", lambda: clock[0])
    db = _Db([_row(1), _row(2), _row(3)])
    monkeypatch.setattr(s, "SessionLocal", lambda: db)

    def full_text(doi, title):
        clock[0] += 100
        return "x" * 600, ""
    monkeypatch.setattr(s, "full_text", full_text)
    assert s.main(["--apply", "--max-seconds", "150"]) == 0
    assert [p["id"] for _, p in db.written] == [1, 2]
    assert "1 of 3 rows left" in capsys.readouterr().out
