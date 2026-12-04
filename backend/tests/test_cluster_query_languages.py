"""The chat's specialised databases must be reachable in the six languages and in plurals.

4 December 2026: 101 of 118 natural questions never reached their database (cohesion data, JRC
datasets, trade defence, infringements, open calls...). The detectors are English and several
ended in a word boundary after a singular, so "cohesion funds" and "PDOs" failed too.
"""
import json
import pathlib

import pytest

from services.ai.cluster_query import english_view, sharpen_terms
from services.ai.context_builder import ContextBuilder

QUESTIONS = {

    '_COHESION_INTENT': [
        "How much cohesion funds has Catalonia received?",
        "Quels fonds de cohésion pour la Wallonie ?",
        "Hoeveel cohesiefondsen krijgt Nederland?",
        "¿Cuántos fondos de cohesión recibe Extremadura?",
        "Quants fons de cohesió rep Catalunya?",
        "Quanti fondi di coesione riceve la Sicilia?",
        "What do the structural funds pay for?",
        "¿Qué financia el FEDER?",
        "Que finance le FEDER ?",
        "Cosa finanzia il FESR?",
        "Wat betaalt het EFRO?",
        "What is spent on regional funds?",
    ],
    '_JRC_INTENT': [
        "Which JRC datasets exist on soil erosion?",
        "Is there a JRC report on PFAS?",
        "Quels jeux de données du JRC sur l'érosion des sols ?",
        "Welke datasets heeft het JRC over bodemerosie?",
        "¿Qué datos tiene el JRC sobre erosión del suelo?",
        "Quines dades té el JRC sobre erosió del sòl?",
        "Quali dati del JRC sull'erosione del suolo?",
        "Centro Común de Investigación datos sobre incendios",
        "Centre commun de recherche incendies",
    ],
    '_GI_INTENT': [
        "List the Spanish PDOs for olive oil",
        "What geographical indications does Italy have?",
        "Quelles AOP pour les fromages français ?",
        "¿Qué denominaciones de origen protegidas hay en Cataluña?",
        "Quines denominacions d'origen protegides hi ha?",
        "Quali sono le DOP italiane?",
        "Welke beschermde oorsprongsbenamingen zijn er?",
        "¿Qué indicaciones geográficas protegidas hay?",
    ],
    '_FTA_INTENT': [
        "Which free trade agreements does the EU have with Asia?",
        "Quels accords de libre-échange avec l'Asie ?",
        "¿Qué acuerdos de libre comercio tiene la UE con Chile?",
        "Quins acords de lliure comerç té la UE?",
        "Quali accordi di libero scambio ha l'UE con il Cile?",
        "Welke vrijhandelsakkoorden heeft de EU met Chili?",
        "trade agreements with Chile",
    ],
    '_TD_INTENT': [
        "Are there anti-dumping duties on Chinese steel?",
        "Y a-t-il des droits antidumping sur l'acier chinois ?",
        "¿Hay derechos antidumping sobre el acero chino?",
        "Hi ha drets antidúmping sobre l'acer xinès?",
        "Ci sono dazi antidumping sull'acciaio cinese?",
        "Zijn er antidumpingrechten op Chinees staal?",
        "Which safeguard measures apply to steel?",
    ],
    '_COMP_INTENT': [
        "Which state aid cases concern Spain?",
        "Quelles aides d'État concernent la France ?",
        "¿Qué ayudas de Estado se han aprobado para España?",
        "Quines ajudes d'Estat s'han aprovat?",
        "Quali aiuti di Stato sono stati approvati?",
        "Welke staatssteun is goedgekeurd?",
        "Which cartels were fined?",
    ],
    '_CN_INTENT': [
        "Which CN code for olive oil?",
        "What are the HS codes for wine?",
        "Quel code NC pour l'huile d'olive ?",
        "¿Qué código NC tiene el aceite de oliva?",
        "Quin codi NC té l'oli d'oliva?",
        "Quale codice NC per l'olio d'oliva?",
        "Welke GN-code heeft olijfolie?",
    ],
    '_DELEGATED_INTENT': [
        "Which delegated acts are pending under the ESPR?",
        "Quels actes délégués sont en attente ?",
        "¿Qué actos delegados están pendientes?",
        "Quins actes delegats hi ha pendents?",
        "Quali atti delegati sono in attesa?",
        "Welke gedelegeerde handelingen zijn er?",
    ],
    '_ECLI_INTENT': [
        "What is the case law on cookie consent?",
        "Quelle est la jurisprudence sur les cookies ?",
        "¿Qué jurisprudencia hay sobre cookies?",
        "Quina jurisprudència hi ha sobre cookies?",
        "Quale giurisprudenza sui cookie?",
        "Welke rechtspraak is er over cookies?",
        "What is the case law of the Court of Justice on cookies?",
    ],
    '_FUNDING_INTENT': [
        "Which open calls are there for SMEs?",
        "Quels appels à propositions sont ouverts ?",
        "¿Qué convocatorias abiertas hay para pymes?",
        "Quines convocatòries obertes hi ha per a pimes?",
        "Quali bandi aperti ci sono per le PMI?",
        "Welke open oproepen zijn er voor kmo's?",
        "How do I apply for EU funding?",
    ],
    '_EURIO_INTENT': [
        "Which Horizon projects work on hydrogen?",
        "Quels projets Horizon Europe sur l'hydrogène ?",
        "¿Qué proyectos europeos de investigación hay sobre hidrógeno?",
        "Welke Horizon Europe-projecten over waterstof?",
    ],
    '_INFRING_INTENT': [
        "Which infringement procedures are open against Spain?",
        "Quelles procédures d'infraction contre la France ?",
        "¿Qué procedimientos de infracción hay contra España?",
        "Quins procediments d'infracció hi ha contra Espanya?",
        "Quali procedure d'infrazione contro l'Italia?",
        "Welke inbreukprocedures lopen tegen Nederland?",
    ],
    '_SANCTIONS_INTENT': [
        "Is Rosneft on the EU sanctions list?",
        "Rosneft est-elle sur la liste des sanctions de l'UE ?",
        "¿Está Rosneft en la lista de sanciones de la UE?",
        "Rosneft és a la llista de sancions de la UE?",
        "Rosneft è nella lista delle sanzioni dell'UE?",
        "Staat Rosneft op de EU-sanctielijst?",
    ],
    '_COMITOLOGY_INTENT': [
        "Which comitology committee deals with REACH?",
        "Quel comité de comitologie traite REACH ?",
        "¿Qué comité de comitología se ocupa de REACH?",
        "Quin comitè de comitologia s'ocupa de REACH?",
        "Quale comitato di comitologia si occupa di REACH?",
        "Welk comitologiecomité behandelt REACH?",
    ],
    '_COUNCIL_INTENT': [
        "What did the Council conclude on housing?",
        "What are the Council conclusions on housing?",
        "Quelles sont les conclusions du Conseil sur le logement ?",
        "¿Cuáles son las conclusiones del Consejo sobre vivienda?",
        "Quines són les conclusions del Consell sobre habitatge?",
        "Quali sono le conclusioni del Consiglio sugli alloggi?",
        "Wat zijn de Raadsconclusies over huisvesting?",
    ],
    '_COMMREG_INTENT': [
        "Which Commission documents were adopted on housing?",
        "Quels documents de la Commission sur le logement ?",
        "¿Qué documentos de la Comisión hay sobre vivienda?",
        "Quins documents de la Comissió hi ha sobre habitatge?",
        "Quali documenti della Commissione sugli alloggi?",
        "Welke Commissiedocumenten over huisvesting?",
    ],
    '_TR_MEETINGS_INTENT': [
        "Which lobbyists met Commissioner Jørgensen?",
        "Quels lobbyistes ont rencontré le commissaire Jørgensen ?",
        "¿Qué lobistas se han reunido con el comisario Jørgensen?",
        "Quins lobbistes s'han reunit amb el comissari Jørgensen?",
        "Quali lobbisti hanno incontrato il commissario Jørgensen?",
        "Welke lobbyisten ontmoetten commissaris Jørgensen?",
    ],
}
NEGATIVES = [
    "What is the AI Act?",
    "When does the pharma package apply?",
    "Who is the rapporteur for the Chips Act?",
    "¿Qué es el euro digital?",
    "Quand s'applique le règlement sur la déforestation ?",
    "Wat is de rol van het Europees Parlement?",
    "Què és la directiva de dades obertes?",
    "Cos'è il mercato unico?",
    "What does the Council do in general?",
    "How does research policy work?",
    "What is a regional parliament?",
]


