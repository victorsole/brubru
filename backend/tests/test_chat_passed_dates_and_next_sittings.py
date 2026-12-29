"""
B217 (29 December 2026): asked for the next plenary, the chat answered "23-26 November 2026",
a sitting already held, and printed the raw status "close_to_adoption".
"""

from datetime import date

from services.ai.temporal_guard import (
    PAST_NOTE, asks_for_next_sittings, humanise_statuses, mark_passed_dates, next_sittings_block,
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
