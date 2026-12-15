"""The EU directory lists one unnamed post as a person, given name "." and family name "..." (ECHA, register O142,
2 Nov 2026). A name with no letters is nobody: the sync takes no such row, so the nightly sweep marks a stored one
removed, and the list stops opening on it."""
from services.scrapers import who_is_who_ingest as wiw
from tests.who_is_who_answers import ORG, PERSON, MS, answers, post


def test_a_name_with_no_letters_is_no_official_and_real_names_stay():
    a = answers()
    a["posts"] += [post(MS + "9", PERSON + "EDPS_1", ORG + "COMP/A1", "A.", "DRAKOU"),
                   post(MS + "10", PERSON + "ECHA_2", ORG + "COMP/A1", "Šarūnas", "Ñáñez"),
                   post(MS + "11", PERSON + "ECHA_3", ORG + "COMP/A1", "Li", "李")]
    _, officials = wiw.build([], a)
    names = sorted(o["name"] for o in officials)
    assert ". ..." not in names
    assert {"A. DRAKOU", "Li 李", "Šarūnas Ñáñez"} <= set(names)
