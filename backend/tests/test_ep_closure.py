"""EP's planned holiday closure skips the jobs that only read the closed host (30 Dec 2026)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.sync import ep_closure  # noqa: E402

CLOSURE_PAGE = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Planned holiday closure - European '
    'Parliament</title><style>body{color:#333}</style></head><body><h1>Planned holiday closure</h1><p>This '
    'service is unavailable during the end-of-year holidays.</p><p>It will be available again from 4 January '
    '2027.</p><p>Thank you for your patience.</p></body></html>'
)


def test_the_closure_page_says_when_it_reopens():
    why = ep_closure.reading(503, CLOSURE_PAGE, "data.europarl.europa.eu")
    assert why and "4 January 2027" in why and "data.europarl.europa.eu" in why


def test_only_the_closure_page_is_a_closure():
    assert ep_closure.reading(503, "<html>Service Temporarily Unavailable</html>", "h") is None
    assert ep_closure.reading(403, CLOSURE_PAGE, "h") is None
    assert ep_closure.reading(200, CLOSURE_PAGE, "h") is None


def test_a_closure_page_without_a_date_still_counts():
    page = CLOSURE_PAGE.replace("It will be available again from 4 January 2027.", "")
    assert "no reopening date" in ep_closure.reading(503, page, "h")


def test_jobs_outside_the_list_are_never_asked(monkeypatch):
    monkeypatch.setattr(ep_closure, "_ask", lambda url: (_ for _ in ()).throw(AssertionError("asked")))
    assert ep_closure.closed("oeil") is None
    assert ep_closure.closed("committee_work") is None


def test_the_answer_is_kept_a_few_minutes(monkeypatch):
    calls = []
    monkeypatch.setattr(ep_closure, "_cache", {})
    monkeypatch.setattr(ep_closure, "_ask", lambda url: calls.append(url) or "closed")
    assert ep_closure.closed("parl_questions") == "closed"
    assert ep_closure.closed("ep_opinions") == "closed"
    assert len(calls) == 1


def test_an_unreachable_host_is_not_a_closure(monkeypatch):
    import urllib.request

    def refuse(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    assert ep_closure._ask(ep_closure.OPEN_DATA) is None


def test_the_runner_skips_a_closed_job_and_says_why(monkeypatch):
    from api import cron

    monkeypatch.setattr(ep_closure, "closed", lambda key: "closed until 4 January 2027" if key == "parl_questions" else None)
    res = cron._run_script("parl_questions", "scripts/ingest_parl_questions.py", ["--help"], timeout=5)
    assert res == {"status": "skipped", "reason": "closed until 4 January 2027"}


def test_the_runner_still_runs_a_job_when_the_check_breaks(monkeypatch):
    from api import cron

    def broken(key):
        raise RuntimeError("boom")

    monkeypatch.setattr(ep_closure, "closed", broken)
    res = cron._run_script("parl_questions", "scripts/does_not_exist.py", [], timeout=5)
    assert res == {"status": "skipped", "reason": "script_not_found"}
    res = cron._run_script("parl_questions", "scripts/ingest_parl_questions.py", ["--help"], timeout=60)
    assert res["status"] != "skipped"


def test_every_listed_job_is_a_real_job():
    import re

    root = Path(__file__).resolve().parents[1]
    known = set(re.findall(r'SourceSpec\(\s*"([a-z0-9_]+)"', (root / "services/sync/source_registry.py").read_text()))
    known |= set(re.findall(r'_run_script_async\(\s*"([a-z0-9_]+)"', (root / "api/cron.py").read_text()))
    known |= set(re.findall(r'_run_script_async\(\s*"([a-z0-9_]+)"',
                            (root / "services/schedulers/amendment_sync_scheduler.py").read_text()))
    known |= set(re.findall(r'^\s+"([a-z0-9_]+)", "scripts/', (root / "api/cron.py").read_text(), re.M))
    assert set(ep_closure.SOURCES) <= known, set(ep_closure.SOURCES) - known
