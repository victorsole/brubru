"""The EIC Fund portfolio is read by the weekly tier, and says what it did not read."""
import sys
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from scripts import scrape_eic_fund_portfolio as job  # noqa: E402


def _card(name, sector="Health"):
    return (f'<div class="ecl-content-block"><div class="ecl-content-block__title">'
            f'<a href="/eic-fund-portfolio/{name}">{name}</a></div></div>')


class _Db:
    def __init__(self, held=()):
        self.held, self.written, self.committed = list(held), [], False

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        if params is not None:
            self.written.append(params)

    def fetchall(self):
        return [(n,) for n in self.held]

    def commit(self):
        self.committed = True

    def close(self):
        pass


def _run(monkeypatch, pages, argv, held=()):
    db = _Db(held)

    def fetch(client, theme, page):
        out = pages(theme, page)
        if isinstance(out, Exception):
            raise out
        return out
    monkeypatch.setattr(job, "_fetch", fetch)
    monkeypatch.setattr(job, "_db", lambda: db)
    monkeypatch.setattr(job, "PAUSE", 0)
    return job.main(argv), db


def _site(theme, page):
    if theme is None:
        return (_card("Alpha") if page == 0 else _card("Beta") if page == 1 else "")
    return _card("Beta") if theme == 95 and page == 0 else ""


def test_a_dry_run_writes_nothing(monkeypatch, capsys):
    rc, db = _run(monkeypatch, _site, [], held=["Gone"])
    assert rc == 0 and db.written == [] and not db.committed
    assert "2 companies listed, 2 new, 1 held but no longer listed" in capsys.readouterr().out


def test_every_page_is_written_once_with_its_theme(monkeypatch, capsys):
    rc, db = _run(monkeypatch, _site, ["--apply"])
    assert rc == 0 and db.committed
    assert {r["name"]: r["theme_code"] for r in db.written} == {"Alpha": None, "Beta": 95}
    assert "[SYNC_STATUS]" not in capsys.readouterr().out


def test_an_empty_portfolio_fails_and_writes_nothing(monkeypatch):
    rc, db = _run(monkeypatch, lambda theme, page: "", ["--apply"])
    assert rc == 1 and db.written == []


def test_a_theme_that_is_not_read_makes_the_run_degraded(monkeypatch, capsys):
    def pages(theme, page):
        return httpx.ConnectError("down") if theme == 48 else _site(theme, page)
    rc, db = _run(monkeypatch, pages, ["--apply"])
    assert rc == 0 and len(db.written) == 2
    assert "[SYNC_STATUS] degraded: some themes were not read (theme 48: ConnectError)" in capsys.readouterr().out


def test_the_weekly_tier_runs_and_records_it():
    cron = (BACKEND / "api" / "cron.py").read_text()
    weekly = cron.split('@router.post("/sync/weekly")', 1)[1].split('_record_tier_results("weekly"', 1)[0]
    assert '"scripts/scrape_eic_fund_portfolio.py", ["--apply"]' in weekly
    assert '"eic_fund_portfolio", "cordis_projects"' in cron


def test_it_imports_what_it_needs_when_run_as_the_cron_runs_it():
    """`python scripts/x.py` puts scripts/ on the path, not backend/: the first dry run died
    on `from scripts._db_url`."""
    import subprocess
    out = subprocess.run(
        [sys.executable, "-c", "import runpy, sys; sys.path[0] = 'scripts'; "
         "g = runpy.run_path('scripts/scrape_eic_fund_portfolio.py'); from scripts import _db_url"],
        cwd=BACKEND, capture_output=True, text=True, env={**__import__('os').environ, "PYTHONPATH": ""})
    assert out.returncode == 0, out.stderr[-500:]
