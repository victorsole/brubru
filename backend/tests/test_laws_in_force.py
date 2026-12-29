"""in_force: the date answers where the Publications Office's flag lags, the flag everywhere else (B194)."""
import asyncio
from datetime import date

import pytest

from scripts import leg_export_metadata as lem
from scripts import refresh_eu_laws_in_force as daily
from scripts import repair_eu_laws_in_force as repair
from services.laws_in_force import in_force

TODAY = date(2026, 12, 29)
OPEN = ["9999-12-31"]


@pytest.mark.parametrize("flag,celex,starts,ends,want", [
    (False, "32026R2648", [date(2026, 12, 23)], OPEN, True),        # entered into force, the flag lags
    (None, "32026R2849", ["2026-12-23"], OPEN, True),               # no flag yet
    (False, "32026R2649", ["2026-12-29"], OPEN, True),              # the day itself
    (False, "32026R2650", ["2026-12-30"], OPEN, False),             # a future date: the flag
    (None, "32026D0001", [], OPEN, None),                           # no date: unknown stays unknown
    (False, "32021R1413", ["2021-09-19"], ["2026-10-10"], False),   # repealed or expired
    (False, "32021R1414", ["2021-09-19"], ["2026-12-29"], True),    # last day of validity
    (False, "32021R1415", ["2021-09-19"], ["2027-06-30"], True),    # temporary act still running
    (False, "32008R1272", ["2009-01-20"], ["2015-05-31", "9999-12-31"], True),  # CLP: the latest end counts
    (True, "32008R1273", ["2009-01-20"], ["2015-05-31", "2026-01-01"], False),  # every end passed
    (True, "32010D0372", ["2010-07-05"], ["2026-01-12"], False),    # repealed, the stale flag does not win
    (True, "32010D0373", [], ["2026-01-12"], False),                # the same with no entry-into-force date
    (False, "32026R0009", ["2026-11-01"], ["2026-10-01"], False),   # repealed before it ever applied
    (False, "32026R0010", ["2026-11-01"], [], False),               # no end of validity stated: never assumed
    (None, "32026R0011R(01)", ["2026-11-01"], OPEN, None),          # a corrigendum
    (True, "32016R0679", ["2016-05-24"], [], True),                 # the flag is followed otherwise
    (True, "32026R2301", ["2027-01-01"], OPEN, True),
    (False, "32026R0012", ["2027-06-24", "2026-12-23"], OPEN, True),  # staged: the earliest date
])
def test_the_rule(flag, celex, starts, ends, want):
    assert in_force(flag, celex, starts, ends, TODAY) is want


def test_the_dossier_read_keeps_the_end_of_validity(monkeypatch):
    rows = [{"c": {"value": "32026R2648"}, "f": {"value": "0"}, "v": {"value": "9999-12-31"}}]
    monkeypatch.setattr(lem, "_call", lambda group, batch, budget: (True, lem._parse(group, rows)))
    got = lem.cellar_facts(["32026R2648", "32099R0001"], log=lambda m: None)
    assert got["32026R2648"]["end_validity"] == ["9999-12-31"] and got["32026R2648"]["in_force"] is False
    assert got["32099R0001"]["end_validity"] is None and not got["32099R0001"]["seen"]
    assert "?v" in lem.GROUPS["dossier"][0] and "end-of-validity ?v" in lem.GROUPS["dossier"][1]


ROWS = [(1, "32026R2648", False, [date(2026, 1, 2)]), (2, "32021R1413", True, [date(2021, 9, 19)]),
        (3, "32026R2849", None, [date(2026, 1, 2)]), (4, "32026R2301", True, [date(2026, 1, 2)]),
        (6, "32010D0372", True, [date(2010, 7, 5)]),
        (5, "32099R0001", False, [date(2026, 1, 2)])]


def _facts(flag, end):
    return {"in_force": flag, "end_validity": [end], "seen": True}


FACTS = {"32026R2648": _facts(False, "9999-12-31"), "32021R1413": _facts(False, "2026-01-01"),
         "32026R2849": _facts(None, "9999-12-31"),
         "32010D0372": _facts(True, "2026-01-12"), "32026R2301": _facts(False, "9999-12-31")}


class _Result:
    def fetchall(self):
        return ROWS


class _Db:
    def execute(self, *a, **k):
        return _Result()

    def rollback(self):
        pass

    def close(self):
        pass


def _wire(monkeypatch, module):
    written = []
    monkeypatch.setattr(module, "SessionLocal", _Db)
    monkeypatch.setattr(module, "cellar_facts", lambda celexes, **k: {c: FACTS[c] for c in celexes if c in FACTS})
    monkeypatch.setattr(daily, "write", lambda db, pairs, keep_signal: written.append((pairs, keep_signal)) or len(pairs))
    monkeypatch.setattr(daily, "MIN_ANSWERED", 0.5)
    return written


def test_the_daily_job_applies_the_rule_and_cannot_undo_it(monkeypatch, capsys):
    written = _wire(monkeypatch, daily)
    monkeypatch.setattr("sys.argv", ["x", "--apply"])
    assert daily.main() == 0
    # 4 is already true and the date keeps it so although the flag says no; 5 got no answer and is not touched
    assert written == [([(1, True), (2, False), (6, False)], False), ([(3, True)], True)]
    assert "4 decided by the dates against the flag" in capsys.readouterr().out


