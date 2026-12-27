"""The weekly cron runs the command line: it must ask for two reads."""
from __future__ import annotations

from datetime import date

import pytest

from scripts import sync_general_publications as genpub
from scripts import sync_register_documents_cellar as register
from scripts import sync_secondary_acts_cellar as acts


@pytest.mark.parametrize("sync", [register, acts, genpub], ids=["register", "secondary_acts", "general_publications"])
def test_the_command_line_reads_twice(sync, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(sync, "run", lambda factory, **kw: seen.update(kw) or 0)

    sync.main(["--reconcile"])
    assert (seen["passes"], seen["reconcile"], seen["start"]) == (2, True, sync.RECONCILE_FROM)
    sync.main(["--from", "2026-03-01"])
    assert (seen["passes"], seen["reconcile"], seen["start"]) == (2, False, date(2026, 3, 1))
    sync.main([])
    assert (seen["passes"], seen["reconcile"]) == (1, False)
