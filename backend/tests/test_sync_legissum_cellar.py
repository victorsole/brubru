"""LegisSum from Cellar: main() against fake SPARQL rows, pages and a fake store."""
from datetime import datetime, timezone

import requests

import scripts.sync_legissum_cellar as job

OLD = datetime(2026, 5, 25, tzinfo=timezone.utc)


class _Conn:
    def close(self):
        pass


def _held(slug, title, celex=None, fetched=OLD, number=None):
    return {"slug": slug, "title": title, "celex": celex, "fetched": fetched, "legissum_id": number,
            "text": "page", "acts": None}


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
                {"id": "2", "celex": "42000A0922(02)"}, {"id": "4", "celex": "32001L0086"},
                {"id": "4", "celex": "32001R2157"}]

    stored = {"links": [], "texts": []}

    def read_text(url):
        if url in unread or "*" in unread:
            raise requests.ConnectionError("down")
        return "words " * 60, (f"<p>{url}</p><section id='lseu-section-summary-of'><a href='http://data.europa.eu/"
                              "eli/reg/2001/2157/oj/eng'>the Statute</a></section>" if "/4/" in url else f"<p>{url}</p>")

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
    assert sorted(stored["links"]) == [
        ("imi", "1", "32012R1024", ["32012R1024"]),
        ("schengen", "2", "42000A0922(02)", ["42000A0922(01)", "42000A0922(02)"])]
    by = {t["number"]: t for t in stored["texts"]}
    assert sorted(by) == ["1", "4"]                  # 4 is new, 1 changed after it was fetched
    assert by["4"]["new"] and not by["1"]["new"]
    assert by["4"]["celex"] == "32001R2157" and by["4"]["acts"] == ["32001L0086", "32001R2157"]
    assert by["1"]["html"] == "<p>http://x/1/xhtml5</p>"


def test_the_main_act_is_the_one_the_summary_names_and_never_the_lowest_number():
    acts = ["32001L0086", "32001R2157"]
    assert job.main_act(acts, None) is None
    assert job.main_act(acts, None, "32001R2157") == "32001R2157"
    assert job.main_act(acts, "32001R2157") == "32001R2157"
    assert job.main_act(["32001L0086"], None) == "32001L0086"
    assert job.main_act(acts, "31999R0001") == "31999R0001"      # a held value is never blanked
    link = "<section id='lseu-section-summary-of'><a href='http://data.europa.eu/eli/{}/oj/eng'>x</a></section>"
    assert job.stated_act(link.format("dir/2001/86")) == "32001L0086"
    assert job.stated_act(link.format("reg_impl/2019/7")) == "32019R0007"
    assert job.stated_act("<a href='http://data.europa.eu/eli/reg/2001/1/oj'>not in the list</a>") is None


def test_page_clutter_around_the_same_summary_is_not_a_revision():
    summary = "The regulation lays down rules on the internal market information system.\nIt applies from 2013 to every Member State of the Union."
    assert job.same_text("Home  My EUR-Lex\n" + summary.upper() + "\nLast update: 2016\nTop", summary)
    assert not job.same_text("Home\nThe regulation lays down rules on something else entirely, long ago.", summary)


def test_a_row_cellar_answered_once_only_is_still_read(monkeypatch):
    answers = [[{"id": "1"}], [{"id": "1"}, {"id": "2"}]]
    monkeypatch.setattr(job, "select", lambda q: answers.pop(0))
    assert job.union("q") == [{"id": "1"}, {"id": "2"}]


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
