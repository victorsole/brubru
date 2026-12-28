"""A row a whole read missed (Cellar settled on a short answer) is caught by the weekly reconcile."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from services.scrapers import economy_cjeu as cjeu
from services.sync import cellar_union as cu
from tests.test_general_publications_sync_and_route import factory as gp_factory  # noqa: F401
from tests.test_register_documents_from_cellar import factory as register_factory  # noqa: F401
from tests.test_secondary_acts_cellar_check_and_sync_window import factory as acts_factory  # noqa: F401


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)


def _stale_first(marker: str, rows: list[dict], hidden: int = 3):
    """Answers `rows` for queries holding `marker`; the first `hidden` answers lack the last one."""
    seen = {}

    def ask(query: str) -> list[dict]:
        if marker not in query:
            return []
        seen[query] = seen.get(query, 0) + 1
        return rows[:-1] if seen[query] <= hidden else rows
    return ask


def test_register(register_factory, capsys):
    from models.commission_document import CommissionDocument
    from scripts import sync_register_documents_cellar as sync
    rows = [{"celex": f"52026DC000{n}", "date": "2026-11-10", "title": "A Communication"} for n in (7, 8)]

    def run(**kw):
        sync.run(register_factory, start=date(2026, 11, 1), end=date(2026, 11, 30), apply=True,
                 ask=_stale_first('"2026-11-01"', rows), **kw)
        with register_factory() as s:
            return {r.celex for r in s.query(CommissionDocument).all()}

    assert "52026DC0008" not in run()
    assert "[SYNC_STATUS]" not in capsys.readouterr().out
    assert "52026DC0008" in run(passes=2, reconcile=True)
    assert "[SYNC_STATUS] degraded: register reconcile found 1 " in capsys.readouterr().out


def test_general_publications(gp_factory, capsys):
    from models.general_publication import EuGeneralPublication
    from scripts import sync_general_publications as sync
    rows = [{"w": f"http://publications.europa.eu/resource/cellar/{n}", "d": "2026-11-02", "t": n, "l": "en"}
            for n in ("a", "b")]

    def run(**kw):
        sync.run(gp_factory, start=date(2026, 11, 1), end=date(2026, 11, 30), modified_since=None, apply=True,
                 ask=_stale_first('"2026-11-01"', rows), **kw)
        with gp_factory() as s:
            return {r.publication_id for r in s.query(EuGeneralPublication).all()}

    assert run() == {"a"}
    assert run(passes=2, reconcile=True) == {"a", "b"}
    assert "reconcile found 1 publication" in capsys.readouterr().out


def test_secondary_acts(acts_factory, capsys):
    from models.w4_entities import SecondaryAct
    from scripts import sync_secondary_acts_cellar as sync
    listed = [{"celex": f"32026D300{n}", "ref": f"C(2026)300{n}"} for n in (1, 2)]
    short = _stale_first('"2026-11-01"', listed)

    def ask(query):
        if "?published WHERE" in query:
            return [{"celex": r["celex"], "title": "Implementing Decision", "published": "2026-11-05"}
                    for r in listed]
        return short(query) if "SAMPLE(?ms)" in query else []

    sync.run(acts_factory, types=["implementing"], start=date(2026, 11, 1), end=date(2026, 11, 30),
             all_parents=False, apply=True, ask=ask, passes=2, reconcile=True)
    with acts_factory() as s:
        assert {r.celex for r in s.query(SecondaryAct).all()} >= {"32026D3001", "32026D3002"}
    assert "secondary acts reconcile found 2 " in capsys.readouterr().out


def test_cjeu_full_year_reads_twice():
    rows = [{"celex": f"62026CJ000{n}", "date": "2026-01-08", "title": "Judgment"} for n in (1, 2)]
    for full, expected in ((False, 1), (True, 2)):
        items = cjeu.ingest_cjeu_case_law(today=date(2026, 2, 5), full_year=full,
                                          ask=_stale_first('"2026-01-01"', rows))
        assert len(items) == expected


def test_cjeu_reconcile_reports_what_the_table_lacked(monkeypatch, capsys):
    from scripts import sync_economy as eco
    from services.scrapers.economy_common import Item

    class Db:
        def commit(self):
            pass
        cur = None

    items = [Item(body_code="cjeu", item_type="case_law", title=f"Judgment {n}", public_url=f"https://x/{n}")
             for n in (1, 2)]
    monkeypatch.setitem(eco.INGESTORS, ("cjeu", "case_law"), lambda **_: list(items))
    monkeypatch.setattr(eco, "_public_urls", lambda *a: [("https://x/1",)])
    monkeypatch.setattr(eco, "_unread_last_time", lambda db: [])
    for name in ("_repoint_by_reference", "_drop_references_held_elsewhere", "_record_feed_reads"):
        monkeypatch.setattr(eco, name, lambda *a: None)
    monkeypatch.setattr(eco, "execute_values", lambda cur, sql, chunk, **kw: [(True,)] * len(chunk))
    for full, said in ((False, False), (True, True)):
        eco._run_one(Db(), "cjeu", "case_law", fetch_bodies=False, legal_limit=1, full_year=full)
        assert ("reconcile found 1 document" in capsys.readouterr().out) is said
