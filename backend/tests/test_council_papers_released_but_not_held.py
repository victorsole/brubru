"""O272 (16 Dec 2026): Council meeting papers the register served that /council-meetings did not show.

Three causes, each measured on 16 Dec:
  1. The gap pass split the recent window in thirds by the UTC hour (B049): after the clocks went
     back on 25 Oct the three daily runs asked thirds 1, 1 and 2, so numbers divisible by three
     were never asked again. ECOFIN's 11 December agenda (ST 16824/26) and list of 'A' items
     (ST 16542/26) were among 90 such ST documents in the window. Tested with the dispatcher's
     real hours in test_discover_council_documents_finds_what_it_passed.py.
  2. A meeting across two months, "30 November and 1 December 2026", was read as 1 December,
     so the Transport Council of 30 November showed under the Telecommunications day.
  3. 21 papers stored before 28 Sep by the listing route carried titles in another form
     ("COUNCIL OF THE EUROPEAN UNION (General Affairs) Also available in: ...") that the route
     does not read: the 22 September GAC and 29 June EPSCO agendas among them.
"""
from __future__ import annotations

import pathlib
import sys
from datetime import date
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from api.v1 import _council_meetings_from_register as reg  # noqa: E402
from scripts import discover_council_documents as job  # noqa: E402

# The heading of ST 16109/26 as stored (PDF text, spaces as extracted).
TTE = ("16109/26 1 GIP.CRP1 EN Council of the European Union Brussels, 27 November 2026 (OR. en ) 16109 /26 "
       "OJ CONS 68 TRANS 732 TELECOM 570 ENER 785 PARLNAT PROVISIONAL AGENDA COUNCIL OF THE EUROPEAN UNION "
       "(Transport , Telecommunications and Energy) Europa building, Brussels 30 November and 1 December 2026 "
       "(10:00, 09:30) Format : 2+2 (+2 in listening room) MEETING ON MONDAY 30 NOVEMBER 2026 (10:00) "
       "1. Adoption of the agenda")
# ST 10825/26, stored on 27 Aug under the listing route's title.
EPSCO = ("10825/26 1 GIP.COR1 EN Council of the European Union Brussels, 26 June 2026 (OR. en ) 10825 /26 OJ CONS 40 "
         "PROVISIONAL AGENDA COUNCIL OF THE EUROPEAN UNION (Employment , Social Policy , Health and Consumer Affairs) "
         "ECCL, Luxembourg 29 June 2026 (09:30) Format : 2+2 1. Adoption of the agenda")
JHA = ("Brussels, 30 September 2026 PROVISIONAL AGENDA COUNCIL OF THE EUROPEAN UNION (Justice and Home Affairs) "
       "Justus Lipsius building, Brussels 1 and 2 October 2026 (10:00)")
NEW_YEAR = ("Brussels, 20 December 2026 PROVISIONAL AGENDA COUNCIL OF THE EUROPEAN UNION (General Affairs) "
            "Europa building, Brussels 31 December and 1 January 2027 (10:00)")
WORKING_PARTY = ("CM 4007/26 Brussels, 4 September 2026 ANTICI NOTICE OF MEETING AND PROVISIONAL AGENDA Meeting of "
                 "the Antici Group Justus Lipsius building, Brussels 7 September 2026 (17:00)")


@pytest.mark.parametrize("ref, body, title, meeting", [
    ("ST-16109-2026-INIT", TTE,
     "Provisional agenda: Council (Transport, Telecommunications and Energy), 30 November and 1 December 2026",
     date(2026, 11, 30)),
    ("ST-10825-2026-INIT", EPSCO,
     "Provisional agenda: Council (Employment, Social Policy, Health and Consumer Affairs), 29 June 2026",
     date(2026, 6, 29)),
    ("CM-4127-2026-INIT", JHA, "Provisional agenda: Council (Justice and Home Affairs), 1 and 2 October 2026",
     date(2026, 10, 1)),
    ("ST-1-2027-INIT", NEW_YEAR, "Provisional agenda: Council (General Affairs), 31 December and 1 January 2027",
     date(2026, 12, 31)),
])
def test_the_heading_gives_the_first_day_and_the_whole_span(ref, body, title, meeting):
    m = job.parse(ref, body)
    assert (m["title"], m["meeting_date"]) == (title, meeting)


def _paper(ref, title, meeting_day):
    m = reg._TITLE_RE.match(title)
    code, part, display = reg.configuration(m.group(2))
    return reg.Paper(id=ref, external_id=ref, kind=m.group(1), title=title, url=None, document_date=None,
                     meeting_date=date.fromisoformat(meeting_day), when_text=(m.group(3) or "").strip() or None,
                     code=code, part=part, display=display, created_at=None, updated=None)


