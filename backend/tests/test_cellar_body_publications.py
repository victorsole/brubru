"""Agency publications from Cellar by corporate author (sync_cellar_body_publications).

The job is run through main(), the way the schedule runs it, against a fake Cellar and a fake
database that records what it is asked to write."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from scripts import sync_cellar_body_publications as s

W = "http://publications.europa.eu/resource/cellar/"


def cellar_row(uuid, title, day="2026-11-03"):
    return {"w": W + uuid, "t": title, "d": day, "l": "en"}


class FakeCellar:
    def __init__(self, rows):
        self.rows, self.queries = rows, []

    def __call__(self, query, timeout=120):
        self.queries.append(query)
        return list(self.rows) if "corporate-body/ECA>" in query else []


class FakeDb:
    """Holds (id, source_kind, guid, title, document_date, removed) per body."""

    def __init__(self, held=()):
        self.held, self.writes, self.result = list(held), [], []

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        if sql.lstrip().upper().startswith(("INSERT", "UPDATE")):
            self.writes.append((sql.split()[0].upper(), params))
        if "information_schema" in sql:
            self.result = [(1,)]
        elif "SELECT id, source_kind" in sql:
            self.result = self.held if params == ("eca",) else []
        else:
            self.result = []

    def fetchone(self):
        return self.result[0] if self.result else None

    def fetchall(self):
        return self.result

    def commit(self):
        pass

    def rollback(self):
        pass


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    monkeypatch.setattr(s.cu.time, "sleep", lambda _s: None)
    monkeypatch.setattr(s.cu, "PACE_SECONDS", 0)


ROWS = [
    cellar_row("aaa", "EU transport infrastructure : further delays and some cost increases"),
    cellar_row("bbb", "Gender gaps in care : Ireland"),
    cellar_row("ccc", "A wholly new report on the management of the recovery facility"),
    cellar_row("ddd", "Официален бюлетин на Службата за сортовете растения"),
]
HELD = [
    (1, "html", "x1", "Special report 02/2026: EU transport infrastructure – Further delays and some cost increases", None, False),
    (2, "html", "x2", "Factsheet: Gender gaps in care - Ireland", None, False),
]


def inserted(db):
    return [p["guid"] for op, p in db.writes if op == "INSERT"]


def test_dry_run_writes_nothing():
    db = FakeDb(HELD)
    assert s.main(["--body", "eca", "--since", "2026-07-01"], conn=db, ask=FakeCellar(ROWS)) == 0
    assert db.writes == []


def test_apply_inserts_only_what_the_body_does_not_hold_and_never_a_foreign_title():
    db = FakeDb(HELD)
    assert s.main(["--body", "eca", "--since", "2026-07-01", "--apply", "--body-limit", "0"],
                  conn=db, ask=FakeCellar(ROWS)) == 0
    assert inserted(db) == ["cellar:ccc"]
    row = db.writes[0][1]
    assert row["document_date"] == datetime(2026, 11, 3, tzinfo=timezone.utc)
    assert row["public_url"].endswith("/publication/ccc")


def test_an_empty_source_fails_the_job():
    db = FakeDb()
    assert s.main(["--body", "eca", "--since", "2026-07-01"], conn=db, ask=FakeCellar([])) == 1


def test_one_body_failing_is_degraded_not_silent(capsys):
    def ask(query, timeout=120):
        if "corporate-body/ECDC>" in query:
            raise s.cu.CellarError("HTTP 500")
        return ROWS if "corporate-body/ECA>" in query else []

    assert s.main(["--body", "eca", "--body", "ecdc", "--since", "2026-07-01"], conn=FakeDb(), ask=ask) == 0
    assert "[SYNC_STATUS] degraded: not read: ecdc" in capsys.readouterr().out


def test_a_backfill_reads_the_span_twice_and_keeps_what_either_read_saw():
    calls = []

    def ask(query, timeout=120):
        calls.append(query)
        # the second pass (reads 7-12: dates then titles) alone has the extra work
        return ROWS[:1] if len(calls) <= 6 else ROWS[:3]

    found, _ = s.read_body("eca", s.date(2025, 1, 1), s.date(2026, 12, 27), ask=ask, passes=2)
    assert len(found) == 3 and len(calls) == 12


def test_every_type_asked_for_is_a_publication_not_a_legal_act():
    q = s.query(("ECB",), s.date(2026, 1, 1), s.date(2026, 2, 1))
    for legal in ("DEC", "GUIDELINE>", "OPIN>", "CORRIGENDUM", "REG>"):
        assert f"resource-type/{legal}" not in q


@pytest.mark.parametrize("since,runs", [("2025-01-01", 12), ("2026-12-01", 6)])
def test_main_reads_a_backfill_twice_and_a_short_window_once(since, runs):
    ask = FakeCellar(ROWS)
    s.main(["--body", "eca", "--since", since], conn=FakeDb(), ask=ask)
    assert len(ask.queries) == runs


def test_a_series_name_before_the_colon_does_not_hide_a_held_title():
    held = [(1, "html", "x", "ECDC Public Health Emergency Preparedness Assessment for Cyprus, 2025", None, False)]
    row = {"title": "Country report : public health emergency preparedness assessment for Cyprus, 2025",
           "guid": "cellar:t", "document_date": datetime(2026, 9, 1, tzinfo=timezone.utc)}
    new, _c, _s, twins = s.plan([row], held)
    assert new == []


@pytest.mark.parametrize("cellar,held,twin", [
    ("Spotlight on jobs and skills : Slovakia", "Spotlights on skills and jobs - Slovakia", True),
    ("Spotlight on jobs and skills : Sweden", "Spotlights on skills and jobs - Slovakia", False),
    ("Gender gaps in care : Spain", "Factsheet: Gender gaps in care - Ireland", False),
    ("Economic bulletin. Issue 1 / 2026", "Economic Bulletin Issue 7, 2026", False),
    ("Introduction to the ECB tokenisation reference model", "Introduction to the ECB Token Reference Model", True),
    ("The ECB survey of professional forecasters. First quarter of 2026", "The ECB Survey of Professional Forecasters - Fourth quarter of 2026", False),
    ("ECB staff macroeconomic projections for the euro area. March 2026", "Eurosystem staff macroeconomic projections for the euro area, December 2026", False),
    ("EIB investment survey 2025 : USA overview", "EIB Investment Survey 2025: CESEE overview", False),
    ("EIB investment survey 2024 : USA overview.", "EIB Investment Survey 2024: United States overview", True),
])
def test_near_twins_are_held_but_other_countries_and_editions_are_not(cellar, held, twin):
    assert bool(s.near_twin(cellar, [(held, s._words(held))])) is twin


@pytest.mark.live
def test_every_corporate_body_code_has_a_label_at_cellar():
    codes = sorted({c for v in s.BODIES.values() for c in v})
    values = " ".join(f"<{s._AUTH}corporate-body/{c}>" for c in codes)
    rows = s.cu.union_select(
        "PREFIX skos: <http://www.w3.org/2004/02/skos/core#>\n"
        f'SELECT DISTINCT ?a WHERE {{ VALUES ?a {{ {values} }} ?a skos:prefLabel ?l . FILTER(lang(?l)="en") }}', "a")
    assert sorted(r["a"].rsplit("/", 1)[1] for r in rows) == codes


def test_every_code_is_one_the_authority_table_had_on_27_december_2026():
    """The offline half of the live check: a new code must be read at Cellar first."""
    checked = set("ECB EBA ESMA EIOPA ESRB SRB EIB AMLA EPPO ESM BEREC ACER ENISA LISA LISA_2011_0 CPVO ECDC "
                  "EFSA EUDA EMCDDA EIGE CEDEFOP OSHA EEAS EASA EMSA ERA EUSPA EUROFOUND EACEA EISMEA ERC REA "
                  "EAS CERT-EU ECA EDPS EUISS EDA CHJU FCH FCH_2008_0 SESAR FUSEN SNSJU".split())
    assert {c for v in s.BODIES.values() for c in v} <= checked


def test_the_title_after_a_series_name_is_a_key_of_its_own():
    held = s.title_keys("ECDC Public Health Emergency Preparedness Assessment for Cyprus, 2025")
    assert s.is_held("Country report : public health emergency preparedness assessment for Cyprus, 2025", held)


def test_one_country_report_never_hides_another_however_alike_their_titles():
    held = [("Gender gaps in unpaid care among young parents in work : Ireland",
             s._words("Gender gaps in unpaid care among young parents in work : Ireland"))]
    assert s.near_twin("Gender gaps in unpaid care among young parents in work : Spain", held) is None
    assert s.near_twin("Gender gaps in unpaid care of young parents in work : Ireland", held)


def test_apply_never_inserts_a_near_twin():
    held = [(1, "html", "x", "Introduction to the ECB Token Reference Model", None, False)]
    rows = [cellar_row("eee", "Introduction to the ECB tokenisation reference model"), cellar_row("ccc", ROWS[2]["t"])]
    db = FakeDb(held)
    s.main(["--body", "eca", "--since", "2026-07-01", "--apply", "--body-limit", "0"], conn=db, ask=FakeCellar(rows))
    assert inserted(db) == ["cellar:ccc"]


def test_a_publication_list_says_the_publications_office_adds_to_it_and_a_news_list_does_not():
    from fastapi import APIRouter
    from api.v2.economy_endpoints import register_resource

    router = APIRouter()
    for itype, slug in (("publication", "publications"), ("news", "news")):
        register_resource(router, body_code="eca", item_type=itype, slug=slug, noun=slug, body_name="ECA",
                          acronym="ECA", source="the ECA website", tag="x")
    by_path = {r.path: r.description for r in router.routes}
    assert "cellar_pub" in by_path["/publications"] and "cellar_pub" not in by_path["/news"]


def test_a_run_out_of_time_says_which_bodies_it_did_not_read(monkeypatch, capsys):
    clock = [0.0]
    monkeypatch.setattr(s.time, "monotonic", lambda: clock[0])
    fast = FakeCellar(ROWS)

    def ask(q):
        clock[0] += 150
        return fast(q)

    s.main(["--body", "eca", "--body", "ecdc", "--since", "2026-07-01", "--max-seconds", "950"],
           conn=FakeDb(), ask=ask)
    assert "[SYNC_STATUS] degraded: not read: ecdc" in capsys.readouterr().out


def test_the_cron_passes_a_time_budget_under_its_timeout():
    from api import cron

    job = {k: (a, t) for k, _s, a, t in cron._CELLAR_RECONCILE_JOBS}["cellar_body_publications"]
    assert float(job[0][job[0].index("--max-seconds") + 1]) < job[1] - 300


def test_the_start_of_the_list_moves_each_week():
    bodies = list(s.BODIES)
    assert {s.rotated(bodies, w)[0] for w in range(1, 6)}.__len__() == 5
    assert sorted(s.rotated(bodies, 7)) == sorted(bodies)


@pytest.mark.parametrize("cellar,held,twin", [
    ("2025 SIS annual statistics", "Eurodac Annual Statistics 2025", False),
    # long titles that differ in one token only: the systems and the years must decide
    ("Annual statistics report on the operation of the central system SIS in 2025",
     "Annual statistics report on the operation of the central system Eurodac in 2025", False),
    ("Technical report on the functioning of the central system and its security 2023-2024",
     "Technical report on the functioning of the central system and its security 2024", False),
    ("SIS statistics 2024 : factsheet.", "Eurodac - 2024 Statistics - Factsheet", False),
    ("Eurodac 2023 annual report : factsheet December 2024.", "Eurodac Annual Activity Report 2024 - Factsheet", False),
    ("Home care workers : safety and health risks : report", "Summary - Residential care workers: safety and health risks", False),
    ("Annual statistics of asylum in Uzbekistan and Europe", "Annual statistics of asylum in Kazakhstan and Europe", False),
    ("Economic bulletin, Issue 4.", "Economic Bulletin Issue 7, 2026", False),
    ("ENISA threat landscape : September 2026", "ENISA Threat Landscape 2026", True),
    ("SESAR 3 JU consolidated annual activity report 2024.", "SESAR JU Consolidated Annual Activity Report 2024", True),
    ("Spotlight on jobs and skills : Slovakia", "Spotlights on skills and jobs - Slovakia", True),
])
def test_reports_of_other_systems_years_countries_or_subjects_are_not_twins(cellar, held, twin):
    assert bool(s.near_twin(cellar, [(held, s._words(held))])) is twin


def test_a_cellar_row_the_website_now_lists_points_at_the_website_row_and_is_not_removed():
    title = "A wholly new report on the management of the recovery facility"
    held = [(7, s.SOURCE_KIND, "cellar:ccc", title, None, False), (9, "html", "x9", title, None, False)]
    db = FakeDb(held)
    seen = []
    execute = db.execute
    db.execute = lambda sql, params=None: (seen.append(sql), execute(sql, params))[1]
    assert s.main(["--apply", "--body", "eca", "--since", "2026-07-01", "--body-limit", "0"],
                  conn=db, ask=FakeCellar([cellar_row("ccc", title)])) == 0
    marks = [(q, p) for q, p in zip(seen, [None] * len(seen)) if q.startswith("UPDATE economy_items SET superseded_by")]
    assert marks and ("UPDATE", (9, 7)) in db.writes
    assert not any("removed_at" in q for q in seen)


def test_text_reading_stops_at_its_own_deadline_item_by_item(monkeypatch):
    from scripts import fetch_general_publication_bodies as g
    clock = [0.0]
    monkeypatch.setattr(s.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(s.cu, "post_query", lambda *a, **k: [])
    monkeypatch.setattr(g, "pick", lambda manifs: ("m", "pdf"))

    def slow(*a):
        clock[0] += 200
        return "text", None, None

    monkeypatch.setattr(g, "fetch_one", slow)
    db = FakeDb()
    db.result = []
    db.execute = lambda sql, params=None: db.writes.append(sql) if sql.startswith("UPDATE") else None
    db.fetchall = lambda: [(i, f"cellar:{i}") for i in range(10)]
    assert s.fill_bodies(db, db, 10, 300) == (2, 0)


def test_the_weekly_slot_holds_the_two_time_budgets():
    import importlib
    cron = importlib.import_module("api.cron")
    name, _script, args, timeout = next(j for j in cron._CELLAR_RECONCILE_JOBS if j[0] == "cellar_body_publications")
    budget = sum(float(args[args.index(flag) + 1]) for flag in ("--max-seconds", "--body-seconds"))
    assert budget <= timeout - 150


def test_a_slow_cellar_is_cut_inside_a_body_and_the_half_read_body_is_carried_over(monkeypatch, capsys):
    clock = [1000.0]
    calls = []
    monkeypatch.setattr(s.time, "monotonic", lambda: clock[0])
    fast = FakeCellar(ROWS)

    def slow(q):
        calls.append(q)
        clock[0] += 100
        return fast(q)

    db = FakeDb(HELD)
    assert s.main(["--apply", "--since", "2026-07-01", "--body", "eca", "--body", "f4e", "--max-seconds", "650",
                   "--body-limit", "0"], conn=db, ask=slow) == 0
    # six reads settle eca (dates and titles, 600 s); the first for f4e starts inside the budget, its second does not
    assert len(calls) == 7 and clock[0] - 1000 == 700
    assert inserted(db) == ["cellar:ccc"]
    assert "not read: f4e" in capsys.readouterr().out


def test_a_real_request_waits_no_longer_than_the_time_left(monkeypatch):
    seen = []
    monkeypatch.setattr(s.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(s.cu, "post_query", lambda q, timeout=120: seen.append(timeout) or [])
    s.within(s.cu.post_query, 30)("q")
    assert seen == [30]


def test_dates_and_titles_are_read_ungrouped_and_chosen_here():
    asked = []

    def ask(q, timeout=120):
        asked.append(q)
        if "LANG(?t)" in q:
            return [{"w": W + "z", "t": "A titre", "l": "bg"}, {"w": W + "z", "t": "B report on the facility", "l": "en"}, {"w": W + "undated", "t": "C", "l": "en"}]
        return [{"w": W + "z", "d": "2026-10-20"}, {"w": W + "z", "d": "2026-03-01"}, {"w": W + "lost", "d": "2026-10-01"}]

    rows, settled = s.read_body("eca", s.date(2026, 1, 1), s.date(2026, 12, 27), ask=ask)
    [row] = rows.values()
    assert settled and row["title"] == "B report on the facility"
    assert row["document_date"].date() == s.date(2026, 3, 1)
    assert asked and all("GROUP BY" not in q for q in asked)
