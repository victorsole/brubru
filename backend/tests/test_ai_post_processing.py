"""
Unit tests for AI response post-processing functions.

Covers the four functions in ai_service.py that directly transform
every AI response before it reaches the user:

    _strip_context_markers    -- removes leaked internal prompt markers
    _strip_orphan_citations   -- removes [N] references that don't map to sources
    _linkify_mep_names        -- converts MEP names into clickable EP profile links
    _linkify_legislation      -- converts legislation acronyms into EUR-Lex links

Quality Framework: Week 1 playbook item C. Great Audit: F013 addresses the
"Big 3 zero tests" finding.

Run: cd backend && python3.12 -m pytest tests/test_ai_post_processing.py -v
"""

import re

import pytest
from unittest.mock import MagicMock

from services.ai_service import AIService


@pytest.fixture
def service():
    """
    Create an AIService instance without running __init__.

    The four post-processing methods under test are effectively pure:
    they don't touch self.client, self.model, or any other init state.
    Using __new__ bypasses the Anthropic client setup and keeps these
    as true unit tests (no API key, no network, no mocks of internals).
    """
    return AIService.__new__(AIService)


# ---------------------------------------------------------------------------
# _strip_context_markers
# ---------------------------------------------------------------------------
class TestStripContextMarkers:
    """Removes leaked internal prompt structure markers from the response."""

    def test_strips_single_marker(self, service):
        text = "The AI Act is EU CONTEXT Regulation 2024/1689."
        result = service._strip_context_markers(text)
        assert "EU CONTEXT" not in result
        assert "The AI Act is" in result
        assert "Regulation 2024/1689" in result

    def test_strips_all_known_markers(self, service):
        markers = [
            "EU LAW SNAPSHOT",
            "EU INSTITUTIONAL CALENDAR",
            "LEGISLATIVE FILES",
            "COMMISSION DOCUMENTS",
            "COMMITTEE WORK IN PROGRESS",
            "EPRS PUBLICATIONS",
            "EU CONTEXT",
        ]
        for marker in markers:
            text = f"Before {marker} after."
            result = service._strip_context_markers(text)
            assert marker not in result, f"Failed to strip: {marker}"

    def test_leaves_clean_text_untouched(self, service):
        text = "The GDPR (Regulation 2016/679) governs personal data."
        result = service._strip_context_markers(text)
        assert result == text

    def test_strips_multiple_markers_in_one_response(self, service):
        text = "EU LAW SNAPSHOT info here LEGISLATIVE FILES more info EU CONTEXT end."
        result = service._strip_context_markers(text)
        assert "EU LAW SNAPSHOT" not in result
        assert "LEGISLATIVE FILES" not in result
        assert "EU CONTEXT" not in result
        assert "info here" in result
        assert "more info" in result

    def test_handles_empty_string(self, service):
        assert service._strip_context_markers("") == ""

    def test_handles_only_whitespace(self, service):
        assert service._strip_context_markers("   \n\t  ") == ""

    def test_preserves_similar_but_distinct_text(self, service):
        # "EU context" lowercase should NOT be stripped (only exact marker)
        text = "The EU context of this regulation is important."
        result = service._strip_context_markers(text)
        assert "EU context of this regulation" in result

    # -- emphasis residue (production defect, 9 September 2026) ---------------
    # A Catalan rapporteur answer shipped "al bloc ** **." because the marker
    # was removed from inside its bold and the asterisks were left behind. An
    # empty bold is more visible garbage than the leak this function hides.

    @pytest.mark.parametrize("emphasis", ["**", "*", "__", "_"])
    def test_strips_emphasis_wrapping_a_marker(self, service, emphasis):
        text = f"no figura al bloc {emphasis}LEGISLATIVE FILES{emphasis}."
        result = service._strip_context_markers(text)
        assert "LEGISLATIVE FILES" not in result
        assert emphasis not in result, f"left empty emphasis: {result!r}"
        assert "no figura al bloc" in result

    def test_no_empty_paired_emphasis_survives_any_marker(self, service):
        markers = [
            "EU LAW SNAPSHOT", "EU INSTITUTIONAL CALENDAR", "LEGISLATIVE FILES",
            "COMMISSION DOCUMENTS", "COMMITTEE WORK IN PROGRESS",
            "EPRS PUBLICATIONS", "EU CONTEXT",
        ]
        for marker in markers:
            for emphasis in ("**", "*", "__", "_"):
                result = service._strip_context_markers(
                    f"See {emphasis}{marker}{emphasis} for detail."
                )
                assert marker not in result
                assert "**  **" not in result and "* *" not in result
                assert result.count("*") == 0 and result.count("_") == 0, (
                    f"{marker!r}/{emphasis!r} left {result!r}"
                )

    def test_real_emphasis_is_never_touched(self, service):
        text = "A **real bold** and an *italic* survive."
        assert service._strip_context_markers(text) == text

    def test_markdown_bullets_are_never_touched(self, service):
        # "* *italic*" is a bullet whose content starts italic. A blanket
        # "empty emphasis" rule on single asterisks would eat it.
        text = "Bullet:\n* *italic bullet* stays\n* item two"
        assert service._strip_context_markers(text) == text

    # -- title-cased leaks (found end-to-end, 9 September 2026) --------------
    # The unit tests above all used ALL CAPS, which is how the block headers are
    # written -- but a model writing prose TITLE-CASES. A local /api/chat/stream
    # run shipped "al bloc *Legislative Files*" and 'la seccio "Legislative
    # Files"' in one Catalan answer, and the case-sensitive bare-marker strip
    # matched neither. Only a WRAPPED label is matched case-insensitively.

    @pytest.mark.parametrize("wrapped", [
        "*Legislative Files*",
        "**Legislative Files**",
        "_Legislative Files_",
        "__Legislative Files__",
        '"Legislative Files"',
        "\u201cLegislative Files\u201d",
        "\u00abLegislative Files\u00bb",
    ])
    def test_strips_title_cased_label_when_wrapped(self, service, wrapped):
        result = service._strip_context_markers(f"mostren al bloc {wrapped} tenen ponents.")
        assert "Legislative Files" not in result
        assert "mostren al bloc" in result and "tenen ponents." in result

    def test_lowercase_prose_survives_even_when_wrapped(self, service):
        # The wrapped path is case-insensitive, so it must refuse an
        # all-lowercase match or it would eat ordinary quoted prose.
        for text in [
            'The "eu context" of this regulation is important.',
            "The *eu context* of this regulation is important.",
        ]:
            assert service._strip_context_markers(text) == text

    def test_bare_title_case_is_left_alone(self, service):
        # Unwrapped and title-cased is prose, not a label reference: "the
        # Commission Documents are public" must not lose its subject.
        text = "The Commission Documents are public."
        assert service._strip_context_markers(text) == text