@pytest.mark.parametrize("when, first, last", [
    ("30 November and 1 December 2026", "2026-11-30", "2026-12-01"),
    ("4 and 5 June 2026", "2026-06-04", "2026-06-05"),
    ("11 December 2026", "2026-12-11", "2026-12-11"),
    ("31 December and 1 January 2027", "2026-12-31", "2027-01-01"),
    ("1 and 30 June 2026", "2026-06-01", "2026-06-01"),          # not a meeting's span: ignored
])
def test_a_meeting_lasts_to_the_last_day_its_agenda_names(when, first, last):
    p = _paper("ST-1-2026-INIT", f"Provisional agenda: Council (General Affairs), {when}", first)
    assert p.last_day == date.fromisoformat(last)


def test_the_transport_council_across_two_months_is_one_meeting_from_30_november():
    tte = "Council (Transport, Telecommunications and Energy), 30 November and 1 December 2026"
    papers = [_paper("ST-16109-2026-INIT", f"Provisional agenda: {tte}", "2026-11-30"),
              _paper("ST-16249-2026-INIT", f"List of 'A' items: {tte}", "2026-11-30"),
              _paper("ST-17000-2026-INIT", "Draft minutes: Council (Transport, Telecommunications and Energy), "
                                           "1 December 2026", "2026-12-01")]
    meetings = reg.group_meetings(papers)
    assert [(m.start, m.end, len(m.papers)) for m in meetings] == [(date(2026, 11, 30), date(2026, 12, 1), 3)]
    assert meetings[0].title.endswith("30 November and 1 December 2026")


def test_the_reparse_pattern_is_the_routes_own():
    assert job.COUNCIL_PAPER_TITLE == reg._SQL_TITLE


class _Engine:
    """Answers reparse_stored's one read and records its writes."""

    def __init__(self, rows):
        self.rows, self.writes = rows, []

    def connect(self):
        return self

    def begin(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, stmt, params=None):
        if str(stmt).lstrip().startswith("UPDATE"):
            self.writes.append(params)
            return None
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: self.rows))


def _row(ref, title, meeting, head):
    return {"id": ref.lower(), "external_id": ref, "title": title, "meeting_date": meeting, "head": head}


ROWS = [
    _row("ST-10825-2026-INIT", "COUNCIL OF THE EUROPEAN UNION (Employment, Social Policy, Health and Consumer Affairs) "
         "Also available in: BG CS", "2026-06-29", EPSCO),
    _row("ST-16109-2026-INIT", "Provisional agenda: Council (Transport, Telecommunications and Energy), 1 December 2026",
         "2026-12-01", TTE),
    _row("CM-4127-2026-INIT", "Provisional agenda: Council (Justice and Home Affairs), 1 and 2 October 2026",
         "2026-10-01", JHA),                                   # already right: untouched
    _row("CM-4007-2026-INIT", "COUNCIL OF THE EUROPEAN UNION (sic) listing title", "2026-09-07",
         WORKING_PARTY),                                       # no Council heading: never re-titled
]


def test_reparse_changes_only_papers_whose_council_heading_differs():
    eng = _Engine(ROWS)
    changes = job.reparse_stored(eng, apply=True)
    assert [(c[1], c[3], c[5]) for c in changes] == [
        ("ST-10825-2026-INIT",
         "Provisional agenda: Council (Employment, Social Policy, Health and Consumer Affairs), 29 June 2026",
         "2026-06-29"),
        ("ST-16109-2026-INIT",
         "Provisional agenda: Council (Transport, Telecommunications and Energy), 30 November and 1 December 2026",
         "2026-11-30"),
    ]
    assert [w["id"] for w in eng.writes] == ["st-10825-2026-init", "st-16109-2026-init"]
    assert eng.writes[1]["m"] == "2026-11-30"


def test_reparse_keeps_a_stored_meeting_date_the_text_does_not_give():
    row = _row("ST-1-2026-INIT", "Provisional agenda: Council (General Affairs)", "2026-09-22",
               "PROVISIONAL AGENDA COUNCIL OF THE EUROPEAN UNION (General Affairs) Europa building")
    changes = job.reparse_stored(_Engine([row]), apply=False)
    assert changes == []          # same title, no date in the text: nothing to change, nothing erased


def test_reparse_dry_run_writes_nothing():
    eng = _Engine(ROWS)
    assert len(job.reparse_stored(eng, apply=False)) == 2
    assert eng.writes == []
