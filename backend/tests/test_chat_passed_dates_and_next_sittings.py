"""
B217 (29 December 2026): asked for the next plenary, the chat answered "23-26 November 2026",
a sitting already held, and printed the raw status "close_to_adoption".
"""

from datetime import date

import re

import pytest

from services.ai.temporal_guard import (
    PAST_NOTE, asks_for_next_sittings, humanise_statuses, mark_passed_dates, next_sittings_block, passed_dates,
)

TODAY = date(2026, 12, 29)


def test_a_past_date_worded_as_still_to_come_is_marked_and_nothing_is_removed():
    line = "Mandate approved 56 to 26, to be announced at the 23-26 November 2026 plenary."
    assert mark_passed_dates(line, TODAY) == line.replace("November 2026", "November 2026" + PAST_NOTE)
    for text in ("Parliament is expected to vote in November 2026.", "Next plenary: November 23, 2026.",
                 "The vote is scheduled for 2026-11-25."):
        assert PAST_NOTE in mark_passed_dates(text, TODAY), text


def test_dates_that_are_not_presented_as_ahead_or_have_not_passed_are_left_alone():
    for text in ("The committee voted on 10 November 2026.", "Parliament is expected to vote in March 2027.",
                 "The next sitting is 29 December 2026.", "Expected in December 2026.",
                 "See the upcoming list at https://x.eu/news/2026-11-25/agenda",
                 "USER QUERY: what will happen after 25 November 2026?"):
        assert mark_passed_dates(text, TODAY) == text, text


def test_marking_twice_adds_one_note():
    once = mark_passed_dates("Expected on 25 November 2026.", TODAY)
    assert mark_passed_dates(once, TODAY) == once


def test_one_forward_word_marks_every_past_date_of_a_web_snippet():
    snippet = "Upcoming milestones\n23-26 November 2026: EP vote\nMarch 2027: Council"
    out = mark_passed_dates(snippet, TODAY, whole=True)
    assert out.count(PAST_NOTE) == 1 and "November 2026" + PAST_NOTE in out


def test_status_values_are_written_in_words_and_addresses_are_left_alone():
    out = humanise_statuses("Status: CLOSE_TO_ADOPTION. It is in the close_to_adoption phase. ?status=close_to_adoption")
    assert out.count("does not mean a provisional agreement") == 2
    assert out.endswith("?status=close_to_adoption") and "CLOSE_TO" not in out


def test_the_next_plenary_is_recognised_in_six_languages_and_a_council_question_is_not():
    for q in ("When is the next European Parliament plenary session?", "Quan és el pròxim ple del Parlament Europeu?",
              "¿Cuándo es el próximo pleno?", "Quand a lieu la prochaine session plénière ?",
              "Quando si tiene la prossima plenaria?", "Wanneer is de volgende plenaire vergadering?",
              "When is Parliament's next session in Strasbourg?"):
        assert asks_for_next_sittings(q), q
    for q in ("When is the next Council meeting?", "What did the plenary decide on the AI Act?",
              "Quan es reuneix el Consell?"):
        assert not asks_for_next_sittings(q), q


def test_the_block_starts_at_the_first_sitting_from_today():
    days = [date(2026, 12, 17), date(2027, 1, 18), date(2027, 1, 19), date(2027, 1, 20), date(2027, 1, 21),
            date(2027, 1, 27)]
    block = next_sittings_block(days, TODAY)
    assert "- NEXT: 18-21 January 2027\n- 27 January 2027" in block and "17 December" not in block
    assert "Today is 29 December 2026." in block
    assert "Do not state a plenary date" in next_sittings_block([], TODAY)


def test_the_context_the_model_reads_is_guarded(monkeypatch):
    from services.ai import context_builder as cb

    monkeypatch.setattr(cb, "_brussels_today", lambda: TODAY)
    data = cb.ContextData.__new__(cb.ContextData)
    values = {name: [] for name in cb.ContextData.__dataclass_fields__}
    values.update({name: None for name in values if name.endswith(("_block", "_transcript", "_intelligence", "_data"))})
    values.update(query="q", next_sittings=next_sittings_block([date(2027, 1, 18)], TODAY),
                  internal_knowledge=[{"title": "G", "type": "guide",
                                       "content": "Vote expected on 25 November 2026. Status: close_to_adoption."}],
                  extracted_entities=None)
    data.__dict__.update(values)
    text = cb.ContextBuilder.__new__(cb.ContextBuilder).format_context_for_ai(data)
    assert "25 November 2026" + PAST_NOTE in text and "close_to_adoption" not in text
    assert text.index("NEXT: 18 January 2027") < text.index("INTERNAL KNOWLEDGE")


def test_latest_steps_are_the_newest_first():
    from services.ai.context_builder import _latest_events

    events = [{"date": "2026-11-10", "event_type": "Vote in committee"}, {"date": "2026-11-25", "event_type": "Mandate confirmed"}]
    assert _latest_events(events)[0] == "2026-11-25: Mandate confirmed" and _latest_events(None) == []