@pytest.mark.parametrize("intent,question", [(k, q) for k, qs in QUESTIONS.items() for q in qs])
def test_question_reaches_its_database(intent, question):
    assert getattr(ContextBuilder, intent).search(english_view(question)), english_view(question)


@pytest.mark.parametrize("question", NEGATIVES)
def test_unrelated_question_reaches_none(question):
    view = english_view(question)
    assert [k for k in QUESTIONS if getattr(ContextBuilder, k).search(view)] == []


def test_english_questions_are_not_rewritten():
    """Every English question of every trigger matrix comes back word for word."""
    folder = pathlib.Path(__file__).resolve().parents[1] / "data" / "trigger_matrix"
    seen, changed = 0, []
    for f in folder.glob("*.json"):
        matrix = json.loads(f.read_text())
        en = matrix["languages"].index("en")
        topics = matrix["topics"]
        for questions in (topics.values() if isinstance(topics, dict) else topics):
            seen += 1
            if english_view(questions[en]) != questions[en]:
                changed.append((questions[en], english_view(questions[en])))
    assert seen > 100, "the matrices were not read"
    assert changed == []


def test_foreign_question_words_do_not_reach_the_search():
    assert english_view("Quali dati del JRC sull'erosione del suolo?") == "JRC data erosion soil"
    assert english_view("¿Hay derechos antidumping sobre el acero chino?") == "anti-dumping steel Chinese"
    assert english_view("Quali procedure d'infrazione contro l'Italia?") == "infringement procedure Italy"


