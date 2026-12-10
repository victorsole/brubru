"""Pure-function tests for scripts/sync_eu_laws_from_cellar.py (no network, no DB)."""

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "sync_eu_laws_from_cellar.py"
_spec = importlib.util.spec_from_file_location("sync_eu_laws_from_cellar", _PATH)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


@pytest.mark.parametrize("title,letter,expected", [
    ("Commission Implementing Regulation (EU) 2026/123 of 4 June 2026 on x", "R", "Commission Implementing Regulation"),
    ("Council Decision (CFSP) 2026/45 of 1 July 2026 concerning y", "D", "Council Decision (CFSP)"),
    ("Regulation (EU) 2026/1744 of the European Parliament and of the Council", "R", "Regulation"),
    ("Commission Decision (Euratom) 2026/1691 of 8 July 2026", "D", "Commission Decision"),
    ("Something without a number", "L", "Directive"),
])
def test_doc_type_from_title(title, letter, expected):
    assert mod.doc_type_from_title(title, letter) == expected


def test_oj_reference_format():
    assert mod.oj_reference("32026R1744", "2026-07-24") == "OJ L, 2026/1744, 24.7.2026"
    assert mod.oj_reference("32025D0007", "2025-11-03T00:00:00") == "OJ L, 2025/7, 3.11.2025"


def test_document_date_guards_cellar_errors():
    title = "Commission Implementing Regulation (EU) 2026/2053 of 10\xa0September 2026 granting"
    # Cellar held 2029-09-10: later than publication, so the title date wins
    assert mod.document_date("2029-09-10", "2026-09-14", title) == "2026-09-10"
    assert mod.document_date("2026-07-08", "2026-07-24", "x") == "2026-07-08"
    assert mod.document_date(None, "2026-07-24", "no date in title") == "2026-07-24"
    assert mod.document_date("2030-01-01", "2026-07-24", "no date in title") == "2026-07-24"


# 17 Oct 2026: every sector-3 legal act the corpus holds, not only 3YYYY[RLD]NNNN; 150 acts with an English text
# published since 1 Nov 2025 never arrived (budget acts, recommendations, corrigenda). Sector 2 stays out.
SHAPES = {"32026R1744": True, "32026R1744(01)": True, "32026D1106R(01)": True, "32005Q0520(01)R(01)": True,
          "32026H0311": True, "32026B0060": True, "32026Q00997": True, "32026C00268": True,
          "52025PC0836": False, "22026D1980": False, "22012A0727(01)R(01)": False, "C/2025/03118": False, "32026R": False}


@pytest.mark.parametrize("celex,ok", SHAPES.items())
def test_celex_shape_is_every_sector3_legal_act(celex, ok):
    assert bool(mod.CELEX_RE.match(celex)) is ok


@pytest.mark.parametrize("celex,ok", SHAPES.items())
def test_the_sparql_filter_says_the_same(celex, ok):
    import re
    # SPARQL unescapes "\\(" to "\(" inside its string literal before the regex sees it
    assert bool(re.search(mod.SPARQL_CELEX.replace("\\\\", "\\"), celex)) is ok


@pytest.mark.parametrize("celex,title,expected", [
    ("32026R1753R(01)", "Corrigendum to Commission Delegated Regulation (EU) 2026/1753 of 13 July 2026", "Regulation"),
    ("32017L2397R(03)", "Corrigendum to Directive (EU) 2017/2397", "Directive"),
    ("32015O0027R(01)", "Corrigendum to Guideline (EU) 2015/27 of the European Central Bank", "Corrigendum"),
    ("32026H0311", "Commission Recommendation (EU) 2026/311 of 29 January 2026", "Recommendation"),
    ("32026B0060", "Decision (EU) 2026/60 of the European Parliament of 22 October 2025 on discharge", "Decision"),
    ("32025B2238", "Definitive adoption (EU, Euratom) 2025/2238 of Amending budget No 2", "Other"),
    ("32026C00268", "Statement from the European Commission on future action regarding Russian oil", "Other"),
])
def test_normalized_type_spells_each_kind_as_the_corpus_does(celex, title, expected):
    assert mod.normalized_type(celex, title) == expected