# ---------------------------------------------------------------------------
# _strip_orphan_citations
# ---------------------------------------------------------------------------
class TestStripOrphanCitations:
    """Removes [N] markers that reference non-existent citations (prevents hallucinations)."""

    def test_strips_orphan_when_no_citations(self, service):
        text = "The AI Act [1] is a landmark regulation [2]."
        result = service._strip_orphan_citations(text, citations=[])
        assert "[1]" not in result
        assert "[2]" not in result
        assert "The AI Act" in result
        assert "is a landmark regulation" in result

    def test_keeps_valid_citations(self, service):
        citations = [{"title": "A"}, {"title": "B"}]
        text = "The AI Act [1] is landmark [2]."
        result = service._strip_orphan_citations(text, citations=citations)
        assert "[1]" in result
        assert "[2]" in result

    def test_strips_only_out_of_range_markers(self, service):
        citations = [{"title": "A"}, {"title": "B"}]  # max_valid = 2
        text = "Valid [1] valid [2] orphan [3] orphan [5]."
        result = service._strip_orphan_citations(text, citations=citations)
        assert "[1]" in result
        assert "[2]" in result
        assert "[3]" not in result
        assert "[5]" not in result

    def test_handles_zero_and_negative(self, service):
        # [0] should be stripped (citations are 1-indexed)
        citations = [{"title": "A"}]
        text = "The AI Act [0] and [1] are referenced."
        result = service._strip_orphan_citations(text, citations=citations)
        assert "[0]" not in result
        assert "[1]" in result

    def test_collapses_double_spaces(self, service):
        text = "Text [5] with orphan [7] markers."
        result = service._strip_orphan_citations(text, citations=[])
        # No double spaces should remain
        assert "  " not in result

    def test_leaves_non_citation_brackets_alone(self, service):
        # [note] should not be matched (not numeric)
        text = "Some text [note] with [1] a [marker]."
        result = service._strip_orphan_citations(text, citations=[])
        assert "[note]" in result
        assert "[marker]" in result
        assert "[1]" not in result

    def test_handles_empty_text(self, service):
        assert service._strip_orphan_citations("", citations=[]) == ""

    def test_regression_preserves_markdown_links(self, service):
        # Markdown links like [text](url) should not be broken
        text = "See [EUR-Lex](https://eur-lex.europa.eu) for [1] references."
        result = service._strip_orphan_citations(text, citations=[])
        assert "[EUR-Lex](https://eur-lex.europa.eu)" in result
        assert "[1]" not in result


    # Grouped markers (audit 23 Sep 2026): Gemini shipped `[1, 21, 22, 23, 24]`
    # against 20 shown sources and the single-number pattern let it through.
    def test_group_keeps_valid_and_strips_orphans(self, service):
        cites = [{"title": str(i)} for i in range(20)]
        result = service._strip_orphan_citations(
            "Chips Act 2.0 funds pilot lines [1, 21, 22, 23, 24].", citations=cites)
        assert result == "Chips Act 2.0 funds pilot lines [1]."

    def test_group_of_only_orphans_disappears(self, service):
        result = service._strip_orphan_citations("Text [21, 22].", citations=[{"title": "a"}])
        assert result == "Text."

    def test_run_of_separate_orphans_leaves_no_commas(self, service):
        result = service._strip_orphan_citations(
            "Israel association agreement [21], [22], [23].", citations=[{"title": "a"}])
        assert result == "Israel association agreement."

    def test_run_mixing_valid_and_orphan(self, service):
        result = service._strip_orphan_citations(
            "Text [1], [2], [30].", citations=[{"title": "a"}, {"title": "b"}])
        assert result == "Text [1][2]."

    def test_range_is_expanded_and_bounded(self, service):
        cites = [{"title": str(i)} for i in range(3)]
        result = service._strip_orphan_citations("Text [2-5].", citations=cites)
        assert result == "Text [2][3]."

    def test_fullwidth_group(self, service):
        result = service._strip_orphan_citations("Text 【1，9】.", citations=[{"title": "a"}])
        assert result == "Text [1]."

    def test_group_link_label_untouched(self, service):
        text = "See [1, 2](https://example.org) here."
        assert service._strip_orphan_citations(text, citations=[]) == text

    def test_implausible_range_untouched(self, service):
        # A backwards or very wide range is not a citation list.
        text = "Articles [9-2] and [1-80]."
        assert service._strip_orphan_citations(text, citations=[{"title": "a"}]) == text


# ---------------------------------------------------------------------------
# _linkify_mep_names
# ---------------------------------------------------------------------------
class TestLinkifyMepNames:
    """Converts MEP names in the response to clickable EP profile links."""

    def test_linkifies_full_name(self, service):
        mep_data = {
            "antonio_decaro": {
                "name": "Antonio DECARO",
                "url": "https://www.europarl.europa.eu/meps/en/204568",
            }
        }
        text = "The rapporteur is Antonio DECARO."
        result = service._linkify_mep_names(text, mep_data)
        assert "[Antonio DECARO](https://www.europarl.europa.eu/meps/en/204568)" in result

    def test_strips_markdown_bold_when_linking(self, service):
        mep_data = {
            "maria_salinas": {
                "name": "Maria SALINAS",
                "url": "https://www.europarl.europa.eu/meps/en/999",
            }
        }
        text = "Co-rapporteur **Maria SALINAS** proposed."
        result = service._linkify_mep_names(text, mep_data)
        # The ** should be removed, link should be present
        assert "**Maria SALINAS**" not in result
        assert "[Maria SALINAS](https://www.europarl.europa.eu/meps/en/999)" in result

    def test_empty_mep_data_returns_unchanged(self, service):
        text = "Antonio DECARO is the rapporteur."
        result = service._linkify_mep_names(text, {})
        assert result == text

    def test_does_not_double_link(self, service):
        mep_data = {
            "benifei": {
                "name": "Brando BENIFEI",
                "url": "https://example.com/benifei",
            }
        }
        # Already-linked name should not be re-linked
        text = "Already linked: [Brando BENIFEI](https://other.example.com)."
        result = service._linkify_mep_names(text, mep_data)
        # Should still only have one link
        assert result.count("[Brando BENIFEI]") == 1

    def test_case_insensitive_matching(self, service):
        mep_data = {
            "decaro": {
                "name": "Antonio Decaro",
                "url": "https://example.com/decaro",
            }
        }
        text = "The rapporteur ANTONIO DECARO and antonio decaro both appear."
        result = service._linkify_mep_names(text, mep_data)
        # At least one should be linked
        assert "example.com/decaro" in result

    def test_handles_empty_text(self, service):
        mep_data = {"x": {"name": "Test MEP", "url": "https://ex.com"}}
        assert service._linkify_mep_names("", mep_data) == ""