@pytest.mark.parametrize("args,writes", [([], 0), (["--apply"], 2)])
def test_the_repair_lists_both_directions_and_writes_only_on_apply(monkeypatch, tmp_path, capsys, args, writes):
    written = _wire(monkeypatch, repair)
    monkeypatch.setattr(repair, "BACKUPS", tmp_path)
    assert repair.main(args) == 0
    out = capsys.readouterr().out
    assert "false -> true: 1 (1 by the dates" in out and "true -> false: 2 (1 by the dates" in out
    assert "SAMPLE false -> true 32026R2648" in out and "empty -> set: 1 (true 1)" in out
    assert len(written) == writes and len(list(tmp_path.iterdir())) == (1 if writes else 0)


def test_an_unanswered_law_is_asked_until_it_answers(monkeypatch, capsys):
    written = _wire(monkeypatch, repair)
    calls = []
    none = {"in_force": None, "end_validity": None, "seen": False}

    def flaky(celexes, **k):
        calls.append(list(celexes))
        got = {c: FACTS.get(c, none) for c in celexes}
        if len(calls) == 1:
            del got["32026R2648"]              # the batch timed out
        if len(calls) < 3:
            got["32026R2849"] = none           # answered with no row, then in full
        return got

    monkeypatch.setattr(repair, "cellar_facts", flaky)
    assert repair.main([]) == 0 and not written
    assert calls[1] == ["32026R2648", "32026R2849", "32099R0001"] and calls[2] == ["32026R2849", "32099R0001"]
    assert len(calls) == 1 + repair.ROUNDS and calls[-1] == ["32099R0001"]
    out = capsys.readouterr().out
    assert "still unanswered: 0" in out and "no row at Cellar (kept as stored): 1 ['32099R0001']" in out
    assert "false -> true: 1 (1 by the dates" in out and "empty -> set: 1 (true 1)" in out


def test_too_few_answers_writes_nothing(monkeypatch):
    written = _wire(monkeypatch, repair)
    monkeypatch.setattr(daily, "MIN_ANSWERED", 0.99)
    assert repair.main(["--apply"]) == 1 and not written


def test_the_client_returns_the_earliest_start_and_every_end():
    from services.api_clients.cellar_sparql_client import CellarSPARQLClient

    class _C(CellarSPARQLClient):
        async def _cached_select(self, query, cache_ttl=0):
            assert "LIMIT 500" in query
            return [{"inForce": "0", "dateInForce": "2027-06-24", "dateEnd": "9999-12-31"},
                    {"inForce": "0", "dateInForce": "2026-12-23", "dateEnd": "9999-12-31"}]

    st = asyncio.run(_C().get_force_status("32026R2648"))
    assert st["date_in_force"] == "2026-12-23" and st["end_dates"] == ["9999-12-31"] and st["in_force"] is False


@pytest.mark.parametrize("end,want_force,want_ended", [("9999-12-31", True, False), ("2020-01-01", False, True),
                                                       (None, False, None)])
def test_the_lifecycle_route_uses_the_rule(monkeypatch, end, want_force, want_ended):
    from api.v2.legislative import eur_lex

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get_force_status(self, celex):
            return {"in_force": False, "date_in_force": "2016-05-24", "date_end_validity": end,
                    "end_dates": [end] if end else []}

    async def fake_require(db, celex):
        return None

    monkeypatch.setattr(eur_lex, "CellarSPARQLClient", _Client)
    monkeypatch.setattr(eur_lex, "require_act", fake_require)
    got = asyncio.run(eur_lex.law_lifecycle("32016R0679", user=None, db=None))
    assert got.in_force is want_force and got.repealed_or_expired is want_ended


@pytest.mark.parametrize("held,want", [(True, True), (None, False)])
def test_xref_answers_in_force_from_our_column(monkeypatch, held, want):
    from api.v2.legislative import eur_lex

    monkeypatch.setattr(eur_lex, "_read_law_xref", lambda db, c: {"in_force": False, "eli": "e"})
    monkeypatch.setattr(eur_lex, "_held_in_force", lambda db, c: held)
    monkeypatch.setattr(eur_lex, "require_celex", lambda c: c)
    captured = {}
    monkeypatch.setattr(eur_lex, "XrefResult", lambda **k: captured.update(k) or k)

    class _Q:
        def filter(self, *a):
            return self

        def first(self):
            return None

    class _D:
        def query(self, *a):
            return _Q()

        def execute(self, *a, **k):
            return _Q()

    async def fake_require(db, celex):
        return None

    monkeypatch.setattr(eur_lex, "require_act", fake_require)
    fn = next(r.endpoint for r in eur_lex.router.routes if r.path.endswith("/laws/{celex}/xref"))
    import inspect
    kwargs = {p: None for p in inspect.signature(fn).parameters}
    class _Req:
        query_params: dict = {}

    kwargs.update(celex="32016R0679", db=_D(), request=_Req())
    if "refresh" in kwargs:
        kwargs["refresh"] = False
    asyncio.run(fn(**kwargs))
    assert captured["in_force"] is want


def test_no_connection_is_kept_between_transactions():
    from sqlalchemy.pool import NullPool
    for factory in (daily.SessionLocal, repair.SessionLocal):
        db = factory()
        assert isinstance(db.get_bind().pool, NullPool)
        db.close()
