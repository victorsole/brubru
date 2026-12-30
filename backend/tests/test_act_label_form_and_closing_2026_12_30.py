"""The name on a link to an act, and the last sentence of an answer (30 December 2026).

Reading fourteen live answers about late flights: "[Regulation (EU) YYYY/NNN]" in French,
"Regulation (EU) 2004/261" in Dutch, and an English last sentence in Catalan and French.
"""
import pytest

from services.ai_service import AIService

B = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:"


@pytest.fixture(scope="module")
def svc():
    return AIService.__new__(AIService)


@pytest.mark.parametrize("label,celex,want", [
    ("Regulation (EU) YYYY/NNN", "32004R0261", "Regulation (EC) No 261/2004"),
    ("Regulation (EU) YYYY/NNN", "32016R0679", "Regulation (EU) 2016/679"),
    ("Regulation (EU) YYYY/NNN", "32012L0027", "Directive 2012/27/EU"),
    ("Regulation (EU) 2004/261", "32004R0261", "Regulation (EC) No 261/2004"),
    ("**Regulation (EU) 2004/139**", "32004R0139", "**Regulation (EC) No 139/2004**"),
    ("Regulation (EU) No 261/2004", "32004R0261", "Regulation (EC) No 261/2004"),
    ("Verordening (EU) 2004/261 (EU261)", "32004R0261", "Verordening (EG) nr. 261/2004 (EU261)"),
    ("Reglamento (UE) 2004/261", "32004R0261", "Reglamento (CE) n.º 261/2004"),
    ("Reglament (UE) 2004/261", "32004R0261", "Reglament (CE) núm. 261/2004"),
    ("règlement (UE) 2004/261", "32004R0261", "règlement (CE) n° 261/2004"),
    ("Regolamento (UE) 2013/575", "32013R0575", "Regolamento (UE) n. 575/2013"),
    ("Regulation (EU) 1971/1408", "31971R1408", "Regulation (EEC) No 1408/71"),
    ("Regulation (EU) 2009/1223", "32009R1223", "Regulation No 1223/2009"),
    ("Directive (EU) 1992/43", "31992L0043", "Directive 92/43/EEC"),
    ("Directive (UE) 2003/88", "32003L0088", "Directive 2003/88/CE"),
    ("Richtlijn (EU) 2000/60", "32000L0060", "Richtlijn 2000/60/EG"),
])
def test_an_older_act_gets_the_name_it_has(svc, label, celex, want):
    assert svc._write_act_labels_from_celex(f"x [{label}]({B}{celex}) y") == f"x [{want}]({B}{celex}) y"


def test_the_context_settles_the_mixed_years_and_euratom(svc):
    f = svc._write_act_labels_from_celex
    assert f(f"[Regulation (EU) 2009/1223]({B}32009R1223)", "Regulation (EC) No 1223/2009 on cosmetics") \
        == f"[Regulation (EC) No 1223/2009]({B}32009R1223)"
    assert f(f"[Regulation (EU) 1996/2185]({B}31996R2185)", "Council Regulation (Euratom, EC) No 2185/96") \
        == f"[Regulation (Euratom, EC) No 2185/96]({B}31996R2185)"
    assert f(f"[Regulation (EU) 1997/2190]({B}31997R2190)", "Council Regulation (ECSC, EC, Euratom) No 2190/97") \
        == f"[Regulation (ECSC, EC, Euratom) No 2190/97]({B}31997R2190)"
    assert f(f"[Directive (EU) 2013/59]({B}32013L0059)", "Council Directive 2013/59/Euratom") \
        == f"[Directive 2013/59/Euratom]({B}32013L0059)"


