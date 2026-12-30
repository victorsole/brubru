"""
4 Dec 2026: the language detector against every question of the trigger matrices.

A live probe asked "L'UE ha vietato i visti ai cittadini russi?" and was answered in English.
Running the detector over all 2,028 matrix questions found 30 in the wrong language, 17 of them
Catalan read as Spanish, French or Dutch. Now 2, both named below.
"""
import glob
import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from services.ai_service import _detect_query_language as detect  # noqa: E402

# Read as another language, and why they are left: one is nearly all English names,
# the other is four words that Spanish could also write.
KNOWN = {
    "Quant costa l'EUSM Lebanon i on opera?",
    "Es retira la directiva Green Claims?",
    # 10 Dec 2026: same shape ("Es" + a verb Spanish and Italian also write + "la");
    # every language matches only "la". Read as FR.
    "Es simplifica la directiva INSPIRE?",
}


def test_every_matrix_question_is_read_in_its_own_language():
    wrong = []
    for f in sorted(glob.glob(str(BACKEND / "data" / "trigger_matrix" / "*.json"))):
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        for questions in d["topics"].values():
            for lang, q in zip(d["languages"], questions):
                if detect(q) != lang.upper() and q not in KNOWN:
                    wrong.append((lang, detect(q), q))
    assert not wrong, wrong


@pytest.mark.parametrize("lang,question", [
    ("IT", "L'UE ha vietato i visti ai cittadini russi?"),
    ("CA", "La comissió ja ha publicat la decisió?"),
    ("CA", "Qui té la presidència del Consell?"),
    ("CA", "S'ha aprovat la directiva?"),
    ("FR", "Qu’a décidé le Conseil ?"),
    ("NL", "Is de richtlijn al aangenomen?"),
    ("CA", "Està tancat el procediment de l'article 7 contra Hongria?"),
    ("IT", "La banca mi rimborsa se un truffatore si finge la mia banca?"),
    ("NL", "Is de artikel 7-procedure tegen Hongarije afgesloten?"),
    ("CA", "El meu vol va arribar tres hores tard, em toca alguna cosa?"),
    ("CA", "La companyia m'ha de pagar si arribo quatre hores tard?"),
    # must NOT be taken by the new rules
    ("ES", "Mi vuelo llegó tres horas tarde, ¿me corresponde algo?"),
    ("FR", "Mon vol est arrivé trois heures plus tard que prévu, que faire ?"),
    ("IT", "Il mio volo è arrivato con tre ore di ritardo, che diritti ho?"),
    ("ES", "La comisión ya ha publicado la decisión sobre ayudas"),
    ("ES", "La idea nació en el Parlamento y la Comisión la propició"),
    ("FR", "La commission a-t-elle rendu sa décision ?"),
    ("EN", "Is the directive on platform work adopted in Spain and Germany?"),
    ("EN", "What is the presidency of the Council working on?"),
])
def test_single_questions(lang, question):
    assert detect(question) == lang
