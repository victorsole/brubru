"""The pre-2019 clean-up (Victor, 8 Dec 2026) removes only rows that are no longer live, and only after exporting them."""
from __future__ import annotations

import importlib.util
import pathlib
import sys

_BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND))
sys.path.insert(0, str(_BACKEND / "scripts"))

from services.retention import DATED_ITEM_TYPES, RULES  # noqa: E402


def _rule(table):
    return next(r for r in RULES if r.table == table)


def test_tables_whose_old_rows_are_still_live_have_no_rule():
    tables = {r.table for r in RULES}
    for kept in ("eu_laws", "eu_geographical_indications", "gi_details", "eu_transparency_register",
                 "secondary_acts", "open_data_datasets", "eu_jrc_datasets", "fts_commitments", "users"):
        assert kept not in tables


def test_children_go_before_their_parents():
    order = [r.table for r in RULES]
    for child, parent in (("infringement_decisions", "infringement_cases"),
                          ("ft_funded_projects_translations", "ft_funded_projects"),
                          ("economy_items_translations", "economy_items"),
                          ("procurement_documents", "economy_items"),
                          ("consultation_documents", "public_consultations"),
                          ("consultation_status_history", "public_consultations")):
        assert order.index(child) < order.index(parent)


def test_the_live_exceptions_are_in_the_rules():
    assert "active_case IS FALSE" in _rule("infringement_cases").where
    assert "end_date <" in _rule("ft_funded_projects").where and "start_date" not in _rule("ft_funded_projects").where
    assert "in_force IS FALSE" in _rule("eu_trade_agreements").where
    assert "in_force IS FALSE" in _rule("eu_trade_defence_measures").where
    cons = _rule("public_consultations").where
    assert "status = 'closed'" in cons and "user_consultation_tracks" in cons and "user_consultation_inputs" in cons
    items = _rule("economy_items").where
    assert "deadline" in items and "fts_commitments" in items


def test_registers_inside_economy_items_are_never_dated_items():
    for register in ("credit_institution", "medicine", "trademark", "geographical_indication", "financial_sanction",
                     "sanctions_regime", "svhc_substance", "orphan_designation", "state_aid_case", "project", "law"):
        assert register not in DATED_ITEM_TYPES


def test_a_placeholder_date_counts_as_undated():
    for table in ("economy_items", "eu_cor_opinions", "eu_eesc_opinions"):
        assert "1950-01-01" in _rule(table).where


def test_every_rule_is_bounded_by_the_floor_and_touches_one_table():
    for r in RULES:
        floor = "2024-01-01" if r.table == "eu_comitology_documents" else "2019-01-01"
        assert floor in r.where and ";" not in r.where and r.pk == "id"


def test_a_run_without_an_export_deletes_small_numbers_only():
    spec = importlib.util.spec_from_file_location("purge_before_2019", _BACKEND / "scripts" / "purge_before_2019.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.refused(5001, 5000) is True and mod.refused(5000, 5000) is False and mod.refused(10**6, None) is False
    try:
        mod.main(["--apply"])
    except SystemExit as e:
        assert e.code == 2          # --apply alone is refused before any connection
    else:
        raise AssertionError("--apply without --export or --max-rows must be refused")
    assert list(mod.chunks(list(range(1201)), 500))[-1] == list(range(1000, 1201))
