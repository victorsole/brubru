"""The radar's in-force check must say when its questions to Cellar failed.

4 December 2026: the client turns its own failure into in_force=False, so a run in which every
question failed printed "none" and read as a quiet week.
"""
import asyncio
import importlib.util
import pathlib
import sys

_B = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_B))
_spec = importlib.util.spec_from_file_location("lawdrop_radar", _B / "scripts" / "lawdrop_radar.py")
radar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(radar)

import services.api_clients.cellar_sparql_client as cellar  # noqa: E402


class _DB:
    def execute(self, *a, **k):
        return self

    def all(self):
        return []


def _client(answers):
    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def discover_by_date_range(self, *a, **k):
            return [{"celex": c, "title": "Regulation (EU) 2026/1 of the European Parliament and of the Council", "date": "2026-12-01"}
                    for c in answers]

        async def get_force_status(self, celex):
            return answers[celex]

    return Client


def test_failed_questions_are_counted(monkeypatch):
    monkeypatch.setattr(cellar, "CellarSPARQLClient", _client({
        "32026R2601": {"in_force": False, "date_in_force": None, "error": "TimeoutError: "},
        "32026R2602": {"in_force": True, "date_in_force": "2026-12-02"}}))
    rows = radar.check_in_force_now(_DB(), 15)
    assert rows[0]["error"] and "1 of 2" in rows[0]["title"] and "32026R2601" in rows[0]["title"]
    assert [r["celex"] for r in rows if not r.get("error") and not r.get("note")] == ["32026R2602"]


def test_a_clean_run_has_no_warning(monkeypatch):
    monkeypatch.setattr(cellar, "CellarSPARQLClient", _client({
        "32026R2601": {"in_force": False, "date_in_force": None}}))
    assert radar.check_in_force_now(_DB(), 15) == []


def test_the_client_marks_its_own_failure(monkeypatch):
    c = cellar.CellarSPARQLClient()

    async def boom(*a, **k):
        raise TimeoutError("no answer")

    monkeypatch.setattr(c, "_cached_select", boom)
    st = asyncio.run(c.get_force_status("32026R2601"))
    assert st["in_force"] is False and st["error"].startswith("TimeoutError")
