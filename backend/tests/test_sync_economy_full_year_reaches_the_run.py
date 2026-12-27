"""--full-year reaches _run_one through main() (27 Dec 2026, ODP integration).

A2 passed it in a lambda and A3 replaced that lambda with a closure that records what was read;
the merge kept A3's closure, so this checks the flag still arrives, or the weekly CJEU reconcile
would quietly read two months."""
import sys

from scripts import sync_economy as eco


def test_full_year_flag_is_passed_to_each_run(monkeypatch):
    seen = []

    class Db:
        def __init__(self, *a, **k):
            pass

        def __getattr__(self, name):
            return lambda *a, **k: None

    monkeypatch.setattr(eco, "ChunkedDb", Db)
    monkeypatch.setattr(eco, "_run_one", lambda db, body, itype, **kw: seen.append(kw["full_year"]) or 0)
    for argv, expected in ((["--full-year"], True), ([], False)):
        monkeypatch.setattr(sys, "argv", ["sync_economy.py", "--body", "cjeu", "--type", "case_law", *argv])
        try:
            eco.main()
        except SystemExit:
            pass
        assert seen.pop() is expected