@pytest.mark.parametrize("sentence", [
    "Le vote est prévu le 23 novembre 2026.", "Le vote est prevu pour novembre 2026.",
    "La prochaine plénière aura lieu du 23 au 26 novembre 2026.",
    "De stemming wordt verwacht op 25 november 2026.", "De volgende vergadering is gepland in oktober 2026.",
    "El pleno está previsto para el 25 de noviembre de 2026.", "La votación tendrá lugar en noviembre de 2026.",
    "La votacion se espera el 25 de noviembre de 2026.",
    "El ple està previst del 23 al 26 de novembre de 2026.", "La votació tindrà lloc el 1 d'octubre de 2026.",
    "La votacio tindra lloc el 25 de novembre de 2026.",
    "La prossima plenaria si terrà il 25 novembre 2026.", "Il voto è atteso a novembre 2026.",
])
def test_a_passed_date_is_marked_in_the_other_five_languages(sentence):
    assert PAST_NOTE in mark_passed_dates(sentence, TODAY), sentence


def test_a_passed_date_in_another_language_without_a_forward_word_is_left_alone():
    for text in ("Le vote a eu lieu le 25 novembre 2026.", "La comissió va votar el 10 de novembre de 2026.",
                 "De commissie stemde op 10 november 2026."):
        assert mark_passed_dates(text, TODAY) == text, text


def test_a_date_without_a_year_takes_it_from_the_dates_beside_it():
    for text in ("Approved on 10 November 2026, to be announced at the 23-26 November plenary.",
                 "Adopté le 10 novembre 2026; le vote est prévu le 25 novembre.",
                 "- **Next:** voted 10 November 2026. Plenary announcement expected November 25."):
        out = mark_passed_dates(text, TODAY)
        assert re.search(r"(23-26 November|25 novembre|November 25)" + re.escape(PAST_NOTE), out), out


def test_a_date_without_a_year_is_left_when_the_context_does_not_settle_it():
    for text in ("The next sitting is expected on 18 January.",            # no date beside it
                 "Voted on 3 December 2026; the plenary is expected on 18 January.",   # the following year
                 "Between November 2025 and March 2026 talks were held; the report is due on 5 June.",
                 "Regulation 2025/0543 will apply from 1 January.",
                 "Adopted on 2 December 2026; Article 2 may still apply and Member States will act."):
        assert mark_passed_dates(text, TODAY).count(PAST_NOTE) <= 1, text
        assert not re.search(r"(January|June|1 January|2 may)\W{0,2}" + re.escape(PAST_NOTE), mark_passed_dates(text, TODAY))


def test_the_sweep_and_the_chat_share_one_rule():
    rows = passed_dates("Mandate agreed, to be announced at the 23-26 November 2026 plenary. Adopted 2 May 2025.", TODAY)
    assert rows == [("Mandate agreed, to be announced at the 23-26 November 2026 plenary.", date(2026, 11, 26))]


def test_catalan_answers_elide_the_masculine_article():
    from services.ai_service import AIService

    service = AIService.__new__(AIService)
    q = "Quan és el pròxim ple del Parlament Europeu i en quin punt es troba?"
    out = service._apply_catalan_corrections(
        "El expedient és al ordre del dia del Europarlament; el **acord** pel any vinent. "
        "El iogurt, el hiat i El Ejido es queden.", q)
    assert out == ("L'expedient és a l'ordre del dia de l'Europarlament; l'**acord** per l'any vinent. "
                   "El iogurt, el hiat i El Ejido es queden.")
    english = "When is the next plenary of the European Parliament?"
    assert service._apply_catalan_corrections("el acto", english) == "el acto"


def _catalan(text):
    from services.ai_service import AIService

    return AIService.__new__(AIService)._apply_catalan_corrections(
        text, "Quan és el pròxim ple del Parlament Europeu i en quin punt es troba?")


@pytest.mark.parametrize("quoted", [
    "«la Ley de el Estado»", '"el acuerdo"', "“el acuerdo del Estado”", "'el acuerdo'", "‘el acuerdo’",
    "`el acuerdo`", "```\nel acuerdo\n```", "'de l'Estado, el acuerdo'",
])
def test_quoted_text_is_left_as_written(quoted):
    assert _catalan(f"El text diu {quoted} i el acord segueix.") == f"El text diu {quoted} i l'acord segueix."


def test_apostrophes_in_catalan_text_do_not_open_a_quotation():
    assert _catalan("L'informe d'avui: el acord de l'any.") == "L'informe d'avui: l'acord de l'any."


@pytest.mark.parametrize("before,after", [
    ("DEL ACORD", "DE L'ACORD"), ("Del Ebre baixa.", "De l'Ebre baixa."), ("del Ebre", "de l'Ebre"),
    ("al Uruguai", "a l'Uruguai"), ("el Iran", "l'Iran"), ("AL ANY", "A L'ANY"), ("PEL ESTAT", "PER L'ESTAT"),
    ("EL ACORD", "L'ACORD"), ("Pel any vinent", "Per l'any vinent"), ("El acord", "L'acord"),
    ("El Ejido i Al Andalus", "El Ejido i Al Andalus"), ("el Iemen", "el Iemen"),
])
def test_elision_keeps_the_case_and_treats_every_article_alike(before, after):
    assert _catalan(before) == after
