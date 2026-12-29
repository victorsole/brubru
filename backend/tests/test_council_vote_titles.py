"""B188: a Council vote row holds the act's name, not the note's heading."""
from datetime import date
from types import SimpleNamespace

import pytest

from scripts import repair_council_vote_titles as repair
from services.scrapers import council_vote_titles as titles

BULLET = ("• Voting result - DIRECTIVE OF THE EUROPEAN PARLIAMENT AND OF THE COUNCIL amending "
          "Directives 2014/65/EU and (EU) 2022/2557 as regards small and medium -sized enterprises "
          "to small mid -cap enterprises • Adoption of the legislative act • 4221st meeting of the "
          "COUNCIL OF THE EUROPEAN UNION (Environment), 11 December 2026, Brussels The outcome of "
          "voting on the abovementioned legislative act is attached to this note.")
WRITTEN = ("Council of the European Union Brussels, 2 July 2026 (OR. en) 11513 /26 Interinstitutional "
           "File: 2025/0429 (COD) NOTE From: General Secretariat of the Council To: Delegations "
           "Subject: Voting result Position of the Council at first reading with a view to the adoption "
           "of a REGULATION OF THE EUROPEAN PARLIAMENT AND OF THE COUNCIL on a temporary derogation from "
           "Directive 2002/58/EC - Adoption of the Council's position at first reading - Outcome of the "
           "written procedure completed on 2 July 2026")
BUDGET = ("Voting result - Joint text on the general budget of the European Union for 2027 - Approval "
          "- 4213th meeting of the COUNCIL OF THE EUROPEAN UNION (Agriculture and Fisheries) "
          "23 November 2026, Brussels")
NESTED = ("4214th meeting of the Council of the European Union (Transport, Telecommunications and "
          "Energy Council (Transport)), 30 November 2026, Brussels")


@pytest.mark.parametrize("note, name", [
    (BULLET, "Directive amending Directives 2014/65/EU and (EU) 2022/2557 as regards small and "
             "medium-sized enterprises to small mid-cap enterprises"),
    (WRITTEN, "Regulation on a temporary derogation from Directive 2002/58/EC"),
    (BUDGET, "Joint text on the general budget of the European Union for 2027"),
    ("COUNCIL DIRECTIVE amending Directive 2006/112/EC ■ Adoption of the legislative act ■",
     "Council Directive amending Directive 2006/112/EC"),
    ("Regulation on carbon removals ‒ Adoption of the legislative act ‒", "Regulation on carbon removals"),
    # The other direction: a name that is already clean stays whole, dashes and all.
    ("Regulation on the EU - Mercosur Partnership Agreement",
     "Regulation on the EU - Mercosur Partnership Agreement"),
    ("Directive on the adoption of children and the approval of vehicles",
     "Directive on the adoption of children and the approval of vehicles"),
    ("Regulation on the outcome of public meetings",
     "Regulation on the outcome of public meetings"),
])
def test_note_title_is_the_act_name_only(note, name):
    assert titles.note_act_title(note) == name


@pytest.mark.parametrize("junk", [
    '"> Interinstitutional file: 2025/0429(COD) Subject matters: INF, VOTE <li class="',
    "Council of the European Union Brussels, 2 July 2026 (OR. en) NOTE To: Delegations",
    "Voting result", "", "\"><li class=\"ecl-item\">",
])
def test_a_page_with_no_heading_gives_no_title(junk):
    assert titles.note_act_title(junk) is None


def test_the_tracker_short_name_is_used_only_when_it_names_the_same_act():
    chemicals = "REGULATION OF THE EUROPEAN PARLIAMENT AND OF THE COUNCIL on chemical products"
    wrong = "CO2 emission performance standards for new light duty vehicles"
    assert titles.readable_title(chemicals, wrong, "2025/0531(COD)") == "Regulation on chemical products"
    assert titles.readable_title(chemicals, "Simplification of chemical products", "2025/0531(COD)") \
        == "Simplification of chemical products"
    assert titles.readable_title(BUDGET, "General budget 2027", "2026/0196(BUD)") \
        == "Joint text on the general budget of the European Union for 2027"
    assert titles.readable_title("", "Proposal establishing an EU talent pool", None) \
        == "Establishing an EU talent pool"