# ---------------------------------------------------------------------------
# _linkify_legislation
# ---------------------------------------------------------------------------
class TestLinkifyLegislation:
    """
    Converts legislation acronyms (GDPR, AI Act, CBAM) to EUR-Lex links.

    These tests exercise the live acronyms database
    (backend/knowledge_base/institutions/legislation_acronyms.json).
    They verify behaviour, not specific CELEX numbers, to stay robust
    as the database evolves.
    """

    def test_adds_eurlex_link_for_known_acronym(self, service):
        text = "The GDPR regulates personal data."
        result = service._linkify_legislation(text)
        # Should produce a markdown link to EUR-Lex containing CELEX
        assert "eur-lex.europa.eu" in result
        assert "CELEX:" in result
        # The acronym should now appear inside a markdown link
        assert "[GDPR](" in result

    def test_does_not_double_link_already_linked_acronym(self, service):
        text = "See [GDPR](https://example.com/other) for details."
        result = service._linkify_legislation(text)
        # The pre-existing link should not be broken
        assert "[GDPR](https://example.com/other)" in result

    def test_removes_incorrect_committee_link_for_legislation_acronym(self, service):
        # Claude sometimes wrongly treats legislation acronyms as committee codes.
        # The post-processor should remove the wrong committee link and replace
        # with the correct EUR-Lex link (or leave the bare acronym).
        text = "The [CBAM](https://www.europarl.europa.eu/committees/en/CBAM/home) applies."
        result = service._linkify_legislation(text)
        # Should NOT contain the wrong committee link
        assert "committees/en/CBAM" not in result

    def test_leaves_unknown_acronym_alone(self, service):
        text = "The XYZZZ-ACT is fictional."
        result = service._linkify_legislation(text)
        # Unknown acronym: no link added
        assert "[XYZZZ-ACT]" not in result

    def test_preserves_surrounding_text(self, service):
        text = "Before GDPR content after."
        result = service._linkify_legislation(text)
        assert "Before" in result
        assert "content after" in result

    def test_handles_empty_text(self, service):
        assert service._linkify_legislation("") == ""

    def test_strips_fake_committee_codes(self, service):
        # NZIA is not a real EP committee code.
        # If Claude writes [NZIA](...committees/en/NZIA/home), strip the link.
        text = "The [NZIA](https://www.europarl.europa.eu/committees/en/NZIA/home) targets net-zero."
        result = service._linkify_legislation(text)
        assert "committees/en/NZIA" not in result
        # The acronym text should still be present (link was stripped, text kept)
        assert "NZIA" in result

    def test_preserves_real_committee_links(self, service):
        # ENVI is a real EP committee code - its committee link should survive.
        text = "The [ENVI](https://www.europarl.europa.eu/committees/en/ENVI/home) committee voted."
        result = service._linkify_legislation(text)
        # ENVI committee link should be preserved (it's a real committee)
        assert "committees/en/ENVI" in result


# ---------------------------------------------------------------------------
# _linkify_legislation STEP 0 -- correct a WRONG CELEX the generator emitted
# inline. Regression guard for the 11 June 2026 production bug where a weaker
# open model wrote [Digital Services Act](...CELEX:32023R1201) (an implementing
# regulation) instead of the real DSA (32022R2065). DSA is asserted by exact
# CELEX because it is a marquee law whose number is fixed by CLAUDE.md.
# ---------------------------------------------------------------------------
class TestLinkifyLegislationCelexOverride:
    DSA = "32022R2065"
    WRONG = "32023R1201"

    def _eurlex(self, celex):
        return f"https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{celex}"

    def test_corrects_wrong_inline_celex_for_full_name(self, service):
        text = f"[Digital Services Act]({self._eurlex(self.WRONG)}) governs platforms."
        result = service._linkify_legislation(text)
        assert self.WRONG not in result
        assert self.DSA in result

    def test_corrects_wrong_inline_celex_for_acronym(self, service):
        text = f"The [DSA]({self._eurlex(self.WRONG)}) governs platforms."
        result = service._linkify_legislation(text)
        assert self.WRONG not in result
        assert self.DSA in result

    def test_leaves_correct_inline_celex_untouched(self, service):
        text = f"[Digital Services Act]({self._eurlex(self.DSA)}) governs platforms."
        result = service._linkify_legislation(text)
        assert self.DSA in result
        assert result.count(self.DSA) == 1  # not duplicated

    def test_bare_full_name_links_to_correct_celex(self, service):
        # The DB key "Digital Services Act" must map to the real DSA, not the
        # implementing regulation (the poisoned entry that caused the prod bug).
        result = service._linkify_legislation("The Digital Services Act governs platforms.")
        assert self.WRONG not in result
        assert self.DSA in result

    def test_does_not_touch_unknown_link_text(self, service):
        # An unmapped link text must be left exactly as-is (conservative).
        text = f"[some niche measure]({self._eurlex(self.WRONG)})."
        result = service._linkify_legislation(text)
        assert result == text

    def test_does_not_touch_non_eurlex_domain(self, service):
        text = f"[Digital Services Act](https://example.com/CELEX:{self.WRONG})."
        result = service._linkify_legislation(text)
        assert result == text

    def test_db_has_no_name_celex_conflicts(self):
        # The conflict that caused the prod bug (DSA -> two CELEX) must stay gone.
        import json
        from pathlib import Path
        from collections import defaultdict

        path = (
            Path(__file__).resolve().parent.parent
            / "knowledge_base" / "institutions" / "legislation_acronyms.json"
        )
        db = json.loads(path.read_text(encoding="utf-8"))["acronyms"]
        names = defaultdict(set)
        for key, info in db.items():
            celex = info.get("celex")
            if not celex:
                continue
            names[key.strip().lower()].add(celex)
            full = (info.get("full_name") or "").strip().lower()
            if full:
                names[full].add(celex)
        conflicts = {k: s for k, s in names.items() if len(s) > 1}
        assert conflicts == {}, f"name->CELEX conflicts present: {conflicts}"


