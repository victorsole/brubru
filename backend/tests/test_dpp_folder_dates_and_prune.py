"""28 Dec 2026: an indicative adoption year was served as the date the passport becomes mandatory,
and the folder script deleted every DPP row it had not built itself (JRC documents, feed news)."""
import re

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from scripts import backfill_dpp_folder as job
from tests.test_sync_reference_catalogues import server  # noqa: F401


class _NoLaws:
    def execute(self, *a, **k):
        return type("R", (), {"fetchone": staticmethod(lambda: None)})()


def _sectors():
    return {r["title"].split(": ", 1)[1]: r for r in job.build_rows(_NoLaws()) if r["item_type"] == "sector"}


def test_an_indicative_year_is_never_a_mandatory_date():
    rows = _sectors()
    assert len(rows) == 11
    for name, r in rows.items():
        said = r["summary"] + "\n" + r["body_txt"]
        assert not re.search(r"mandatory from:?\s*(Q[1-4]|20\d\d)", said, re.I), name
    steel = rows["Iron and steel"]["body_txt"]
    assert "adoption planned: 2026" in steel and "18 months after" in steel
    assert "from 18 February 2027" in rows["Batteries"]["summary"]
    assert "from 1 August 2030" in rows["Toys"]["summary"]
    assert "from 23 September 2029" in rows["Detergents and surfactants"]["summary"]


@pytest.fixture()
def db(server, monkeypatch):  # noqa: F811
    engine = create_engine("postgresql+psycopg2://t@/postgres", connect_args={"host": server})
    with engine.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS economy_items, eu_laws"))
        c.execute(text("CREATE TABLE eu_laws (celex text, title text, date date, eli text)"))
        c.execute(text(
            "CREATE TABLE economy_items (id serial PRIMARY KEY, body_code text, item_type text, title text, "
            "summary text, public_url text, body_txt text, body_html text, document_date timestamptz, "
            "creation_date timestamptz, source_kind text, guid text, UNIQUE (body_code, item_type, public_url))"))
        for item_type, url in (("jrc_report", "u1"), ("event", "u2"), ("news", "u3"), ("sector", "u4")):
            c.execute(text("INSERT INTO economy_items (body_code, item_type, title, summary, public_url, body_txt, "
                           "body_html) VALUES ('dpp', :t, :t, 'old', :u, 'x', 'x')"), {"t": item_type, "u": url})
    monkeypatch.setattr(job, "SessionLocal", sessionmaker(bind=engine))
    return engine


def _types(engine):
    with engine.connect() as c:
        return {r[0] for r in c.execute(text("SELECT public_url FROM economy_items WHERE public_url LIKE 'u_'"))}


def test_apply_prunes_only_its_own_types(db, monkeypatch):
    monkeypatch.setattr("sys.argv", ["x", "--apply"])
    assert job.main() == 0
    assert _types(db) == {"u1", "u2", "u3"}


def test_dry_run_shows_before_and_after_and_writes_nothing(db, monkeypatch, capsys):
    with db.begin() as c:
        url = _sectors()["Iron and steel"]["public_url"]
        c.execute(text("INSERT INTO economy_items (body_code, item_type, title, summary, public_url, body_txt, "
                       "body_html) VALUES ('dpp', 'sector', 'Digital product passport: Iron and steel', "
                       "'Iron and steel: passport mandatory from Q4 2026 (indicative).', :u, 'x', 'x')"), {"u": url})
    monkeypatch.setattr("sys.argv", ["x", "--dry-run"])
    assert job.main() == 0
    out = capsys.readouterr().out
    assert "before: Iron and steel: passport mandatory from Q4 2026 (indicative)." in out
    assert "after : Iron and steel: delegated act adoption planned for 2026" in out
    assert "[DELETE] sector: sector" in out and "[DELETE] jrc_report" not in out
    assert _types(db) == {"u1", "u2", "u3", "u4"}


def test_only_one_type_can_be_applied(db, monkeypatch):
    monkeypatch.setattr("sys.argv", ["x", "--apply", "--only", "sector"])
    assert job.main() == 0
    with db.connect() as c:
        got = dict(c.execute(text("SELECT item_type, count(*) FROM economy_items GROUP BY 1")).fetchall())
    assert got == {"jrc_report": 1, "event": 1, "news": 1, "sector": 11}


def test_data_points_are_the_guidance_rows_and_never_say_all_are_due_in_2027():
    rows = [r for r in job.build_rows(_NoLaws()) if r["item_type"] == "data_point"]
    assert len(rows) == 71
    by_n = {int(r["guid"].rsplit("-", 1)[1]): r["body_txt"] for r in rows}
    assert "data point 49: Safety measures" in by_n[49]
    assert "data point 16: The material composition" in by_n[16] and "Electric vehicle batteries: Not to be filled" in by_n[16]
    assert "Industrial batteries above 2 kWh: Mandatory" in by_n[67] and "XIII 4 (c)" in by_n[67]
    for body in by_n.values():
        assert "Mandatory from 18 February 2027" not in body and "not an official position" in body
        assert "not captured" not in body


def test_each_data_point_says_who_may_see_it_and_the_filter_reads_both_labels(monkeypatch):
    from services.mcp import dpp_tools

    rows = [r for r in job.build_rows(_NoLaws()) if r["item_type"] == "data_point"]
    by_n = {int(r["guid"].rsplit("-", 1)[1]): r["body_txt"] for r in rows}
    for n, who in ((16, "the public (Annex XIII, point 1)"), (6, "the public"), (49, "point 2)"),
                   (50, "notified bodies"), (67, "legitimate interest (Annex XIII, point 4)")):
        assert who in by_n[n].split("Who can access it: ")[1].split("\n")[0], n
    assert "Who can access it" not in by_n[1]
    old = [{"body_txt": b.replace("Industrial batteries above 2 kWh:", "Industrial batteries:")} for b in by_n.values()]
    new = [{"body_txt": b} for b in by_n.values()]
    counts = []
    for stored in (old, new):
        monkeypatch.setattr(dpp_tools, "_items", lambda *a, _s=stored, **k: list(_s))
        counts.append(dpp_tools.handle_dpp_data_points(battery_type="industrial")["count"])
    assert counts[0] == counts[1] and 0 < counts[0] < 71
