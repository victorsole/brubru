"""O321: a JRC dataset with a short id is a dataset (673 were dropped by a length filter)."""
import importlib.util
import io
import json
import sys
import urllib.request
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(_SCRIPTS))
spec = importlib.util.spec_from_file_location("jrc_backfill", _SCRIPTS / "backfill_eu_jrc_datasets.py")
job = importlib.util.module_from_spec(spec)
spec.loader.exec_module(job)

NS = "http://data.europa.eu/88u/dataset/"
GOOD = ["jrc-esdac-85", "jrc-10076-10001", "a3239d30-eb27-4903-97a1-4d543747cffd~~1", "yUUID-1"]


@pytest.mark.parametrize("name", GOOD)
def test_any_id_in_the_dataset_namespace_is_kept(name):
    assert job.dataset_id(NS + name) == name


@pytest.mark.parametrize("uri", [None, "", NS, NS + "a b", NS + "a/b", NS + "~x", NS + "x?y=1",
                                 "http://data.europa.eu/88u/catalogue/jrc", "http://example.org/88u/dataset/jrc-1"])
def test_what_is_not_a_dataset_is_left_out(uri):
    assert job.dataset_id(uri) is None


def test_the_dry_run_counts_what_it_would_add_and_writes_nothing(monkeypatch, capsys):
    listed = [NS + n for n in ["jrc-esdac-85", "jrc-10076-10001", "held-one", "held-one"]] + [NS]

    def urlopen(req, timeout=None):
        url = req.full_url
        body = listed if "/repo/" in url else {"result": {"title": {"en": "T"}}}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(job, "held_uuids", lambda: {"held-one"})
    monkeypatch.setattr(job, "ChunkedDb", lambda *a, **k: pytest.fail("a dry run opened a writer"))
    job.backfill_via_dpe(dry_run=True)
    out = capsys.readouterr().out
    assert "listed 3, held 1, would add 2; nothing written" in out and "left out" in out
