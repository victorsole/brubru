"""The agenda links job: run as the cron runs it, against a fake feed and database."""
import runpy
from pathlib import Path

import pytest

import core.database
from services.api_clients import commissioner_agenda_client as agenda

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_commission_calendar_urls_all.py"
ITEM = ("<item><title>2026-12-22 - College meeting</title><link>https://x/1</link>"
        f"<category domain='{agenda.LEADER_AUTHORITY_BASE}COM_A'>a</category></item>")


def _run(monkeypatch, feed, broken_db=False):
    client = agenda.CommissionerAgendaClient()
    asked, written = [], []

    async def get(url):
        asked.append(url)
        return feed

    class _Db:
        def execute(self, stmt, rows):
            if broken_db:
                raise RuntimeError("write refused")
            written.extend(rows)

        def commit(self):
            pass

        rollback = close = commit

    monkeypatch.setattr(client, "_get", get)
    monkeypatch.setattr(agenda, "get_commissioner_agenda_client", lambda: client)
    monkeypatch.setattr(core.database, "SessionLocal", _Db)
    with pytest.raises(SystemExit) as stop:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert asked == [agenda.RSS_FEED_URL]              # one read a run
    return stop.value.code, written


def test_the_feed_is_stored_and_the_run_exits_clean(monkeypatch):
    code, written = _run(monkeypatch, f"<rss><channel>{ITEM}</channel></rss>")
    assert code == 0 and [(r["leader_id"], r["detail_url"]) for r in written] == [("COM_A", "https://x/1")]


@pytest.mark.parametrize("feed", [None, "<rss><channel></channel></rss>", "<html>no"])
def test_nothing_stored_is_a_failed_run(monkeypatch, capsys, feed):
    assert _run(monkeypatch, feed) == (1, [])
    out = capsys.readouterr().out
    assert "[ERROR]" in out and ("did not answer" in out) == (feed is None)


def test_a_refused_write_is_a_failed_run(monkeypatch):
    assert _run(monkeypatch, f"<rss><channel>{ITEM}</channel></rss>", broken_db=True) == (1, [])