def test_a_title_without_a_number_still_gets_a_type():
    assert mod.doc_type_from_title("Statement from the European Commission", "C", "32026C00268") == "Other"
    assert mod.doc_type_from_title("Something", "H", "32026H0311") == "Recommendation"


def test_a_corrigendum_takes_its_own_official_journal_number():
    assert mod.oj_reference("32026D1106R(01)", "2026-10-13", "90858", "2026") == "OJ L, 2026/90858, 13.10.2026"
    assert mod.oj_reference("32026R1744", "2026-07-24", "1744", "2026") == "OJ L, 2026/1744, 24.7.2026"


ROW = {"celex": "32026H0311", "work": "w", "pub": "2026-02-10", "ojn": "311", "ojy": "2026", "docdate": "2026-01-29",
       "title": "Commission Recommendation (EU) 2026/311 of 29 January 2026 on attracting talent for innovation",
       "eea": "0", "dg": "http://publications.europa.eu/resource/authority/corporate-body/RTD"}
FACTS = {"authors": ["COM", "RTD"], "in_force": None, "eli": "http://data.europa.eu/eli/reco/2026/311/oj",
         "entry_into_force": None, "application_dates": None, "effect_dates": None, "procedures": ["2025/0001"], "seen": True}


def test_a_new_row_carries_the_metadata_columns_and_no_side_copies():
    import json
    row = mod.build_row(ROW, {}, lambda t, l: None, FACTS, {"2025/0002"})
    assert (row["authors"], row["eli"], row["in_force"]) == (["COM", "RTD"], FACTS["eli"], None)
    assert row["procedures"] == ["2025/0001", "2025/0002"]  # Cellar and OEIL, together
    assert row["doc_type_normalized"] == "Recommendation" and row["oj"] == "OJ L, 2026/311, 10.2.2026"
    assert not {"in_force", "eli", "entry_into_force"} & set(json.loads(row["meta"]))
    bare = mod.build_row(ROW, {}, lambda t, l: None)  # Cellar's metadata unavailable: unknown, never false
    assert all(bare[c] is None for c in mod.META_COLS)


def test_the_insert_writes_every_metadata_column():
    sql = str(mod.INSERT_SQL)
    assert all(f":{c}" in sql for c in mod.META_COLS) and "in_force" in sql.split("SELECT")[0]


def test_the_catch_up_fills_empty_columns_only_and_never_in_force():
    rows = [{"id": 1, "celex": "32026H0311", "authors": None, "eli": "kept", "entry_into_force": None,
             "application_dates": None, "effect_dates": None, "procedures": None},
            {"id": 2, "celex": "32026B0060", "authors": ["EP"], "eli": "x", "entry_into_force": None,
             "application_dates": None, "effect_dates": None, "procedures": None}]
    fills = mod.catch_up_fills(rows, {"32026H0311": FACTS, "32026B0060": {"authors": ["EP"], "eli": "y"}}, {})
    assert fills == [(1, {"authors": ["COM", "RTD"], "eli": None, "entry_into_force": None, "application_dates": None,
                          "effect_dates": None, "procedures": ["2025/0001"]})]
    assert "in_force" not in mod.FILL_COLS and "in_force" not in mod.FILL_SQL
    assert all(f"{c} = coalesce(e.{c}, v.{c})" in mod.FILL_SQL for c in mod.FILL_COLS)


def test_the_catch_up_rereads_any_empty_field_for_a_week_and_authors_or_eli_for_a_month():
    """The docs promise that a field published later is filled (audit of 17 Oct 2026: only authors/ELI were re-read)."""
    sql = str(mod.CATCH_UP_SQL)
    month, week = sql.split(" OR (created_at")
    assert ":days" in month and "authors IS NULL OR eli IS NULL" in month
    assert ":any_days" in week and all(f"{c} IS NULL" in week for c in mod.FILL_COLS)
    assert mod.CATCH_UP_ANY_DAYS < mod.CATCH_UP_DAYS


