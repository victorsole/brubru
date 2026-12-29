"""B224 readers: an INI, INL or RSP has no trilogue, no transposition and nothing to comply with."""
from types import SimpleNamespace

import pytest

from scripts.export_training_data import _is_outcome_of
from services.impact.personalised_impact import compose_impact_for_carriage


def impact(ref, status):
    user = SimpleNamespace(policy_interests_list=[], sectors=None, role_title=None, organization=None)
    carriage = SimpleNamespace(oeil_procedure_ref=ref, current_status=status, title="A file",
                               lead_committee="JURI", policy_areas=[], days_in_current_status=None, is_blocked=False)
    return compose_impact_for_carriage(user, carriage)


@pytest.mark.parametrize("kind", ["INI", "INL", "RSP"])
@pytest.mark.parametrize("status", ["tabled", "close_to_adoption", "completed", "adopted", "rejected"])
def test_parliaments_own_text_has_no_compliance_or_council_step(kind, status):
    block = impact(f"2026/0001({kind})", status)
    words = " ".join([block.what_to_watch, block.what_it_is]
                     + [a.label + a.path + a.rationale for a in block.actions_you_can_take])
    for wrong in ("transposition", "compliance", "Council", "eulawcomply", "Comply", "Official Journal"):
        assert wrong not in words, (wrong, words)


def test_its_own_next_step():
    close = impact("2026/0001(INI)", "close_to_adoption")
    assert "plenary vote" in close.what_to_watch
    assert "Follow the plenary vote" in [a.label for a in close.actions_you_can_take]
    adopted = impact("2026/0001(RSP)", "adopted")
    assert "not binding law" in adopted.what_it_is
    assert "Follow the plenary vote" not in [a.label for a in adopted.actions_you_can_take]


def test_a_legislative_file_keeps_its_steps():
    block = impact("2026/0001(COD)", "adopted")
    assert "transposition" in block.what_to_watch
    assert "/eulawcomply" in [a.path for a in block.actions_you_can_take]
    assert "not binding" not in block.what_it_is


def test_an_adopted_parliament_text_is_not_an_adopted_law_in_the_training_data():
    one = lambda ref, status: SimpleNamespace(oeil_procedure_ref=ref, current_status=status)
    assert not _is_outcome_of(one("2026/0001(INI)", "adopted"), None)
    assert not _is_outcome_of(one("2026/0001(RSP)", "adopted"), "COD")
    assert not _is_outcome_of(SimpleNamespace(procedure_ref="2026/0001(INL)", current_status="ADOPTED"), None)
    assert _is_outcome_of(one("2026/0001(INI)", "adopted"), "INI")
    assert _is_outcome_of(one("2026/0001(INI)", "withdrawn"), None)
    assert not _is_outcome_of(one("2026/0001(INI)", "rejected"), None)
    assert _is_outcome_of(one("2026/0001(COD)", "rejected"), None)
    assert _is_outcome_of(one("2026/0001(COD)", "adopted"), None)


@pytest.mark.parametrize("ref", ["2026/0001(COD)", "2026/0001(INI)"])
def test_a_rejected_file_has_nothing_to_follow_or_comply_with(ref):
    block = impact(ref, "rejected")
    assert "rejection" in block.what_to_watch
    assert not {"/eulawcomply", "/my-eu-bubble?tab=eu_calendar"} & {a.path for a in block.actions_you_can_take}
