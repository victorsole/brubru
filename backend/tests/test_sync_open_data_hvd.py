"""High-Value Datasets and catalogues: main() against a fake portal and store."""
from datetime import datetime, timezone

import requests

import scripts.sync_open_data_hvd as job


def _dataset(i, hvd=True):
    return {"id": f"d{i}", "title": {"en": f"Set {i}"}, "is_hvd": hvd, "catalog": {"id": "c1"},
            "modified": "2026-12-22T04:54:44"}


def _run(monkeypatch, argv=("--apply",), total=3, broken=None, pages=None, catalogues=1):
    pages = [[_dataset(1), _dataset(2)], [_dataset(3), _dataset(4, hvd=False)]] if pages is None else pages
    queue, stored = list(pages), []

    def get(url, params, **kw):
        path = url.rsplit("/", 1)[1]
        if broken and broken in (path, params.get("filters")):
            raise requests.ConnectionError("down")
        if params.get("filters") == "catalogue":
            result = {"count": catalogues, "results": [{"id": "c1", "title": {"en": "Estonian portal"}, "count": "8344",
                                               "country": {"label": "Estonia"}, "description": {"en": "About"}}]}
        else:
            result = {"count": total, "scrollId": "s", "results": queue.pop(0) if queue else []}
        return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: {"result": result}})()

    monkeypatch.setattr(job.requests, "get", get)
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    monkeypatch.setattr(job, "store", lambda table, key, cols, rows: (stored.append((table, rows)), len(rows))[1])
    return job.main(list(argv)), stored


def test_catalogues_get_their_real_name_and_every_page_of_datasets_is_stored(monkeypatch):
    rc, stored = _run(monkeypatch)
    assert rc == 0
    catalogue = stored[0][1][0]
    assert (catalogue["title"], catalogue["country"], catalogue["dataset_count"]) == ("Estonian portal", "Estonia", 8344)
    assert [r["dataset_id"] for table, rows in stored[1:] for r in rows] == ["d1", "d2", "d3"]


def test_a_dry_run_and_the_wrong_day_write_nothing(monkeypatch):
    assert _run(monkeypatch, argv=()) == (0, [])
    other = str((datetime.now(timezone.utc).weekday() + 1) % 7)
    assert _run(monkeypatch, argv=("--apply", "--on-weekday", other)) == (0, [])


def test_a_short_walk_is_degraded_and_an_unanswered_one_fails(monkeypatch, capsys):
    rc, _ = _run(monkeypatch, total=50)
    assert rc == 0 and "[SYNC_STATUS] degraded: 3 of 50" in capsys.readouterr().out
    assert _run(monkeypatch, broken="scroll")[0] == 1
    assert _run(monkeypatch, broken="catalogue") == (1, [])
    assert _run(monkeypatch, pages=[])[0] == 1
    assert _run(monkeypatch, catalogues=216) == (1, [])          # one of 216 listed
