"""High-Value Datasets and catalogues: main() against a fake portal and store."""
import asyncio
import json

import requests

import scripts.sync_open_data_hvd as job


def _dataset(i, hvd=True):
    return {"id": f"d{i}", "title": {"en": f"Set {i}"}, "is_hvd": hvd, "catalog": {"id": "c1"},
            "modified": "2026-12-22T04:54:44"}


def _run(monkeypatch, argv=("--apply",), total=None, broken=None, listing=None, catalogues=1, held=(),
         held_catalogues=("c1",), migrated=True, answers=None):
    """listing: {catalogue: its datasets, newest first}. Pages of 2, at most 4 rows from one query."""
    if listing is None:
        listing = {"a": [_dataset(1), _dataset(2), _dataset(3), _dataset(4, hvd=False)]}
    stored, marked = [], []

    def answer(body):
        return type("R", (), {"status_code": 200, "raise_for_status": lambda s: None, "json": lambda s: body})()

    def get(url, headers=None, timeout=None, params=None):
        path = url.rsplit("/", 1)[1]
        assert path != "scroll"                       # the portal serves that from its cache
        if "/datasets/" in url:
            said = (answers or {}).get(path, 404)
            return type("R", (), {"status_code": 404 if said == 404 else 200, "raise_for_status": lambda s: None,
                                  "json": lambda s: {"result": {"is_hvd": said == "hvd"}}})()
        if broken and broken in (params.get("filters"), params.get("sort")):
            raise requests.ConnectionError("down")
        if params.get("filters") == "catalogue":
            return answer({"result": {"count": catalogues, "results": [
                {"id": "c1", "title": {"en": "Estonian portal"}, "count": "8344",
                 "country": {"label": "Estonia"}, "description": {"en": "About"}}]}})
        if params["limit"] == 0:
            counts = [{"id": k, "count": len([d for d in v if d["is_hvd"]])} for k, v in listing.items()]
            return answer({"result": {"count": sum(c["count"] for c in counts) if total is None else total,
                                      "facets": [{"id": "catalog", "items": counts}], "results": []}})
        rows = [d for d in listing[json.loads(params["facets"])["catalog"][0]]]
        if params["sort"] in ("modified+asc, id+desc", "id+desc"):
            rows.reverse()
        start = params["page"] * params["limit"]
        return answer({"result": {"results": rows[start:start + params["limit"]] if start < job.WINDOW else []}})

    monkeypatch.setattr(job, "LIMIT", 2)
    monkeypatch.setattr(job, "WINDOW", 4)
    monkeypatch.setattr(job.requests, "get", get)
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    monkeypatch.setattr(job, "read_state", lambda: (migrated, set(held), set(held_catalogues)))
    monkeypatch.setattr(job, "store", lambda table, key, cols, rows: (stored.append((table, rows)), len(rows))[1])
    monkeypatch.setattr(job, "mark", lambda table, key, ids, assignment="removed_at = now()":
                        marked.extend((table, i, assignment) for i in ids))
    return job.main(list(argv)), stored, marked


def _ids(stored):
    return [r["dataset_id"] for table, rows in stored if table == "open_data_datasets" for r in rows]


HELD = [f"d{i}" for i in range(1, 4)] + [f"old{i}" for i in range(100)]


def test_catalogues_get_their_real_name_and_every_page_of_datasets_is_stored(monkeypatch):
    rc, stored, marked = _run(monkeypatch)
    assert rc == 0 and marked == []
    catalogue = stored[0][1][0]
    assert (catalogue["title"], catalogue["country"], catalogue["dataset_count"]) == ("Estonian portal", "Estonia", 8344)
    assert _ids(stored) == ["d1", "d2", "d3"]


def test_a_catalogue_past_the_window_is_read_from_both_ends(monkeypatch, capsys):
    rc, stored, _ = _run(monkeypatch, listing={"big": [_dataset(i) for i in range(1, 8)], "small": [_dataset(8)]})
    assert rc == 0 and sorted(_ids(stored)) == [f"d{i}" for i in range(1, 9)]       # each stored once
    assert "degraded" not in capsys.readouterr().out


def test_what_no_order_reaches_is_said(monkeypatch, capsys):
    rc, stored, marked = _run(monkeypatch, listing={"huge": [_dataset(i) for i in range(1, 12)]}, held=["x"])
    assert rc == 0 and len(_ids(stored)) == 8 and marked == []
    assert "8 of 11 High-Value Datasets read" in capsys.readouterr().out


def test_only_after_a_whole_listing_is_an_unlisted_one_looked_up_and_marked(monkeypatch, capsys):
    listed = [1, 2, 3, *range(5, 200)]
    listing = {f"c{n}": [_dataset(i) for i in listed[n:n + 4]] for n in range(0, len(listed), 4)}
    held = [f"d{i}" for i in listed] + ["gone", "demoted", "silent"]
    rc, _, marked = _run(monkeypatch, listing=listing, held=held, answers={"demoted": "not", "silent": "hvd"})
    assert rc == 0 and marked == [("open_data_datasets", "gone", "removed_at = now()"),
                                  ("open_data_datasets", "demoted", "is_hvd = false")]
    capsys.readouterr()
    rc, _, marked = _run(monkeypatch, listing=listing, total=len(listed) + 1, held=held)      # one short
    assert rc == 0 and marked == [] and f"{len(listed)} of {len(listed) + 1}" in capsys.readouterr().out


def test_more_than_five_in_a_hundred_missing_marks_nothing(monkeypatch, capsys):
    rc, _, marked = _run(monkeypatch, held=HELD, held_catalogues=("c1", "c2"))
    out = capsys.readouterr().out
    assert rc == 0 and marked == [] and "100 held datasets not listed" in out and "1 held catalogues" in out


def test_no_migration_or_a_dry_run_writes_nothing(monkeypatch, capsys):
    assert _run(monkeypatch, migrated=False) == (1, [], [])
    assert _run(monkeypatch, argv=()) == (0, [], [])
    assert "on page one" in capsys.readouterr().out            # one page, not the whole listing
    assert _run(monkeypatch, argv=("--walk",)) == (0, [], [])


def test_an_unanswered_portal_or_an_empty_one_fails(monkeypatch):
    assert _run(monkeypatch, broken="modified+desc, id+asc")[0] == 1
    assert _run(monkeypatch, broken="catalogue") == (1, [], [])
    assert _run(monkeypatch, listing={})[0] == 1
    assert _run(monkeypatch, catalogues=216) == (1, [], [])          # one of 216 listed


def test_it_has_one_weekly_slot_and_no_warm_one(monkeypatch):
    from api import cron
    from services.sync import source_registry

    assert "open_data_hvd" in cron._WEEKLY_TIER_RECORDED
    assert "sync_open_data_hvd" not in open(source_registry.__file__).read()
    ran = []

    async def script(name, path, args=None, timeout=600):
        ran.append((name, path, args))
        return {"status": "success"}

    monkeypatch.setattr(cron, "_run_script_async", script)
    monkeypatch.setattr(cron, "_run_async_service", lambda *a, **k: script("x", "x"))
    monkeypatch.setattr(cron, "_record_tier_results", lambda *a: None)
    monkeypatch.setattr(cron, "_verify_cron_secret", lambda a: None)
    asyncio.run(cron.cron_sync_weekly(authorization="x"))
    assert [r for r in ran if r[0] == "open_data_hvd"] == [("open_data_hvd", "scripts/sync_open_data_hvd.py", ["--apply"])]
