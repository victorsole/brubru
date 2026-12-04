"""The national transposition check (4 Dec 2026): asked for in any of the six languages,
it must reach its own template, and a plain question about a deadline must not."""
import pathlib

import pytest

from services.ai.context_builder import DOC_TYPE_TO_TEMPLATE, detect_drafting_intent

TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "knowledge_base" / "templates"


@pytest.mark.parametrize("question", [
    "Draft a transposition check on the Product Liability Directive for Spain",
    "Rédige une note de transposition de la directive NIS2 pour la France",
    "Schrijf een nota over de omzetting van de richtlijn productaansprakelijkheid",
    "Redacta una nota sobre la transposición de la directiva NIS2 en España",
    "Redacta una nota de transposició de la directiva de responsabilitat per productes",
    "Scrivi una nota di recepimento della direttiva sui prodotti difettosi",
])
def test_asked_for_in_six_languages(question):
    intent = detect_drafting_intent(question)
    assert intent.is_drafting_query
    assert intent.document_type == "transposition_check"


def test_a_question_about_a_deadline_is_not_a_drafting_request():
    assert not detect_drafting_intent("What is the transposition deadline of NIS2?").is_drafting_query


def test_every_template_named_in_the_map_exists():
    missing = [n for names in DOC_TYPE_TO_TEMPLATE.values() for n in names if not (TEMPLATES / f"{n}.md").exists()]
    assert not missing
