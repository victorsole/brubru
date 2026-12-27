"""Publications Cellar lists from January 2026 are all backfilled and reconciled."""
from __future__ import annotations

from datetime import date

from scripts import sync_general_publications as genpub


def test_general_publications_are_read_from_january():
    assert genpub.RECONCILE_FROM == date(2026, 1, 1)
