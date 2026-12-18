"""A law link with a malformed CELEX is corrected from its text, or dropped.

18 Dec 2026: production answered two car questions with `CELEX:322023R0851` behind
"Regulation (EU) 2023/851". The sanitiser skipped any CELEX it could not parse.
"""
import pytest

from services.ai_service import AIService

URL = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:"


@pytest.fixture(scope="module")
def service():
    return AIService.__new__(AIService)


@pytest.mark.parametrize("label,bad,good", [
    ("Regulation (EU) 2023/851", "322023R0851", "32023R0851"),
    ("Reglamento (UE) 2023/851", "322023R0851", "32023R0851"),
    ("Directive (EU) 2015/2366", "322015L2366", "32015L2366"),
    ("Règlement (UE) 2023/851", "322023R0851", "32023R0851"),
    ("Verordening (EU) 2023/851", "322023R0851", "32023R0851"),
    ("Reglament (UE) 2023/851", "322023R0851", "32023R0851"),
    ("Regolamento (UE) 2023/851", "322023R0851", "32023R0851"),
    ("Directiva (UE) 2015/2366", "322015L2366", "32015L2366"),
    ("Reglamento de Ejecución (UE) 2026/2819", "322026R2819", "32026R2819"),
])
def test_corrected_from_the_text(service, label, bad, good):
    assert service._sanitise_celex_links(f"[{label}]({URL}{bad})") == f"[{label}]({URL}{good})"


def test_dropped_when_the_text_names_no_act(service):
    assert service._sanitise_celex_links(f"see [the car rules]({URL}322023R0851) now") == "see the car rules now"


@pytest.mark.parametrize("label,celex", [
    ("Regulation (EU) 2023/851", "32023R0851"),
    ("the Treaty", "12012E/TXT"),
    ("Article 114 TFEU", "12016E114"),
    ("the judgment", "62019CJ0311"),
    ("COM(2025) 995", "52025PC0995"),
    ("the recommendation", "32012H0621(01)"),
    ("consolidated text", "02016R0679-20160504"),
])
def test_right_links_are_untouched(service, label, celex):
    text = f"[{label}]({URL}{celex})"
    assert service._sanitise_celex_links(text) == text
