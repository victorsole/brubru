"""EU agreements from Cellar: main() against fake SPARQL rows, files and a fake store."""
from datetime import date

import requests

import scripts.sync_treaties as job


class _Conn:
    def close(self):
        pass


def _run(monkeypatch, argv=("--apply",), floor=2, held=None, unread=()):
    works = [{"celex": "22026A01", "title": "New  agreement", "date": "2026-10-22"},
             {"celex": "22013A02", "title": "Old agreement", "date": "2013-06-27"},
             {"celex": "21998A03", "title": "Held with text", "date": "1998-01-01"}]
    items = [{"celex": w["celex"], "type": t, "item": f"http://x/{w['celex']}/{t}"}
             for w in works for t in ("fmx4", "xhtml", "html")]

    def select(query):
        return items if "manifestation_type" in query else works

    stored = {"rows": [], "texts": []}
    order = []

    def read_text(url):
        order.append(url)
        if url in unread or "*" in unread:
            raise requests.ConnectionError("down")
        return "words " * 60, "<p>x</p>"

    monkeypatch.setattr(job, "FLOOR", floor)
    monkeypatch.setattr(job, "select", select)
    monkeypatch.setattr(job, "read_text", read_text)
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    monkeypatch.setattr(job.rw, "connect", lambda: _Conn())
    monkeypatch.setattr(job, "read_held", lambda c: dict(held or {"21998A03": True}))
    monkeypatch.setattr(job, "store", lambda rows, texts: (stored["rows"].extend(rows), stored["texts"].extend(texts)))
    return job.main(list(argv)), stored, order


def test_missing_agreements_are_added_and_texts_read_newest_first(monkeypatch):
    rc, stored, order = _run(monkeypatch)
    assert rc == 0 and [r["celex"] for r in stored["rows"]] == ["22013A02", "22026A01"]
    row = stored["rows"][1]
    assert row["item_key"] == "treaty_agreement:22026A01" and row["date"] == date(2026, 10, 22)
    assert row["url"].endswith("uri=CELEX:22026A01") and row["body"] == "New agreement. CELEX 22026A01. Dated 2026-10-22."
    assert order == ["http://x/22026A01/xhtml", "http://x/22013A02/xhtml"]
    assert [t[0] for t in stored["texts"]] == ["22026A01", "22013A02"]


def test_a_short_listing_and_a_dry_run_write_nothing(monkeypatch):
    empty = {"rows": [], "texts": []}
    assert _run(monkeypatch, floor=50)[:2] == (1, empty)
    assert _run(monkeypatch, argv=())[:2] == (0, empty)


def test_unread_texts_are_degraded_and_none_read_fails(monkeypatch, capsys):
    rc, stored, _ = _run(monkeypatch, unread=("http://x/22026A01/xhtml",))
    assert rc == 0 and [t[0] for t in stored["texts"]] == ["22013A02"]
    assert "[SYNC_STATUS] degraded: 1 texts unread" in capsys.readouterr().out
    rc, stored, _ = _run(monkeypatch, unread=("*",))
    assert rc == 1 and not stored["texts"]


def test_only_agreements_are_asked_for_not_the_acts_of_parliamentary_bodies():
    for query in job.QUERIES.values():
        assert '"^2[0-9]{4}A"' in query and "[AP]" not in query