def test_references_survive():
    b = ContextBuilder.__new__(ContextBuilder)
    for q in ("¿Qué dice el documento COM(2026) 546 de la Comisión?", "Que dit le COM(2026) 546 final ?",
              "What does COM(2026) 546 say?"):
        assert b._detect_commreg_intent(english_view(q))["com_ref"] == "COM(2026) 546 final", english_view(q)
    assert b._detect_delegated_intent(english_view("¿Qué acto delegado es el C(2026) 4577?"))["reference"] == "C(2026)4577"
    assert "SA.114955" in english_view("¿Qué ayuda de Estado es la SA.114955?")


def test_eu_funded_is_not_a_trade_agreement():
    assert not ContextBuilder._FTA_INTENT.search("Which EU-funded projects work on hydrogen?")
    assert ContextBuilder._FTA_INTENT.search("What is in the EU-Mercosur agreement?")


def test_a_three_letter_term_must_start_a_word():
    clauses = ["(title ILIKE :a0 OR body ILIKE :a0)", "(title ILIKE :a1 OR body ILIKE :a1)"]
    params = {"a0": "%SME%", "a1": "%energy%"}
    rank = sharpen_terms(clauses, params)
    assert clauses[0] == "(title ~* :a0 OR body ~* :a0)" and params["a0"] == r"\ySME"
    assert "ILIKE :a1" in clauses[1] and params["a1"] == "%energy%"
    assert rank.count("CASE WHEN") == 2 and rank.endswith("DESC, ")
    assert sharpen_terms(["(title ILIKE :b0)"], {"b0": "%steel%"}) == ""


def test_country_and_product_filters_need_no_free_text():
    b = ContextBuilder.__new__(ContextBuilder)
    i = b._detect_infringement_intent("Which infringement procedures are open against Spain?")
    assert i["member_state"] == "ES"
    g = b._detect_gi_intent(english_view("¿Qué denominaciones de origen protegidas de vino hay en Portugal?"))
    assert (g["country"], g["gi_type"], g["product_type"], g["names"]) == ("PT", "PDO", "WINE", [])
    assert b._detect_gi_intent("Is Manchego a PDO?")["names"] == ["Manchego"]
    assert b._detect_gi_intent("What PDOs does Greece have?")["country"] == "GR"
