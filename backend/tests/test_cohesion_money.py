"""The chat gives the amounts a region really receives, and never works one out (4 Dec 2026).

A live probe asked how much cohesion money Andalucía receives and got EUR 18,650 million, a number
that exists nowhere. The right one is in eu_cohesion_finances: 3.75 + 1.79 billion for 2021-2027.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.ai import cohesion_money as cm  # noqa: E402


def row(fund, ms, cci, title, total):
    return {"fund": fund, "ms": ms, "cci": cci, "cci_title": title, "total": total, "status_date": "2026-03-25"}


ROWS = [
    row("ERDF", "ES", "2021ES16RFPR002", "Andalucía - ERDF", 3747378510),
    row("ESF", "ES", "2021ES05SFPR005", "Andalucia - ESF+", 1787792929),
    row("ERDF", "ES", "C1", "Cataluña - ERDF", 840500143),
    row("ESF", "ES", "C2", "Cataluna - ESF+", 400984297),
    row("ESF", "ES", "S1", "Social Inclusion, Child Guarantee and Fight Against Poverty - ES - ESF+", 1486315815),
    row("ERDF", "FR", "F1", "Bretagne ERDF-ESF+", 400000000),
    row("ERDF", "IT", "I1", "Sicilia - ERDF", 4000000000),
    row("ERDF", "IT", "I2", "Marche - ERDF", 300000000),
    row("JTF", "IT", "I3", "Just Transition - IT - JTF", 1029588558),
    row("ERDF", "DE", "D1", "Sachsen-Anhalt - ERDF", 1),
    row("ERDF", "DE", "D2", "Sachsen - ERDF", 2),
    row("ERDF", "BE", "B1", "Wallonia 2027 – BE – ERDF/JTF", 3),
    row("ERDF", "NL", "N1", "Noord-Nederland - ERDF", 4),
    row("ERDF", "PT", "P1", "Algarve Regional Programme 2021-2027", 5),
]


@pytest.mark.parametrize("question,regions,countries", [
    ("How much cohesion money does Andalusia receive?", ["andalucia"], []),
    ("Combien de fonds de cohésion reçoit l'Andalousie ?", ["andalucia"], []),
    ("Hoeveel cohesiefondsen krijgt Andalusië?", ["andalucia"], []),
    ("¿Cuánto dinero de los fondos de cohesión recibe Andalucía?", ["andalucia"], []),
    ("Quants fons europeus rep Catalunya?", ["cataluna"], []),
    ("Quanti fondi europei riceve la Sicilia?", ["sicilia"], []),
    ("How much does Saxony-Anhalt get from the cohesion funds?", ["sachsen anhalt"], []),
    ("How much does Saxony get from the cohesion funds?", ["sachsen"], []),
    ("Combien la Wallonie reçoit-elle du FEDER ?", ["wallonia"], []),
    ("How much ERDF money goes to the Algarve?", ["algarve"], []),
    ("Hoeveel cohesiefondsen krijgt Nederland?", [], ["NL"]),
    ("Quanti fondi di coesione riceve l'Italia?", [], ["IT"]),
    # words that are also programme titles, or look like a place
    ("Quel est le marché couvert par le fonds de cohésion ?", [], []),
    ("¿Cuándo es la reunión sobre el fondo de cohesión?", [], []),
    ("What does cohesion policy pay for social inclusion and just transition?", [], []),
])
def test_places(question, regions, countries):
    assert cm.find_places(question, ROWS) == (regions, countries)


def test_the_block_adds_up_and_names_each_programme():
    block = cm.money_block("¿Cuánto dinero de los fondos de cohesión recibe Andalucía?", ROWS)
    assert "EUR 5,535,171,439" in block and "EUR 3,747,378,510" in block and "EUR 1,787,792,929" in block
    assert "programmes/2021ES16RFPR002" in block
    assert "National programmes also spend in this region" in block


def test_a_country_is_the_sum_of_its_programmes():
    block = cm.money_block("How much cohesion funding does Spain get?", ROWS)
    assert "SPAIN: EUR 8,262,971,694" in block


def test_no_place_no_block():
    assert cm.money_block("Where can I find cohesion data?", ROWS) is None


def test_eu_money_counts_only_with_a_region(monkeypatch):
    monkeypatch.setattr(cm, "_rows", lambda: ROWS)
    assert cm.asks_for_regional_eu_money("Quants fons europeus rep Catalunya?")
    assert not cm.asks_for_regional_eu_money("Which EU funding is open in Spain?")
    assert not cm.asks_for_regional_eu_money("Who governs Catalonia?")


def test_the_chat_reads_the_amounts():
    import inspect
    from services.ai import context_builder as cb

    src = inspect.getsource(cb)
    assert "money = money_block(user_message)" in src
