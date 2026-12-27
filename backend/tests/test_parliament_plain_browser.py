"""A check is never passed: the first one ends the reading, and stored rows are kept."""
import pytest

from scripts import sync_mep_declarations_documents as decl
from services.scrapers import ep_mep_assistants as assistants
from services.scrapers import parliament_browser as pb

ROBOTS = "User-agent: 008\nCrawl-delay: 3\nDisallow: /\n\nUser-agent: *\nDisallow: /meps/*/pdf*\n"


def test_robots_rules_of_every_agent_are_applied():
    rules = pb.parse_robots(ROBOTS)
    assert pb.allowed(rules, "https://www.europarl.europa.eu/meps/en/1/X/declarations")
    assert not pb.allowed(rules, "https://www.europarl.europa.eu/meps/en/pdf")


def test_the_first_check_stops_the_member_pages(monkeypatch):
    asked = []

    def get_page(url):
        asked.append(url)
        raise pb.Walled("202")

    monkeypatch.setattr(pb, "get_page", get_page)
    items, read, walled = decl.read_member_pages([("1", "A", "u1"), ("2", "B", "u2")])
    assert asked == ["u1"] and items == [] and read == 0 and walled == "202"


def test_financial_pdfs_are_read_from_a_page(monkeypatch):
    monkeypatch.setattr(pb, "get_page", lambda url: (
        '<a class="x" href="/erpl-app-public/mep-documents/DPI/10/ab-1_172.pdf"><span>Original declaration'
        ' - 16-07-2024</span></a>'))
    items, read, walled = decl.read_member_pages(
        [("1", "A", "https://www.europarl.europa.eu/meps/en/1/A/declarations")])
    assert read == 1 and walled is None
    assert items[0].public_url.startswith("https://www.europarl.europa.eu/erpl-app-public/")


def test_a_walled_assistants_run_asks_once_and_replaces_nothing(monkeypatch, capsys):
    asked = []

    class Session:
        headers = {}

        def get(self, url, **kw):
            class R:
                def json(_):
                    return {"data": [{"identifier": "1"}, {"identifier": "2"}]}
            return R()

    def get_page(url):
        asked.append(url)
        raise pb.Walled("202")

    monkeypatch.setattr(assistants.requests, "Session", Session)
    monkeypatch.setattr(assistants, "known", lambda *a: {})
    monkeypatch.setattr(pb, "get_page", get_page)
    assert assistants.ingest_mep_assistants() == []
    assert len(asked) == 1 and "[SYNC_STATUS] degraded" in capsys.readouterr().out