# ---------------------------------------------------------------------------
# Safe-by-default rule (11 June 2026): never auto-link an acronym whose DB entry
# is an Implementing/Delegated act. The acronyms DB was bulk auto-ingested and
# mis-keyed popular acronyms onto such instruments (DSA->implementing-reg class,
# plus WEEE, UCITS, FLEGT, ELTIF, ...). _is_linkify_safe_act neutralises the
# whole poisoned long tail deterministically.
# ---------------------------------------------------------------------------
class TestLinkifySafeByDefault:
    def test_helper_rejects_implementing_and_delegated(self):
        from services.ai_service import _is_linkify_safe_act
        assert _is_linkify_safe_act("Regulation (EU) 2022/2065 ... (Digital Services Act)") is True
        assert _is_linkify_safe_act("Commission Implementing Regulation (EU) 2017/699 ...") is False
        assert _is_linkify_safe_act("Commission Delegated Regulation (EU) 2024/911 ...") is False
        assert _is_linkify_safe_act("Council Implementing Decision (EU) 2018/748 ...") is False
        assert _is_linkify_safe_act(None) is True  # absence of marker = treat as base

    def test_poison_acronyms_do_not_linkify(self, service):
        # UCITS/FLEGT/ELTIF entries point at implementing/delegated acts. WEEE did too
        # until 29 Dec 2026; it now names Directive 2012/19/EU, the base act.
        for acr in ("UCITS", "FLEGT", "ELTIF"):
            out = service._linkify_legislation(f"The {acr} framework applies.")
            assert f"[{acr}](" not in out, f"{acr} should not auto-link (non-base act)"

    def test_base_marquee_laws_still_linkify(self, service):
        for acr in ("DSA", "GDPR", "CBAM", "DMA", "WEEE"):
            out = service._linkify_legislation(f"The {acr} framework applies.")
            assert f"[{acr}](" in out and "eur-lex" in out, f"{acr} must still link (base act)"
        assert "CELEX:32012L0019" in service._linkify_legislation("The WEEE framework applies.")

    def test_removed_non_eu_keys_are_gone(self):
        import json
        from pathlib import Path
        path = (
            Path(__file__).resolve().parent.parent
            / "knowledge_base" / "institutions" / "legislation_acronyms.json"
        )
        db = json.loads(path.read_text(encoding="utf-8"))["acronyms"]
        assert "Personal Information Protection Act" not in db
        assert "Renewable Energy Sources Act" not in db
        # IPA II repointed to its base regulation, not the implementing reg.
        assert db["IPA II"]["celex"] == "32014R0231"


class TestSanitiseCelexLinks:
    """_sanitise_celex_links must never delete answer text.

    Regression guard for defect D1 (audit, 25 Aug 2026). The CELEX capture
    group admitted parentheses, so it swallowed a link's own closing bracket
    and ran to the next ")" in the paragraph. Two links in one paragraph
    collapsed into a single match and everything between them was deleted --
    silently, with the second sentence's citation markers grafted onto the
    first, so the output still parsed as valid Markdown. Measured against the
    production corpus: 98 of 589 stored answers would have lost text, 35,060
    characters in total, worst single answer 1,348 characters.

    The first test below is the one that matters: it fails loudly on any
    future regex change that starts eating prose.
    """

    EURLEX = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:"

    def _link(self, label, celex):
        return f"[{label}]({self.EURLEX}{celex})"

    def test_two_links_in_one_paragraph_keep_the_text_between_them(self, service):
        """The D1 case, with a second label that is NOT denylisted.

        The production sentence used [PSP], but that is now stripped by the
        echoed-denylist guard, which would mask what this test is actually
        about: prose between two links surviving. Keep the two concerns apart.
        """
        between = " [2], [3]. Refund duty is owed under "
        text = (
            "Article 5c of "
            + self._link("Regulation (EC) 260/2012", "32024R0886")
            + between
            + self._link("Regulation (EU) 2024/886", "32024R0886")
            + " [1], [3]."
        )
        out = service._sanitise_celex_links(text)
        assert "Refund duty is owed under" in out, "prose between two links was deleted"
        assert out.count("](https://eur-lex") == 2, "two links in, two links out"
        assert out.count("[2], [3]") == 1 and out.count("[1], [3]") == 1

    def test_many_links_in_one_paragraph_lose_nothing(self, service):
        parts = [f"clause {i} " + self._link(f"Act {i}", c) + " ends. "
                 for i, c in enumerate(("32016R0679", "32024R1689", "32017R1980",
                                        "32022R2065", "32023R1542"))]
        text = "".join(parts)
        out = service._sanitise_celex_links(text)
        for i in range(5):
            assert f"clause {i}" in out
        assert out.count("](https://eur-lex") == 5

    def test_link_text_still_overrides_a_contradicting_celex(self, service):
        """The function's actual job must keep working."""
        text = "Article 5c of " + self._link("Regulation (EC) 260/2012", "32024R0886") + "."
        out = service._sanitise_celex_links(text)
        assert "CELEX:32012R0260" in out, "text names 260/2012, so the URL must say so"

    def test_impossible_year_drops_the_link_but_keeps_the_words(self, service):
        text = "The " + self._link("OLAF Regulation", "31073R1999") + " applies."
        out = service._sanitise_celex_links(text)
        assert "OLAF Regulation" in out and "applies" in out
        assert "eur-lex" not in out

    def test_corrigendum_celex_is_still_matched_whole(self, service):
        text = "See " + self._link("GDPR corrigendum", "32016R0679(01)") + " today."
        out = service._sanitise_celex_links(text)
        assert "today" in out
        assert "32016R0679(01)" in out

    def test_url_with_trailing_query_params_survives(self, service):
        text = "[AI Act](" + self.EURLEX + "32024R1689&from=EN) is in force."
        out = service._sanitise_celex_links(text)
        assert "is in force" in out
        assert out.count("](https://eur-lex") == 1

    def test_output_is_never_shorter_unless_a_link_was_dropped(self, service):
        """Blanket guard: the only sanctioned way to lose characters is rule 1."""
        text = (
            "First " + self._link("Regulation (EU) 2024/1689", "32024R1689")
            + " and second " + self._link("Regulation (EU) 2016/679", "32016R0679")
            + " and third " + self._link("Directive (EU) 2015/2366", "32015L2366") + "."
        )
        out = service._sanitise_celex_links(text)
        assert len(out) == len(text), "no link should be dropped here, so length must hold"


