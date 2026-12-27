"""LegisSum from Cellar: main() against fake SPARQL rows, pages and a fake store."""
from datetime import datetime, timezone

import requests

import scripts.sync_legissum_cellar as job

OLD = datetime(2026, 5, 25, tzinfo=timezone.utc)


class _Conn:
    def close(self):
        pass


def _held(slug, title, celex=None, fetched=OLD, number=None):
    return {"slug": slug, "title": title, "celex": celex, "fetched": fetched, "legissum_id": number}


HELD = [_held("imi", "The IMI system"),
        _held("schengen", "Schengen", celex="42000A0922(02)"),
        _held("same-1", "Twin title"), _held("same-2", "Twin title"),
        _held("gone", "Not in Cellar", celex="31999L0001")]


def _run(monkeypatch, argv=("--apply",), migrated=True, floor=3, unread=()):
    works = [("1", "The IMI system", "0", "2026-12-17T13:00:00+01:00"),
             ("1b", "The IMI system", "1", "2016-01-01T00:00:00+01:00"),     # obsolete namesake
             ("2", "Schengen", "0", "2016-01-01T00:00:00+01:00"),
             ("3", "Twin title", "0", "2026-12-01T00:00:00+01:00"),
             ("4", "EU-Mercosur agreement", "0", "2026-10-22T00:00:00+01:00"),
             ("5", "An archived summary", "1", "2016-01-01T00:00:00+01:00"),
             ("european_semester", "European semester", None, None)]

    def select(query):
        if "expression_title" in query:
            return [{k: v for k, v in zip(("id", "title", "obsolete", "modified"), w) if v is not None}
                    for w in works]
        if "manifestation_type" in query:
            return [{"id": w[0], "type": t, "item": f"http://x/{w[0]}/{t}"} for w in works for t in ("xhtml", "xhtml5")]
        return [{"id": "1", "celex": "32012R1024"}, {"id": "2", "celex": "42000A0922(01)"},
                {"id": "2", "celex": "42000A0922(02)"}, {"id": "4", "celex": "22026A01"}]

    stored = {"links": [], "texts": []}

    def read_text(url):
        if url in unread or "*" in unread:
            raise requests.ConnectionError("down")
        return "words " * 60, f"<p>{url}</p>"

    monkeypatch.setattr(job, "FLOOR", floor)
    monkeypatch.setattr(job, "select", select)
    monkeypatch.setattr(job, "read_text", read_text)
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    monkeypatch.setattr(job.rw, "connect", lambda: _Conn())
    monkeypatch.setattr(job, "read_held", lambda c: ([dict(h) for h in HELD], migrated))
    monkeypatch.setattr(job, "store", lambda links, texts: (stored["links"].extend(links),
                                                            stored["texts"].extend(texts)))
    return job.main(list(argv)), stored


def test_held_rows_get_their_number_and_act_and_current_summaries_are_added(monkeypatch):
    rc, stored = _run(monkeypatch)
    assert rc == 0
    assert sorted(stored["links"]) == [("imi", "1", "32012R1024"), ("schengen", "2", "42000A0922(02)")]
    by = {t["number"]: t for t in stored["texts"]}
    assert sorted(by) == ["1", "4"]                  # 4 is new, 1 changed after it was fetched
    assert by["4"]["new"] and by["4"]["celex"] == "22026A01" and not by["1"]["new"]
    assert by["1"]["html"] == "<p>http://x/1/xhtml5</p>"


def test_a_short_listing_an_unapplied_migration_and_a_dry_run_write_nothing(monkeypatch):
    empty = {"links": [], "texts": []}
    assert _run(monkeypatch, floor=50) == (1, empty)
    assert _run(monkeypatch, migrated=False) == (1, empty)
    assert _run(monkeypatch, argv=()) == (0, empty)


def test_unread_texts_are_degraded_and_none_read_fails(monkeypatch, capsys):
    rc, stored = _run(monkeypatch, unread=("http://x/4/xhtml5",))
    assert rc == 0 and [t["number"] for t in stored["texts"]] == ["1"]
    assert "[SYNC_STATUS] degraded: 1 texts unread" in capsys.readouterr().out
    rc, stored = _run(monkeypatch, unread=("*",))
    assert rc == 1 and not stored["texts"]