def test_an_act_cellar_did_not_answer_for_makes_the_run_degraded():
    todo = [{"celex": "32026R0001"}, {"celex": "32026H0002"}]
    assert mod.unread_gap(todo, {"32026R0001": FACTS, "32026H0002": FACTS}) is None
    gap = mod.unread_gap(todo, {"32026R0001": FACTS})
    assert gap.startswith("Cellar gave no metadata for 1 of 2 acts inserted (32026H0002)")
    assert mod.unread_gap([], {}) is None


class _FakeDB:
    def __init__(self, areas):
        self.areas = areas

    def execute(self, _stmt, params):
        return [(c, self.areas[c]) for c in params["c"] if c in self.areas]


KEYWORDS = {
    "Climate Action": [("ets", 3.0), ("emission", 3.0)],
    "Economic and Financial Affairs": [("euro", 3.0), ("markets", 1.0)],
}


def test_classifier_inherits_from_amended_act():
    rel = {"w": {"amends": ["32016R0679"], "based_on": []}}
    classify = mod.make_classifier(_FakeDB({"32016R0679": "Digital Policy and Digital Economy"}), rel, KEYWORDS)
    assert classify("Commission Implementing Regulation on emissions", ["32016R0679"]) == "Digital Policy and Digital Economy"


def test_classifier_matches_whole_words_only():
    classify = mod.make_classifier(_FakeDB({}), {}, KEYWORDS)
    # substring matching would fire "ets" inside "markets" and "euro" inside "European"
    assert classify("Decision of the European Parliament on markets", []) is None
    assert classify("Amending the EU ETS and emission rules", []) == "Climate Action"


# --- O264 (10 Dec 2026): the C series, and Brubru's own Official Journal table as a second source ---

from datetime import date as _date  # noqa: E402


def test_the_query_reads_both_series_of_the_official_journal(monkeypatch):
    asked = []

    def fake(query):
        asked.append(query)
        if "OJ-C>" in query:
            return [{"celex": "32026D06409", "work": "w-c", "pub": "2026-12-07",
                     "title": "Council Decision of 3 December 2026 on an appointment"}]
        return [{"celex": "32026R2650", "work": "w-l", "pub": "2026-12-04", "title": "Regulation (EU) 2026/2650"}]

    monkeypatch.setattr(mod, "_sparql", fake)
    found = {r["celex"]: r for r in mod.discover(_date(2026, 12, 1), _date(2026, 12, 10))}
    assert sum("document-collection/OJ-L>" in q for q in asked) == 1
    assert sum("document-collection/OJ-C>" in q for q in asked) == 1
    assert found["32026R2650"]["series"] == "L" and found["32026D06409"]["series"] == "C"


def test_a_c_series_act_is_cited_in_the_c_series():
    assert mod.oj_reference("32026D06409", "2026-12-07", "6409", "2026", "C") == "OJ C, 2026/6409, 7.12.2026"
    # the form the 266 rows of the bulk export already carry
    assert mod.oj_reference("32026D05200", "2026-10-06", series="C") == "OJ C, 2026/5200, 6.10.2026"
    # an unknown series never invents a third journal
    assert mod.oj_reference("32026R1744", "2026-07-24", series="S").startswith("OJ L, ")


def test_the_five_digit_number_of_a_c_series_act_is_a_legal_act_shape():
    assert mod.CELEX_RE.match("32026D06409") and mod.CELEX_RE.match("32026H05421")
    import re as _re
    assert _re.match(mod.PG_CELEX, "32026D06409") and _re.match(mod.PG_CELEX, "32026D1106R(01)")
    assert not _re.match(mod.PG_CELEX, "22026A02592") and not _re.match(mod.PG_CELEX, "52026XC06400")


