"""A Catalan law page never again goes out under the number of another kind of act (bug B181)."""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

from batch_catalan_translate import celex_type_conflict, detect_doc_type, import_to_db  # noqa: E402
from fix_catalan_law_letters import correct_page, correct_text, read_list  # noqa: E402

PAGE = 'CELEX: {0} | <a href="https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{0}" target="_blank">x</a>'


@pytest.mark.parametrize("title,kind", [
    ("Decisió de la Comissió de 5 de juny de 2008", "decision"),
    ("DECISIÓ D'EXECUCIÓ DEL CONSELL (UE) 2026/1454 sobre el Reglament (CE) núm. 810/2009", "decision"),
    ("DIRECTIVA (UE) 2026/1472 per la qual es modifica la Decisió 2005/51/CE", "directive"),
    ("Recomanació de la Comissió de 12 de maig de 2009", "recommendation"),
    ("Reglament d'execució (UE) 2020/776 de la Comissió", "implementing"),
    ("Reglament Delegat (UE) 2019/876", "delegated"),
    ("Reglament (UE) 2016/679 pel qual es deroga la Directiva 95/46/CE", "regulation"),
    ("ANNEX II", "regulation"),
])
def test_the_first_act_named_gives_the_type(title, kind):
    assert detect_doc_type(title) == kind


@pytest.mark.parametrize("celex,title,conflict", [
    ("32008R0398", "Decisió de la Comissió", True),
    ("32014R0910", "DECISIÓ DEL CONSELL de 10 de desembre", True),
    ("32026D1472", "DIRECTIVA (UE) 2026/1472", True),
    ("32009R0387", "Recomanació de la Comissió", True),
    ("32008D0398", "Decisió de la Comissió", False),
    ("32016R0679", "Reglament (UE) 2016/679", False),
    ("32005R0177", "ANNEX a la Decisió", False),
    ("C_202604005", "Decisió", False),
    ("32026B1671", "Decisió", False),
])
def test_conflict_between_number_and_title(celex, title, conflict):
    assert bool(celex_type_conflict(celex, title)) is conflict


def test_a_wrong_number_is_refused_before_the_database():
    with pytest.raises(ValueError, match="32008R0398"):
        import_to_db("32008R0398", "Decisió de la Comissió", 1, 1, 100, "softcatala")


def test_only_the_two_known_places_change():
    assert correct_page(PAGE.format("32008R0398"), "32008R0398", "32008D0398") == PAGE.format("32008D0398")
    assert correct_page("DOUE: L/2026/1454", "32026R1454", "32026D1454") == "DOUE: L/2026/1454"
    with pytest.raises(ValueError):
        correct_page(PAGE.format("32008R0398") + " vegeu 32008R0398", "32008R0398", "32008D0398")


@pytest.mark.parametrize("rows", [
    ["rename,32008R0398,32008D0399"],
    ["rename,32008R0398,32008D0398", "rename,32008L0398,32008D0398"],
    ["rename,32008R0398,32008D0398", "rename,32008D0398,32008L0398"],
])
def test_a_list_that_is_not_a_clean_change_of_letter_stops(tmp_path, rows):
    f = tmp_path / "l.csv"
    f.write_text("action,old address,new address\n" + "\n".join(rows))
    with pytest.raises(SystemExit):
        read_list(str(f))


def test_the_stored_text_carries_the_new_number_and_nothing_else_changes():
    txt = "Decisió del Consell CELEX: 31968R0359 | Text original a EUR-Lex | vist el Reglament 1612/68"
    assert correct_text(txt, "31968R0359", "31968D0359") == txt.replace("31968R0359", "31968D0359")
    assert correct_text("sense número", "31968R0359", "31968D0359") == "sense número"
    with pytest.raises(ValueError):
        correct_text(txt + " 31968R0359", "31968R0359", "31968D0359")
