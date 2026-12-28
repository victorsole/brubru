"""D12: a browser reader stops at a check, runs none of its script and asks for nothing more."""
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from services.scrapers import challenge_guard as g
from services.scrapers.economy_common import SourceBlocked

BACKEND = Path(__file__).resolve().parents[1]
BROWSER_READERS = [f"services/scrapers/economy_{n}.py" for n in (
    "cepol cert_eu eas eca eeas eugovtech euipo eurofound europol ihi interoperable ombudsman rail satcen srb"
).split()] + ["services/scrapers/tail_event_dates.py"]


class Page:
    def __init__(self, status=200, html="<html><title>News</title></html>", headers=None, url=None):
        self.answer = SimpleNamespace(status=status, headers=headers or {})
        self.html, self.final, self.asked, self.context = html, url, [], SimpleNamespace()
        self.url = ""

    async def goto(self, url, **kw):
        self.asked.append(url)
        self.url = self.final or url
        return self.answer

    async def content(self):
        return self.html


@pytest.mark.parametrize("page", [
    Page(status=202), Page(status=403), Page(headers={"x-amzn-waf-action": "challenge"}),
    Page(url="https://x.europa.eu/challenge?return=%2Fen"), Page(html="<title>Just a moment...</title>"),
    Page(html="<title>FRA - Verification Required</title>")])
def test_a_wall_stops_the_browser_session_and_marks_the_run(page, capsys):
    with pytest.raises(SourceBlocked):
        asyncio.run(g.goto_or_stop(page, "https://x.europa.eu/en/a"))
    with pytest.raises(SourceBlocked):
        asyncio.run(g.goto_or_stop(page, "https://x.europa.eu/en/b"))
    assert page.asked == ["https://x.europa.eu/en/a"]
    assert "[SYNC_STATUS] degraded: browser read stopped at a wall" in capsys.readouterr().out


def test_a_page_with_no_check_is_read(capsys):
    assert asyncio.run(g.goto_or_stop(Page(), "https://x.europa.eu/en/a")).status == 200
    assert capsys.readouterr().out == ""


def test_the_sync_form_stops_too():
    class Sync(Page):
        def goto(self, url, **kw):
            self.url = url
            return self.answer

        def content(self):
            return self.html
    with pytest.raises(SourceBlocked):
        g.goto_or_stop_sync(Sync(status=403), "https://x.europa.eu/en/a")


@pytest.mark.parametrize("url,aborted", [
    ("https://abc.token.awswaf.com/x/challenge.js", True),
    ("https://fra.europa.eu/.within.website/x/cmd/anubis/static/js/main.mjs", True),
    ("https://challenges.cloudflare.com/turnstile/v0/api.js", True),
    ("https://x.eu/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1", True),
    ("https://x.eu/cdn-cgi/challenge-platform/scripts/jsd/main.js", False),
    ("https://www.eeas.europa.eu/themes/eeas/js/main.js", False)])
def test_only_challenge_scripts_are_aborted(url, aborted):
    assert bool(g.CHALLENGE_SCRIPTS.search(url)) is aborted


@pytest.mark.parametrize("path", BROWSER_READERS)
def test_every_agency_browser_reader_is_guarded(path):
    src = (BACKEND / path).read_text()
    assert not re.search(r"\b(page|pg)\.goto\(", src)
    assert len(re.findall(r"= (?:await )?b\.new_context\(", src)) == len(re.findall(r"refuse_challenges(?:_sync)?\(ctx\)", src))


def test_the_shared_fetcher_is_told_to_refuse_by_the_agency_callers():
    for name in ("economy_edps", "economy_ecb", "economy_common"):
        src = (BACKEND / f"services/scrapers/{name}.py").read_text()
        assert all("refuse_challenges=True" in m for m in re.findall(r"WafBrowserFetcher\([^)]*\) as", src))