class TestAcronymCollisionGuards:
    """Audit defects D2/D3, 25 Aug 2026.

    PSP was confirmed firing in production on 24 Aug in all three payments
    answers, on three different providers, linking "payment service provider"
    to a paralytic-shellfish-poison regulation. It survived the 24 Aug cleanup
    because it genuinely appears inside a real act's title, and it passed both
    existing guards. These tests pin the two remedies: a code denylist for
    acronyms whose entry is accurate but whose common meaning is something
    else, and outright removal for organisation acronyms and State-aid case
    numbers, which per CLAUDE.md must never be in the file at all.
    """

    COLLIDING = ("PSP", "BIT", "CIT", "PES", "PAC", "EEE", "MIT", "SGEI")
    ORGS_AND_JUNK = ("IOC", "WCO", "GRECO", "ICAC", "IPEEC", "IRSG", "GFCM",
                     "WCPFC", "ECSA", "ETSC", "ERAC", "CFSP",
                     "C29/08", "CNU", "EMEF", "SZP", "ZFM")

    def test_colliding_acronyms_never_linkify(self, service):
        for acr in self.COLLIDING:
            out = service._linkify_legislation(f"The {acr} framework applies here.")
            assert f"[{acr}](" not in out, f"{acr} must not auto-link"

    def test_the_production_psp_sentence_stays_clean(self, service):
        """The exact shape that shipped to production on 24 August."""
        out = service._linkify_legislation(
            "Article 5c(8) creates a refund duty on the payer's PSP."
        )
        assert "32017R1980" not in out, "shellfish regulation linked into a payments answer"
        assert "eur-lex" not in out

    def test_organisation_and_junk_keys_are_gone_from_the_file(self):
        import json
        from pathlib import Path
        path = (
            Path(__file__).resolve().parent.parent
            / "knowledge_base" / "institutions" / "legislation_acronyms.json"
        )
        db = json.loads(path.read_text(encoding="utf-8"))["acronyms"]
        for key in self.ORGS_AND_JUNK:
            assert key not in db, f"{key} is an organisation or a case number, not legislation"

    def test_no_organisation_acronym_is_grandfathered(self):
        """One rule, no exceptions (Victor's ruling, 25 Aug 2026).

        CLAUDE.md used to contradict itself: it listed IMO and UNECE among
        acronyms that "must NEVER be added", then said to leave them because
        they point at real Council Decisions. Every organisation removed today
        satisfied that second clause equally, so the exception had to go rather
        than the rule. An organisation is not a law, whatever the decision
        about it happens to be.
        """
        import json
        from pathlib import Path
        path = (
            Path(__file__).resolve().parent.parent
            / "knowledge_base" / "institutions" / "legislation_acronyms.json"
        )
        db = json.loads(path.read_text(encoding="utf-8"))["acronyms"]
        for org in ("IMO", "UNECE", "WTO", "OECD", "NATO", "EFTA", "IMF", "GATT", "EEC"):
            assert org not in db, f"{org} is an organisation or treaty, not legislation"

    def test_marquee_acts_still_linkify(self, service):
        for acr in ("GDPR", "DSA", "CBAM", "DMA"):
            out = service._linkify_legislation(f"The {acr} framework applies.")
            assert f"[{acr}](" in out, f"{acr} must still link"

    def test_an_echoed_denylisted_link_is_stripped(self, service):
        """The denylist guards our linkifier; this guards the generator.

        Three answers carrying [PSP](...32017R1980) are already stored in
        chat_messages, and history is replayed into context, so the model can
        echo one back past a guard that only runs when WE build the link.
        """
        text = ("Article 5c(8) creates a refund duty on the payer's "
                "[PSP](https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:32017R1980)"
                " within the deadline.")
        out = service._sanitise_celex_links(text)
        assert "32017R1980" not in out, "echoed shellfish link survived"
        assert "PSP" in out, "the word itself must be kept"
        assert "within the deadline" in out, "surrounding prose must be kept"

    def test_a_legitimate_acronym_link_is_not_stripped(self, service):
        text = ("The [GDPR](https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:32016R0679)"
                " applies.")
        out = service._sanitise_celex_links(text)
        assert "32016R0679" in out and "](https://eur-lex" in out