def test_meeting_configuration_and_day():
    assert titles.meeting(NESTED) == ("4214", "Transport, Telecommunications and Energy Council (Transport)")
    assert titles.vote_day(NESTED) == date(2026, 11, 30)
    assert titles.vote_day(WRITTEN) == date(2026, 7, 2)
    two_days = "meeting of the COUNCIL OF THE EUROPEAN UNION (Education) 11-12 May 2026"
    assert titles.vote_day(two_days) == date(2026, 5, 11)
    # ST-16921 (plant reproductive material): the press release is dated the first day.
    assert titles.vote_day("4219th meeting of the Council of the European Union (Employment, Social "
                           "Policy, Health and Consumer Affairs), 7 and 8 December 2026, Brussels") == date(2026, 12, 7)
    assert titles.vote_day("meeting of the Council (Environment), 30 November and 1 December 2026") == date(2026, 11, 30)
    assert titles.vote_day("no meeting here, 3 May 2026") is None


def test_the_repair_fills_the_fragment_row_and_touches_no_count():
    row = {"vote_key": "council-ST-11513-2026-INIT", "title": '"> Interinstitutional file: 2025/0429',
           "subject": None, "vote_date": None, "sitting_date": None, "procedure_ref": "2025/0429(COD)",
           "sheet_title": "Voting result", "body": WRITTEN,
           "published_date": SimpleNamespace(date=lambda: date(2026, 7, 2)),
           "short_title": "Temporary derogation from the ePrivacy Directive 2002/58/EC"}
    new = repair.repaired(row)
    assert new["title"] == "Temporary derogation from the ePrivacy Directive 2002/58/EC"
    assert new["vote_date"] == new["sitting_date"] == date(2026, 7, 2)
    assert "votes_" not in repair._UPDATE and "country_breakdown" not in repair._UPDATE


def test_a_short_name_that_shares_under_half_its_words_is_not_used():
    """ST-9742: the tracker name is right but shares 2 of its 12 words with the note's."""
    note = ("COUNCIL DECISION amending the Act concerning the election of the members of the European "
            "Parliament by direct universal suffrage, annexed to Council Decision 76/787/ECSC, EEC, "
            "Euratom of 20 September 1976")
    short = ("Amendment of the European Electoral Act allowing Members to vote in plenary by proxy "
             "voting during pregnancy and after giving birth")
    assert titles._stems(short) & titles._stems(note)            # something is shared
    assert not titles.names_the_same_act(short, note)
    assert titles.readable_title(note, short, "2025/0900(APP)").startswith("Council Decision amending the Act")


@pytest.mark.parametrize("split, whole", [
    ("Regulation amending Regulation (EU) 20 17/625", "Regulation amending Regulation (EU) 2017/625"),
    ("Regulation laying down (EU) 20 22/2056", "Regulation laying down (EU) 2022/2056"),
    ("Regulation amending Regulation (EU) 2017/ 1132", "Regulation amending Regulation (EU) 2017/1132"),
    ("Regulation amending Regulation (EU) 2019 /818", "Regulation amending Regulation (EU) 2019/818"),
    ("Council Directive repealing Directives 20 09/43/EC", "Council Directive repealing Directives 2009/43/EC"),
])
def test_a_split_act_number_is_joined(split, whole):
    assert titles.note_act_title(split) == whole


@pytest.mark.parametrize("name", [
    "Regulation (EU) 2017/625 and Regulation (EU) No 883/2004",
    "Decision on the 2021 / 2022 marketing year",
    "Regulation for the 20 1/2 tonne class",            # no act number introduces it
    "Protocol No 37 1/2 on coal",                       # joined it would be no year
    "Regulation amending Annex 20 17/3",                # not after words that introduce a number
    "Directive 2009/43/EC 20 of the Council",
    "Regulation No 20 1/2013 on transport",             # three digits together, not a year
])
def test_no_real_space_is_taken_out(name):
    assert titles.note_act_title(name) == name