@pytest.mark.parametrize("label,celex", [
    ("Regulation (EC) No 261/2004", "32004R0261"),
    ("Regulation (EU) No 575/2013", "32013R0575"),
    ("Regulation (EU) 2016/679", "32016R0679"),
    ("Directive 2012/27/EU", "32012L0027"),
    ("Directive (EU) 2022/2555", "32022L2555"),
    ("Regulation (EU) 2015/2003", "32003R2015"),
    ("Regulation (EU) 2004/883", "32004R0261"),
    ("Decision (EU) 2009/371", "32009D0371"),
    ("Air passenger rights", "32004R0261"),
    ("32004R0261", "32004R0261"),
])
def test_right_or_unrelated_labels_are_left_alone(svc, label, celex):
    t = f"See [{label}]({B}{celex})."
    if label == "Regulation (EU) 2015/2003":  # both halves are years: the address decides
        assert svc._write_act_labels_from_celex(t) == f"See [Regulation (EC) No 2015/2003]({B}{celex})."
    else:
        assert svc._write_act_labels_from_celex(t) == t


def test_no_pattern_letters_reach_the_reader(svc):
    oeil = "https://oeil.secure.europarl.europa.eu/oeil/en/procedure-file?reference="
    com = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=COM:2026:1150:FIN"
    f = svc._write_act_labels_from_celex
    assert f(f"a [COM(YYYY) NNN]({com}) b") == f"a [COM(2026) 1150]({com}) b"
    assert f(f"a [YYYY/NNNN(COD)]({oeil}2026/0374(COD)) b") == f"a [2026/0374(COD)]({oeil}2026/0374(COD)) b"
    assert f(f"a [Regulation (EU) YYYY/NNN]({B}3YYYYRNNNN) b") == "a Regulation b"
    assert f(f"a [YYYY/NNNN(COD)]({oeil}YYYY/NNNN(COD)) b").replace("  ", " ") == "a b"
    assert f(f"a [GDPR]({B}3YYYYRNNNN) b") == "a GDPR b"


CA = ("Sí, si el vostre vol va arribar a la destinació final amb tres hores o més de retard, teniu dret a una "
      "compensació econòmica d'acord amb el Reglament (CE) núm. 261/2004. Els imports depenen de la distància "
      "del vol i la companyia només queda exempta si pot demostrar circumstàncies extraordinàries que no "
      "s'haurien pogut evitar amb totes les mesures raonables.")
CA_Q = "El meu vol va arribar tres hores tard, em toca alguna cosa?"


@pytest.mark.parametrize("closing", [
    "Would you like me to help you track this file or consult further details in My Tracked Files (My EU Bubble)?",
    "You can track this file in My Tracked Files (My EU Bubble).",
    "You can track this file in My Tracked Files (My EU Bubble). Would you like me to compare the amounts?",
])
def test_an_english_closing_is_replaced_in_the_language_of_the_question(svc, closing):
    out = svc._ensure_next_step(f"{CA}\n\n{closing}", CA_Q)
    assert out.startswith(CA)
    assert "Would you" not in out and "You can" not in out
    assert "Pas següent" in out and "Voleu que aprofundeixi" in out


def test_only_the_english_sentence_goes(svc):
    own = "Podeu seguir aquest expedient a Els meus expedients en seguiment (My EU Bubble)."
    out = svc._ensure_next_step(f"{CA}\n\n{own} Would you like me to go deeper?", CA_Q)
    assert out == f"{CA}\n\n{own}"


def test_english_answers_and_translated_closings_are_left_alone(svc):
    en = "A flight that arrives two hours late gives no compensation under the rules that apply today. " * 5
    t = f"{en}\n\nYou can track this file in My Tracked Files (My EU Bubble). Would you like me to go deeper?"
    assert svc._ensure_next_step(t, "My flight was two hours late, do I get compensation?") == t
    assert svc._drop_english_closing(t, "FR") == t  # the whole answer is in English
    ca = f"{CA}\n\nPodeu seguir aquest expedient a My Tracked Files (My EU Bubble). Voleu que ho compari?"
    assert svc._ensure_next_step(ca, CA_Q) == ca