class TestBrubruCorpusIsCitable:
    """Audit defect D4, 25 Aug 2026.

    Across every answer since 1 July: 945 web_search, 906 eu_calendar, 202
    beresol_report, 8 committee -- 2,061 citations and not one pointing at the
    555 knowledge guides or the law corpus. The guides were retrieved and
    reached the model; they were simply never emitted as citations, so answers
    credited vendor blogs for Brubru's own work.
    """

    class _Ctx:
        """Minimal stand-in for ContextData; only the fields under test."""
        def __init__(self, **kw):
            for f in ('relevant_documents', 'legislation_details', 'procedure_details',
                      'mep_profiles', 'committee_info', 'recent_rss_entries',
                      'web_search_results', 'beresol_content', 'eu_calendar_events',
                      'internal_knowledge', 'local_eu_laws', 'eprs_publications',
                      'legislative_train_files', 'commission_documents',
                      'public_consultations', 'committee_work_items'):
                setattr(self, f, [])
            self.tender_context = None
            for k, v in kw.items():
                setattr(self, k, v)

    def test_a_retrieved_guide_becomes_a_citation(self, service):
        ctx = self._Ctx(internal_knowledge=[
            {'type': 'guide', 'name': 'eu_payment_services_psd2_psd3',
             'title': 'EU Payment Services Law', 'trigger_matched': True},
        ])
        cites = service._build_citations_from_context(ctx)
        assert len(cites) == 1
        assert cites[0]['type'] == 'knowledge_base'
        assert cites[0]['metadata']['guide'] == 'eu_payment_services_psd2_psd3'
        assert 'brubru.beresol.eu/guides' in cites[0]['url']

    def test_a_retrieved_law_becomes_a_tier_1_citation_with_a_eurlex_url(self, service):
        ctx = self._Ctx(local_eu_laws=[
            {'celex': '32024R0886', 'title': 'Instant Payments Regulation',
             'doc_type': 'Regulation', 'date': '2024-03-13'},
        ])
        cites = service._build_citations_from_context(ctx)
        assert cites[0]['type'] == 'legislation'
        assert cites[0]['source_tier'] == 1, "the legal text is the most authoritative source"
        assert cites[0]['url'].endswith('CELEX:32024R0886')

    def test_our_corpus_outranks_a_blog(self, service):
        ctx = self._Ctx(
            internal_knowledge=[{'type': 'guide', 'name': 'g', 'title': 'Guide'}],
            local_eu_laws=[{'celex': '32016R0679', 'title': 'GDPR'}],
            web_search_results=[{'title': 'Some vendor blog', 'url': 'https://vendor.example'}],
        )
        tiers = {c['type']: c['source_tier'] for c in service._build_citations_from_context(ctx)}
        assert tiers['legislation'] < tiers['web_search']
        assert tiers['knowledge_base'] < tiers['web_search']

    def test_a_law_without_a_celex_gets_no_fabricated_url(self, service):
        ctx = self._Ctx(local_eu_laws=[{'celex': '', 'title': 'Something'}])
        assert service._build_citations_from_context(ctx)[0]['url'] == ''

    def test_ids_stay_sequential_across_all_sources(self, service):
        ctx = self._Ctx(
            internal_knowledge=[{'type': 'guide', 'name': 'g', 'title': 'G'}],
            local_eu_laws=[{'celex': '32016R0679', 'title': 'GDPR'}],
            eprs_publications=[{'title': 'Briefing', 'url': 'https://x'}],
            legislative_train_files=[{'title': 'File', 'url': 'https://y'}],
            web_search_results=[{'title': 'Blog', 'url': 'https://z'}],
        )
        cites = service._build_citations_from_context(ctx)
        assert [c['id'] for c in cites] == list(range(1, len(cites) + 1))
        assert len(cites) == 5


class TestAnswerLanguageSurvivesAnEmptyContext:
    """Audit defect D7, 25 Aug 2026.

    The recency restatement of the answer language was attached only to the
    branch that has a context block. A query retrieving nothing therefore went
    to the model with the language named only in the distant system prompt --
    exactly the arrangement the restatement exists to defeat. The validator
    logged "instructed FR, answer reads as IT" on such a query, four minutes
    after an Italian one on the same provider.
    """

    def test_language_is_restated_when_there_is_no_context(self, service):
        msgs = service._build_messages(
            user_message="Quelle est la position du Conseil sur cette directive?",
            context="", conversation_history=None, documents=None, query_lang="FR",
        )
        assert "French" in msgs[-1]['content']

    def test_language_is_still_restated_when_there_is_context(self, service):
        msgs = service._build_messages(
            user_message="Q?", context="EU CONTEXT HERE",
            conversation_history=None, documents=None, query_lang="IT",
        )
        assert "Italian" in msgs[-1]['content']

    def test_the_reminder_is_the_last_thing_the_model_reads(self, service):
        msgs = service._build_messages(
            user_message="Question?", context="",
            conversation_history=None, documents=None, query_lang="CA",
        )
        assert msgs[-1]['content'].rstrip().endswith("happens to be in.")
        assert "Catalan" in msgs[-1]['content']

    def test_the_user_question_itself_is_not_lost(self, service):
        msgs = service._build_messages(
            user_message="Quina es la posicio del Consell?", context="",
            conversation_history=None, documents=None, query_lang="CA",
        )
        assert "Quina es la posicio del Consell?" in msgs[-1]['content']


class TestVoPGuideDisambiguation:
    """Audit defect D6, 25 Aug 2026.

    Two of three providers described Verification of Payee as verifying the
    payee's IDENTITY. It is a name-to-IBAN match check. The guides were not at
    fault (the word "identity" appeared in none of them), so the remedy is a
    positive contrast line early enough that a provider reading ~30% of the
    injected context still sees it.
    """

    GUIDES = ("eu_payment_services_psd2_psd3", "eu_payment_fraud_consumer_redress")

    @pytest.fixture(scope="class")
    def loader(self):
        from knowledge_base.knowledge_loader import KnowledgeLoader
        ldr = KnowledgeLoader()
        ldr.load_all()
        return ldr

    @pytest.mark.parametrize("guide_id", GUIDES)
    def test_the_contrast_line_is_present(self, loader, guide_id):
        assert "MATCH CHECK" in loader.get_guide(guide_id)

    @pytest.mark.parametrize("guide_id", GUIDES)
    def test_it_sits_in_the_first_tenth_of_the_guide(self, loader, guide_id):
        content = loader.get_guide(guide_id)
        position = content.find("MATCH CHECK") / len(content)
        assert position < 0.10, (
            f"contrast line is {position:.0%} into {guide_id}; Mistral reads "
            f"roughly the first 30% of injected context, so it must be early"
        )

    @pytest.mark.parametrize("guide_id", GUIDES)
    def test_the_guides_never_call_vop_identity_verification(self, loader, guide_id):
        content = loader.get_guide(guide_id).lower()
        for wrong in ("verify the payee's identity", "verifying the payee's identity",
                      "verification of the payee's identity"):
            assert wrong not in content, f"{guide_id} states the obligation wrongly"


