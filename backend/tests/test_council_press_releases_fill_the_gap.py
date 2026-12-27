"""Releases older than the RSS feed are added from the news job's own copies, by week in the dry
run, with nothing written unless told (27 Dec 2026)."""
import pathlib
import sys
from datetime import date, datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import sync_council_press_releases as press  # noqa: E402

BASE = "https://www.consilium.europa.eu/en/press/press-releases/"
FEED = (f"<rss><channel><item><title>New release today</title><link>{BASE}2026/12/24/new-one/</link>"
        "<description>d</description></item></channel></rss>").encode()
NEWS = [{"source_url": BASE + "2026/10/20/older-release/", "title": "An older release", "summary": "s",
         "news_date": datetime(2026, 10, 20), "body": "x" * 600},
        {"source_url": BASE + "2026/10/20/older-release", "title": "An older release", "summary": "s",
         "news_date": datetime(2026, 10, 20), "body": None},
        {"source_url": BASE + "2026/10/16/held-already/", "title": "Held already", "summary": "s",
         "news_date": datetime(2026, 10, 16), "body": None}]


class _Result(list):
    def mappings(self): return self
    def all(self): return self
    def scalars(self): return self
    def fetchall(self): return self
    rowcount = 0


class _Engine:
    def __init__(self): self.since = None
    def connect(self): return self
    def begin(self): return self
    def __enter__(self): return self
    def __exit__(self, *a): return False

    def execute(self, statement, params=None):
        sql = str(statement)
        if "FROM eu_news_items\n     WHERE news_date" in sql:
            self.since = params["since"]
            return _Result(NEWS)
        if "external_id = ANY" in sql and "length(" not in sql:
            return _Result(["PR-20261016-held-already"])
        return _Result([])


def _run(monkeypatch, *args):
    engine, written = _Engine(), []
    monkeypatch.setattr(press.httpx, "get", lambda *a, **k: type(
        "R", (), {"content": FEED, "raise_for_status": lambda self: None})())
    monkeypatch.setattr(press, "_engine", lambda: engine)
    monkeypatch.setattr(press, "_persist", lambda conn, doc, source, body, extra=None: written.append((doc.external_id, body, extra)) or True)
    return press.main(list(args), today=date(2026, 12, 27)), engine, written


def test_the_dry_run_counts_the_gap_by_week(monkeypatch, capsys):
    code, engine, written = _run(monkeypatch, "--since", "2026-10-15")
    out = capsys.readouterr().out
    assert code == 0 and not written and engine.since == date(2026, 10, 15)
    assert "not in the corpus: 1" in out and "week of 2026-10-19: 1 (1 with full text)" in out


def test_apply_writes_the_feed_and_the_older_release_once(monkeypatch):
    code, engine, written = _run(monkeypatch, "--apply")
    assert code == 0 and engine.since == date(2026, 12, 13)
    assert [w[0] for w in written] == ["PR-20261224-new-one", "PR-20261020-older-release"]
    assert written[1][1] == "x" * 600
    assert [w[2] for w in written] == [None, {"text_source": "news_copy"}]   # only the news copy is marked
    assert "text_source" in press.COPY_ARTICLE


def test_the_route_shows_where_a_release_came_from():
    from types import SimpleNamespace

    from api.v1 import council_documents as route

    row = SimpleNamespace(id="1", category="press_release", title="t", summary="s", url="u", language="en",
                          published_date=datetime(2026, 10, 20), policy_areas=[], tags=[], html_content=None,
                          fetched_at=None, created_at=None, updated_at=None,
                          extra_metadata={"text_source": "news_copy"})
    assert route._pub_to_item(row).text_source == "news_copy"
    row.extra_metadata = None
    assert route._pub_to_item(row).text_source is None
