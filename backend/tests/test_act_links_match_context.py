"""A link to an adopted act agrees with the documents the model was given (4 December 2026).

Production turned the proposal COM(2026) 1150 into "Regulation (EU) 2026/1150" (a feed
additive) and Directive (EU) 2024/2853 into "Regulation (EU) 2024/2853" (no such act).
"""
import pytest

from services.ai_service import AIService

B = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:"


@pytest.fixture(scope="module")
def svc():
    return AIService.__new__(AIService)


def test_a_proposal_is_not_an_adopted_regulation(svc):
    ctx = "Proposal for a Regulation, COM(2026) 1150, procedure 2026/0374(COD). Regulation (EU) 2017/1938"
    out = svc._match_act_links_to_context(f"referentie [Regulation (EU) 2026/1150]({B}32026R1150) (x)", ctx)
    assert out == f"referentie [COM(2026) 1150]({B}52026PC1150) (x)"


@pytest.mark.parametrize("label,want", [
    ("Regulation (EU) 2024/2853", "Directive (EU) 2024/2853"),
    ("**Regulation (EU) 2024/2853**", "**Directive (EU) 2024/2853**"),
    ("Verordening (EU) 2024/2853", "Richtlijn (EU) 2024/2853"),
    ("Regolamento (UE) 2024/2853", "Direttiva (UE) 2024/2853"),
    ("règlement (UE) 2024/2853", "directive (UE) 2024/2853"),
    ("Reglament (UE) 2024/2853", "Directiva (UE) 2024/2853"),
    ("Product Liability", "Product Liability"),
])
def test_the_kind_of_act_comes_from_the_context(svc, label, want):
    for ctx in ("CELEX 32024L2853", "the new Directive (EU) 2024/2853 applies", "Directiva (UE) 2024/2853"):
        assert svc._match_act_links_to_context(f"[{label}]({B}32024R2853)", ctx) == f"[{want}]({B}32024L2853)"


def test_a_decision_named_as_a_regulation(svc):
    assert svc._match_act_links_to_context(f"[Reglament (UE) 2026/2599]({B}32026R2599)", "32026D2599") \
        == f"[Decisió (UE) 2026/2599]({B}32026D2599)"


@pytest.mark.parametrize("ctx", [
    "", "nothing about it", "Regulation (EU) 2026/1150 and COM(2026) 1150",
    "32026R1150", "feed additive 2026/1150; COM(2026) 1150", "32026R1150 32026L1150",
    "Commission Implementing Regulation (EU) 2026/1150",
])
def test_anything_the_context_does_not_settle_is_left_alone(svc, ctx):
    t = f"See [Regulation (EU) 2026/1150]({B}32026R1150)."
    assert svc._match_act_links_to_context(t, ctx) == t


def test_similar_numbers_do_not_count(svc):
    t = f"[Regulation (EU) 2026/115]({B}32026R0115)"
    for ctx in ("COM(2026) 1150", "52026PC1150", "32026L1150", "Directive (EU) 2026/1150", "2026/0115(COD) COM(2025) 115"):
        assert svc._match_act_links_to_context(t, ctx) == t


def test_a_procedure_number_is_not_an_act_number(svc):
    # 2026/0374(COD) does not say that an act 2026/374 exists, so COM(2026) 374 may win.
    assert svc._match_act_links_to_context(f"[Regulation (EU) 2026/374]({B}32026R0374)", "2026/0374(COD), COM(2026) 374") \
        == f"[COM(2026) 374]({B}52026PC0374)"


def test_a_proposal_number_inside_an_acts_name(svc):
    t = f"CELEX: [Regulation (EU) 52026PC0965]({B}52026PC0965)"
    assert svc._match_act_links_to_context(t, "COM(2026) 965") == f"CELEX: [COM(2026) 965]({B}52026PC0965)"