class TestCitationOrderingAndBinding:
    """Audit defects D8 and D9, 25 Aug 2026.

    `[N]` markers were bound to nothing. `_strip_orphan_citations` checked only
    `1 <= N <= len(citations)`; the model's numbers came from the per-section
    numbering inside the context block, which restarts at 1 in each section. So
    the `[2]` in an answer and the `[2]` in the rendered footer were unrelated
    things that happened to share a digit.

    Ordering was "whichever loop ran first", which put a vendor blog at [1] and
    the legal text further down. Reordering is only safe BECAUSE the numbering
    is now bound -- these two fixes have to travel together.
    """

    Ctx = TestBrubruCorpusIsCitable._Ctx

    def _mixed(self):
        return self.Ctx(
            web_search_results=[{'title': 'Vendor blog', 'url': 'https://v.example'},
                                {'title': 'Another blog', 'url': 'https://w.example'}],
            eu_calendar_events=[{'title': 'Some meeting', 'source_url': 'https://c.example'}],
            internal_knowledge=[{'type': 'guide', 'name': 'g', 'title': 'A Brubru guide'}],
            local_eu_laws=[{'celex': '32024R0886', 'title': 'Instant Payments Regulation'}],
            legislative_train_files=[{'title': 'A procedure', 'url': 'https://o.example'}],
        )

    def test_the_legal_text_is_cited_first_and_the_blog_last(self, service):
        cites = service._build_citations_from_context(self._mixed())
        assert cites[0]['type'] == 'legislation'
        assert cites[-1]['type'] == 'web_search'

    def test_citations_are_ordered_by_authority(self, service):
        tiers = [c['source_tier'] for c in service._build_citations_from_context(self._mixed())]
        assert tiers == sorted(tiers), "a lower-authority source outranks a higher one"

    def test_ids_are_renumbered_after_sorting(self, service):
        cites = service._build_citations_from_context(self._mixed())
        assert [c['id'] for c in cites] == list(range(1, len(cites) + 1))

    def test_sorting_is_stable_within_a_tier(self, service):
        cites = service._build_citations_from_context(self._mixed())
        blogs = [c['title'] for c in cites if c['type'] == 'web_search']
        assert blogs == ['Vendor blog', 'Another blog'], "gathering order lost within a tier"

    def test_the_model_is_given_the_numbering_it_must_cite_against(self, service):
        cites = service._build_citations_from_context(self._mixed())
        msgs = service._build_messages(
            user_message="Q?", context="CONTEXT", conversation_history=None,
            documents=None, query_lang="EN", citations=cites,
        )
        body = msgs[-1]['content']
        assert "AVAILABLE SOURCES" in body
        for c in cites:
            assert f"[{c['id']}] {c['title']}" in body, f"source {c['id']} not named for the model"
        assert "Do not invent numbers" in body

    def test_no_sources_block_when_there_are_no_citations(self, service):
        msgs = service._build_messages(
            user_message="Q?", context="CONTEXT", conversation_history=None,
            documents=None, query_lang="EN", citations=None,
        )
        assert "AVAILABLE SOURCES" not in msgs[-1]['content']

    def test_a_capped_source_list_does_not_invite_uncited_sources(self, service):
        """
        REVERSED on 27 Aug 2026 (audit P3). This test previously asserted the
        opposite: that the block ends with "(and N further source(s), numbered
        21-N, not listed here)". The reasoning behind that was sound -- a silent
        cap reads as "these are all the sources" -- but the remedy was worse
        than the disease. Naming twenty sources and then telling the model there
        are forty-three more, by number, is an instruction to cite documents it
        has never seen, and it obeyed: the 26 Aug fishing answer held 63
        citations, was shown 20, and cited [60], sourcing a legal definition to
        an unrelated act. `_strip_orphan_citations` passed it because 60 <= 63.

        The invariant now is the honest one: a source is citable only if it was
        named. `_citable_citations()` truncates the array the guard bounds
        against to the same twenty, so the bound can fail again.
        """
        many = self.Ctx(web_search_results=[
            {'title': f'Source {i}', 'url': f'https://x{i}.example'} for i in range(30)
        ])
        cites = service._build_citations_from_context(many)
        block = service._format_sources_block(cites)
        assert "further source(s)" not in block
        assert "not listed here" not in block

        citable = service._citable_citations(cites)
        assert len(citable) == service._MAX_LISTED_SOURCES
        # A marker beyond the named set must now be stripped, not passed.
        assert "[25]" not in service._strip_orphan_citations("Quotas are set [25].", citable)

    def test_the_documents_branch_also_gets_the_numbering(self, service):
        cites = service._build_citations_from_context(self._mixed())
        msgs = service._build_messages(
            user_message="Q?", context="CONTEXT", conversation_history=None,
            documents=[{'type': 'text', 'text': 'a doc'}], query_lang="EN", citations=cites,
        )
        text_blocks = [b['text'] for b in msgs[-1]['content'] if b.get('type') == 'text']
        assert any("AVAILABLE SOURCES" in t for t in text_blocks)

    def test_every_new_source_reads_the_keys_its_fetcher_actually_writes(self, service):
        """Guessing conventional key names shipped 10 citations reading 'Untitled'.

        Caught by a live probe against production on 25 Aug 2026, and only
        because ordering had just promoted OEIL above web search, which put the
        broken ones at [1]. These shapes are copied from the fetchers in
        context_builder.py -- if a fetcher renames a key, this fails rather
        than silently degrading to 'Untitled' with no link.
        """
        ctx = TestBrubruCorpusIsCitable._Ctx(
            legislative_train_files=[{
                'file_title': 'Payment Services Regulation',
                'oeil_ref': '2023/0209(COD)', 'current_status': 'ongoing',
                'train_name': 'OEIL',
            }],
            commission_documents=[{
                'title': 'A Commission proposal', 'portal_url': 'https://ec.example',
                'reference': 'COM(2026)1', 'publication_date': '2026-01-01',
                'dg_responsible': 'FISMA',
            }],
            public_consultations=[{
                'title': 'A consultation', 'portal_url': 'https://hys.example',
                'end_date': '2026-09-01', 'status': 'OPEN', 'dg_responsible': 'ENV',
            }],
            committee_work_items=[{
                'title': 'Committee work', 'ep_page_url': 'https://ep.example',
                'committee': 'ECON', 'reference': 'X',
            }],
            eprs_publications=[{
                'title': 'A briefing', 'publication_url': 'https://eprs.example',
                'reference': 'PE 1',
            }],
        )
        cites = service._build_citations_from_context(ctx)
        assert len(cites) == 5
        for c in cites:
            assert c['title'] not in ('', 'Untitled'), f"{c['type']} title not resolved"
            assert c['url'], f"{c['type']} has no URL"

    def test_a_train_file_without_a_title_falls_back_to_its_reference(self, service):
        ctx = TestBrubruCorpusIsCitable._Ctx(legislative_train_files=[
            {'file_title': '', 'oeil_ref': '2024/0999(COD)'},
        ])
        c = service._build_citations_from_context(ctx)[0]
        assert '2024/0999(COD)' in c['title'], "a bare reference beats the word Untitled"
        assert 'oeil' in c['url'] and 'procedure-file' in c['url']

    def test_a_eurlex_sourced_file_falls_back_to_its_celex_link(self, service):
        """EUR-Lex-sourced carriages carry no OEIL procedure ref at all, so the
        OEIL builder correctly returns nothing and four citations shipped
        linkless in a live answer (25 Aug 2026). They do carry a CELEX."""
        ctx = TestBrubruCorpusIsCitable._Ctx(legislative_train_files=[
            {'file_title': 'A Council Decision', 'oeil_ref': '',
             'celex_numbers': ['52026PC0321'], 'train_name': 'EUR-Lex'},
        ])
        c = service._build_citations_from_context(ctx)[0]
        assert c['url'].endswith('CELEX:52026PC0321')
        assert c['metadata']['celex'] == '52026PC0321'

    def test_the_oeil_reference_still_wins_when_present(self, service):
        ctx = TestBrubruCorpusIsCitable._Ctx(legislative_train_files=[
            {'file_title': 'PSR', 'oeil_ref': '2023/0209(COD)',
             'celex_numbers': ['52023PC0367']},
        ])
        c = service._build_citations_from_context(ctx)[0]
        assert 'procedure-file' in c['url'], "a real procedure ref beats the CELEX fallback"

    def test_no_link_is_invented_when_there_is_nothing_to_link_to(self, service):
        ctx = TestBrubruCorpusIsCitable._Ctx(legislative_train_files=[
            {'file_title': 'Neither', 'oeil_ref': '', 'celex_numbers': []},
        ])
        assert service._build_citations_from_context(ctx)[0]['url'] == ''