def _oj(celex, day, series, number, title):
    return {"celex": celex, "oj_date": _date.fromisoformat(day), "series": series, "oj_number": number, "title": title}


def test_rows_of_the_oj_table_take_the_shape_the_job_inserts():
    rows = mod.oj_table_rows([
        _oj("32026R2650", "2026-12-04", "L", "2026/2650", " Commission Implementing Regulation (EU) 2026/2650 of 3 December 2026 x "),
        _oj("32026D06409", "2026-12-07", "C", "C/2026/6409", "Council Decision of 3 December 2026 on an appointment"),
        _oj("22026A02592", "2026-11-30", "L", "2026/2592", "An international agreement"),   # sector 2: not a legal act
        _oj("32026R9999", "2026-12-04", "L", "2026/9999", "  "),                              # no title: not written
    ])
    assert [r["celex"] for r in rows] == ["32026R2650", "32026D06409"]
    l, c = rows
    assert (l["pub"], l["ojy"], l["ojn"], l["series"]) == ("2026-12-04", "2026", "2650", "L")
    assert (c["pub"], c["ojy"], c["ojn"], c["series"]) == ("2026-12-07", "2026", "6409", "C")
    assert l["title"].startswith("Commission Implementing") and "work" not in l
    assert l["discovered_in"] == "oj_entries"


def test_cellar_wins_where_both_list_an_act_and_the_oj_table_adds_the_rest():
    cellar = [{"celex": "32026R2650", "work": "w", "title": "from Cellar"}]
    oj = [{"celex": "32026R2650", "title": "from the OJ table"}, {"celex": "32026R2656", "title": "only in the OJ table"}]
    merged = mod.merge_sources(cellar, oj)
    assert [(r["celex"], r["title"]) for r in merged] == [("32026R2650", "from Cellar"), ("32026R2656", "only in the OJ table")]
    assert mod.merge_sources([], oj) == oj


def test_an_act_from_the_oj_table_builds_a_complete_row_without_cellar():
    row = mod.oj_table_rows([_oj("32026D06409", "2026-12-07", "C", "C/2026/6409",
                                 "Council Decision of 3 December 2026 on the appointment of the Executive Director")])[0]
    built = mod.build_row(row, {}, lambda *_: None)
    assert built["celex"] == "32026D06409" and built["oj"] == "OJ C, 2026/6409, 7.12.2026"
    assert str(built["date"]) == "2026-12-03", "the act's own date comes from its title, not the publication day"
    assert built["doc_type_normalized"] == "Decision" and (built["letter"], built["number"]) == ("D", 6409)
    import json as _json
    meta = _json.loads(built["meta"])
    assert meta["discovered_in"] == "oj_entries" and meta["oj_series"] == "C" and meta["cellar_work"] is None
    assert built["xml"].endswith("/celex/32026D06409")


class _Result:
    def __init__(self, rows=(), scalar=None):
        self._rows, self._scalar = list(rows), scalar

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def fetchall(self):
        return self._rows

    def scalar(self):
        return self._scalar

    def __iter__(self):
        return iter(self._rows)

    @property
    def rowcount(self):
        return 1


class _WeekendDB:
    """Holds the OJ table's rows for a window and records what the job inserts."""

    def __init__(self, oj_rows, already=()):
        self.oj_rows, self.already, self.inserted = oj_rows, set(already), []

    def execute(self, stmt, params=None):
        sql = " ".join(str(stmt).split())
        if "FROM oj_entries" in sql:
            return _Result(self.oj_rows)
        if sql.startswith("SELECT celex FROM eu_laws"):
            return _Result([(c,) for c in params["c"] if c in self.already])
        if sql.startswith("INSERT INTO eu_laws"):
            self.inserted.append(params["celex"])
            return _Result()
        if sql.startswith("SELECT count(*) FROM eu_laws"):
            return _Result(scalar=len([c for c in params["c"] if c in self.inserted]))
        return _Result()

    def rollback(self):
        pass

    def commit(self):
        pass

    def close(self):
        pass


