"""A rejected procedural motion is never the vote of the text (P10_TA(2026)0391 and 0409 read
"rejected" for texts Parliament adopted)."""
from types import SimpleNamespace

from services.scrapers.ep_votes_scraper import pick_final_subitem


def _sub(subject, records=600):
    return {"subject": subject, "vote": SimpleNamespace(total_records=records)}


def test_french_procedural_motions_are_not_picked():
    for subject in ("Demande d'ajournement du vote", "Demande de procéder au vote sur les amendements",
                    "Proposition de rejet", "Amendement 12", "Après le § 3", "Considérant A"):
        assert pick_final_subitem([_sub(subject)]) is None, subject


def test_the_final_vote_beside_them_is_still_picked():
    final = _sub("Proposition de la Commission", 500)
    assert pick_final_subitem([_sub("Demande d'ajournement du vote", 660), final]) is final