# ---------------------------------------------------------------------------
# _linkify_references -- the SUFFIX act-citation form
#
# Audit of 11 September 2026. Chat was asked which directives the Public
# Procurement Act repeals. It named the right three and then invented all three
# links: CELEX:32023L2014, CELEX:32024L2014, CELEX:32025L2014, the year and the
# number transposed. The linkifier only ever matched the parenthesised form
# "Directive (EU) 2024/1760", so for "Directive 2014/24/EU" it built nothing and
# the model filled the silence.
#
# Verified against Cellar before the fix shipped: the three generated below
# answer HTTP 400 (the resource exists, the Accept header is the quarrel) while
# the two the model invented answer HTTP 404.
# ---------------------------------------------------------------------------
class TestLinkifySuffixActForm:

    def _celex(self, service, text):
        return re.findall(r'CELEX:([0-9A-Z]+)',
                          service._linkify_references(text, context_str=""))

    def test_the_three_directives_the_model_got_wrong(self, service):
        text = ("The Act repeals Directive 2014/23/EU, Directive 2014/24/EU "
                "and Directive 2014/25/EU.")
        assert self._celex(service, text) == ['32014L0023', '32014L0024', '32014L0025']

    def test_the_parenthesised_form_is_untouched_by_the_addition(self, service):
        text = "Directive (EU) 2024/1760 and Regulation (EU) 2022/1031."
        assert self._celex(service, text) == ['32024L1760', '32022R1031']

    @pytest.mark.parametrize("text,expected", [
        ("Directiva 2014/24/UE", '32014L0024'),
        ("Richtlijn 2014/24/EU", '32014L0024'),
        ("Direttiva 2014/24/UE", '32014L0024'),
        ("Directive 2009/28/EC", '32009L0028'),
        ("Decision 2010/87/EU", '32010D0087'),
        ("Regulation 2018/1999/EU", '32018R1999'),
    ])
    def test_every_language_and_act_kind(self, service, text, expected):
        assert self._celex(service, text) == [expected]

    def test_the_old_number_first_form_is_left_alone(self, service):
        """"Regulation (EC) No 1049/2001" is NUMBER/year, the reverse order.
        Linking it with the same rule would produce CELEX:31049R2001. The
        suffix regex requires a trailing treaty suffix precisely so it cannot
        reach this form."""
        assert self._celex(service, "Regulation (EC) No 1049/2001 on access") == []

    def test_a_bare_year_pair_is_not_an_act(self, service):
        assert self._celex(service, "the 2014/24 budget line") == []

    def test_an_existing_link_is_not_nested(self, service):
        text = "See [Directive 2014/24/EU](https://example.org/x) already."
        out = service._linkify_references(text, context_str="")
        assert out == text


# ---------------------------------------------------------------------------
# 4 December 2026: what the local probes of the 4 Dec news round showed
# ---------------------------------------------------------------------------
_EL = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:"


class TestLinkTextNamesAnotherDocument:
    @pytest.mark.parametrize("label,target,want", [
        ("CELEX: 52026PC0651", "52026PC1166", "52026PC0651"),
        ("COM(2026) 651", "52026PC1166", "52026PC0651"),
        ("COM(2026) 651 final", "52026PC1166", "52026PC0651"),
        # already right, or not a claim about one document: unchanged
        ("CELEX: 52026PC1166", "52026PC1166", "52026PC1166"),
        ("COM(2026) 1166", "52026PC1166", "52026PC1166"),
        ("ERA Act", "52026PC1166", "52026PC1166"),
        ("COM(2026) 1166 and COM(2026) 651", "52026PC1166", "52026PC1166"),
        ("02016R0679", "02016R0679-20160504", "02016R0679-20160504"),
        # a law whose label names the proposal it came from keeps the law's link
        ("COM(2021) 206", "32024R1689", "32024R1689"),
    ])
    def test_link(self, service, label, target, want):
        out = service._sanitise_celex_links(f"See [{label}]({_EL}{target}).")
        assert out == f"See [{label}]({_EL}{want})."


class TestDoublePossessive:
    def test_no_my_my(self, service):
        assert service._correct_invented_features("en la sección de My My EU Bubble.") == "en la sección de My EU Bubble."

    def test_real_names_survive(self, service):
        for t in ("My Tracked Files (My EU Bubble)", "My EU Bubble > Mis expedientes en seguimiento", "Open My EU Bubble."):
            assert service._correct_invented_features(t) == t