def _run_main(monkeypatch, db, sparql, resolves=lambda celex: True):
    runs = []
    monkeypatch.setattr(mod, "SessionLocal", lambda: db)
    monkeypatch.setattr(mod, "_sparql", sparql)
    monkeypatch.setattr(mod, "cellar_facts", lambda *a, **k: {})
    monkeypatch.setattr(mod, "oeil_procedures", lambda rows: {})
    monkeypatch.setattr(mod, "make_classifier", lambda *a, **k: (lambda *_: None))
    monkeypatch.setattr(mod, "catch_up", lambda *a, **k: 0)
    monkeypatch.setattr(mod, "record_run", lambda _db, **kw: runs.append(kw))
    monkeypatch.setattr(mod, "cellar_resolves", resolves)
    monkeypatch.setattr(mod.sys, "argv", ["sync", "--since", "2026-12-01", "--until", "2026-12-05", "--apply"])
    return mod.main(), runs


FRIDAY = [_oj("32026R2650", "2026-12-04", "L", "2026/2650", "Commission Implementing Regulation (EU) 2026/2650 of 3 December 2026 x"),
          _oj("32026D2679", "2026-12-04", "L", "2026/2679", "Council Decision (EU) 2026/2679 of 30 November 2026 y")]


def test_the_weekend_of_4_december_acts_cellar_stopped_listing_still_arrive(monkeypatch):
    db = _WeekendDB(FRIDAY)
    rc, runs = _run_main(monkeypatch, db, lambda q: [])      # SPARQL answers, and lists nothing
    assert rc == 0 and sorted(db.inserted) == ["32026D2679", "32026R2650"]
    # the acts are in, their Cellar metadata is owed: the run says so instead of reading as a clean success
    assert runs[0]["status"] == "degraded" and runs[0]["items_added"] == 2
    assert "Cellar gave no metadata for 2 of 2" in runs[0]["error"]


def test_a_run_with_cellar_down_still_loads_what_the_oj_table_lists(monkeypatch):
    def down(_q):
        raise RuntimeError("Cellar SPARQL failed after 3 attempts: 504 Gateway Time-out")

    db = _WeekendDB(FRIDAY, already={"32026R2650"})
    rc, runs = _run_main(monkeypatch, db, down)
    assert rc == 0 and db.inserted == ["32026D2679"]
    assert runs[0]["status"] == "degraded" and "could not be read" in runs[0]["error"]


def test_cellar_down_and_an_empty_oj_table_is_a_failed_run_not_a_quiet_one(monkeypatch):
    def down(_q):
        raise RuntimeError("Cellar SPARQL failed after 3 attempts: 504 Gateway Time-out")

    rc, runs = _run_main(monkeypatch, _WeekendDB([]), down)
    assert rc == 1 and runs[0]["status"] == "failed"


def test_nothing_is_inserted_twice(monkeypatch):
    db = _WeekendDB(FRIDAY, already={"32026R2650", "32026D2679"})
    rc, runs = _run_main(monkeypatch, db, lambda q: [])
    assert rc == 0 and db.inserted == [] and runs[0]["status"] == "success" and runs[0]["items_added"] == 0


def test_cellar_down_is_reported_even_when_nothing_was_left_to_insert(monkeypatch):
    def down(_q):
        raise RuntimeError("Cellar SPARQL failed after 3 attempts: 504 Gateway Time-out")

    db = _WeekendDB(FRIDAY, already={"32026R2650", "32026D2679"})
    rc, runs = _run_main(monkeypatch, db, down)
    assert rc == 0 and db.inserted == []
    assert runs[0]["status"] == "degraded" and "could not be read" in runs[0]["error"]