def test_a_label_that_names_the_file_keeps_its_words(svc):
    assert svc._match_act_links_to_context(f"[Quantum Act]({B}32026R0965)", "Quantum Act, COM(2026) 965") \
        == f"[Quantum Act]({B}52026PC0965)"


def test_the_streamed_answer_goes_through_it(svc):
    import inspect
    body = inspect.getsource(AIService._post_process_text)
    assert body.index("_linkify_references(") < body.index("_match_act_links_to_context(")


def test_end_to_end_through_the_post_processing(svc):
    s = AIService.__new__(AIService)
    out = s._post_process_text(
        f"The [Regulation (EU) 2024/2853]({B}32024R2853) covers software. Regulation (EU) 2024/2853 is new.",
        citations=[], context_str="Directive (EU) 2024/2853, CELEX 32024L2853", user_query="From which date?")
    assert "32024R2853" not in out and "Regulation (EU) 2024/2853" not in out and out.count("32024L2853") == 2


def test_words_that_name_another_number_are_left_alone(svc):
    t = f"[Directive 2014/25/EU]({B}32025L2014)"
    assert svc._match_act_links_to_context(t, "Regulation (EU) 2025/2014") == t


@pytest.mark.parametrize("label", ["Council Implementing Regulation (EU) 2026/1051",
                                   "Reglamento de Ejecución (UE) 2026/1051", "Règlement délégué (UE) 2026/1051"])
def test_an_implementing_or_delegated_act_is_never_a_proposal(svc, label):
    t = f"[{label}]({B}32026R1051)"
    assert svc._match_act_links_to_context(t, "COM(2026) 1051") == t


@pytest.mark.parametrize("label,wrong,right", [
    ("Directive 85/374/EEC", "33924L2853", "31985L0374"),
    ("Council Directive 85/374/EEC", "32024L2853", "31985L0374"),
    ("Directiva 85/374/CEE", "31985L0375", "31985L0374"),
    ("Richtlijn 85/374/EEG", "33924L2853", "31985L0374"),
    ("Directive 95/46/EC", "32046L0095", "31995L0046"),
    ("Decisión 98/500/CE", "32098D0500", "31998D0500"),
])
def test_an_act_with_a_two_digit_year_gets_its_own_address(svc, label, wrong, right):
    assert svc._sanitise_celex_links(f"[{label}]({B}{wrong})") == f"[{label}]({B}{right})"
    ok = f"[{label}]({B}{right})"
    assert svc._sanitise_celex_links(ok) == ok


@pytest.mark.parametrize("text", [
    f"[Regulation (EEC) No 2658/87]({B}31987R2658)", f"[Directive 2014/24/EU]({B}32014L0024)",
    f"[Directive 2000/60/EC]({B}32000L0060)", f"[Regulation (EEC) No 4064/89]({B}31989R4064)",
    f"[Directive 85/374/EEC]({B}31985L0374)", f"[Directive 2014/65/EU (MiFID II)]({B}32014L0065)",
    f"[Regulation (EU) 2019/98]({B}32019R0098)", f"[Directive 2009/72/EC]({B}32009L0072)",
    f"[Regulation (EC) No 1999/85]({B}31985R1999)", f"[Regulation (EU) No 10/2010]({B}32010R0010)",
])
def test_right_addresses_of_older_acts_are_left_alone(svc, text):
    assert svc._sanitise_celex_links(text) == text


@pytest.mark.parametrize("label,wrong,right", [
    ("Directive 2014/24/EU", "32024L2014", "32014L0024"),
    ("Directive 2014/65/EU (MiFID II)", "31965L2014", "32014L0065"),
    ("Directive 2000/60/EC", "31960L2000", "32000L0060"),
    ("Regulation (EU) 2019/98", "31998R2019", "32019R0098"),
])
def test_a_transposed_address_is_put_right(svc, label, wrong, right):
    assert svc._sanitise_celex_links(f"[{label}]({B}{wrong})") == f"[{label}]({B}{right})"