def test_an_oj_table_number_the_publications_office_does_not_know_is_never_loaded(monkeypatch):
    """137 L-series rows of oj_entries (May to September 2026) carry a number built from the OJ number."""
    guessed = _oj("32026D1472", "2026-06-30", "L", "2026/1472", "Directive (EU) 2026/1472 of the European Parliament and of the Council")
    db = _WeekendDB(FRIDAY + [guessed])
    rc, runs = _run_main(monkeypatch, db, lambda q: [], resolves=lambda celex: celex != "32026D1472")
    assert rc == 0 and sorted(db.inserted) == ["32026D2679", "32026R2650"]


def test_an_act_the_resolver_could_not_be_asked_about_waits_for_the_next_run(monkeypatch):
    db = _WeekendDB(FRIDAY)
    rc, runs = _run_main(monkeypatch, db, lambda q: [], resolves=lambda celex: None)
    assert rc == 0 and db.inserted == []
    assert runs[0]["status"] == "degraded" and "could not be confirmed" in runs[0]["error"]


def test_acts_cellar_lists_itself_are_not_asked_about_again():
    asked = []
    rows = [{"celex": "32026R2650", "work": "w"}, {"celex": "32026R2656", "discovered_in": "oj_entries"}]
    confirmed, refused, unasked = mod.confirm_oj_only(rows, resolves=lambda c: asked.append(c) or True)
    assert asked == ["32026R2656"] and len(confirmed) == 2 and not refused and not unasked


@pytest.mark.parametrize("status,expected", [(303, True), (404, False), (500, None), (200, None)])
def test_the_resolver_answer_is_read_as_known_unknown_or_unasked(monkeypatch, status, expected):
    class R:
        status_code = status
    monkeypatch.setattr(mod.httpx, "head", lambda *a, **k: R())
    assert mod.cellar_resolves("32026R2650") is expected


def test_a_resolver_that_cannot_be_reached_is_unasked_not_unknown(monkeypatch):
    def boom(*a, **k):
        raise mod.httpx.ConnectError("no route")
    monkeypatch.setattr(mod.httpx, "head", boom)
    assert mod.cellar_resolves("32026R2650") is None


def test_only_binding_kinds_are_taken_from_the_c_series(monkeypatch):
    assert mod.wanted("32026D06409", "C") and mod.wanted("32026R06000", "C") and mod.wanted("32026L06001", "C")
    assert not mod.wanted("32026H05421", "C") and not mod.wanted("32026B05533", "C") and not mod.wanted("32026A06391", "C")
    assert mod.wanted("32026H2000", "L"), "the L series keeps every kind it always held"
    asked = []
    monkeypatch.setattr(mod, "_sparql", lambda q: asked.append(q) or [])
    mod.discover(_date(2026, 12, 1), _date(2026, 12, 10))
    c_query = next(q for q in asked if "OJ-C>" in q)
    l_query = next(q for q in asked if "OJ-L>" in q)
    assert "[RLD][0-9]{1,6}" in c_query and "[A-Z][0-9]{1,6}" in l_query
    rows = mod.oj_table_rows([_oj("32026H05421", "2026-10-16", "C", "C/2026/5421", "Council Recommendation of 9 October 2026"),
                              _oj("32026D05381", "2026-10-12", "C", "C/2026/5381", "Council Decision of 9 October 2026")])
    assert [r["celex"] for r in rows] == ["32026D05381"]


def test_a_named_act_takes_its_series_from_cellar(monkeypatch):
    def fake(query):
        assert "?coll" in query
        c = "OJ-C" if "32026D06409" in query else "OJ-L"
        return [{"work": "w", "pub": "2026-12-07", "title": "t",
                 "coll": f"http://publications.europa.eu/resource/authority/document-collection/{c}"}]
    monkeypatch.setattr(mod, "_sparql", fake)
    got = {r["celex"]: r["series"] for r in mod.discover_celex(["32026D06409", "32026R2650"])}
    assert got == {"32026D06409": "C", "32026R2650": "L"}
