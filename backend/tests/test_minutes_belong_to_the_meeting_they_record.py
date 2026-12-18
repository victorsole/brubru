"""Minutes attach to the meeting they record, not to the one that approved them (18 Dec 2026)."""
import pathlib
import sys

_REPO_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
sys.path.insert(0, _REPO_ROOT + "/backend")

import pytest  # noqa: E402
from services.linking import emeeting_links as links  # noqa: E402


@pytest.mark.parametrize("title,code,expected", [
    ("Committee meeting of BUDG of Monday, 28 September 2026", "BUDG", [("BUDG", "2026-09-28")]),
    ("Committee meeting of INTA from Wednesday, 4 November 2026 to Thursday, 5 November 2026", "INTA",
     [("INTA", "2026-11-04"), ("INTA", "2026-11-05")]),
    ("Joint committee procedure (Rule 59) of BUDG, CONT of Monday, 19 October 2026", "BUDG",
     [("BUDG", "2026-10-19"), ("CONT", "2026-10-19")]),
    ("1349795", "ENVI", []),
    (None, "ENVI", []),
    ("Committee meeting of EMPL of Monday, 31 September 2026", "EMPL", []),
])
def test_the_title_names_the_meeting(title, code, expected):
    assert links.meetings_minuted(title, code) == expected


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _Db:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, *_a, **_k):
        return _Rows(self._rows)

    def rollback(self):
        raise AssertionError("the query failed")


def _row(title, pdf, day="2026-11-04", item="Adoption of minutes"):
    return {"committee_code": "BUDG", "meeting_date": day, "item_title": item, "title": title,
            "pdf_url": pdf, "source_url": None}


def test_minutes_are_filed_once_under_the_meeting_they_record():
    title = "Committee meeting of BUDG of Monday, 28 September 2026"
    out = links.docs_by_committee_date(_Db([
        _row(title, "https://ep/PV/2026/11-04/1.pdf"), _row(title, "https://ep/PV/2026/11-12/1.pdf"),
        _row("1349795", "https://ep/PV/2026/11-04/2.pdf")]), "minutes")
    assert list(out) == [("BUDG", "2026-09-28")]
    (doc,) = out[("BUDG", "2026-09-28")]
    assert doc["meeting_date"] == "2026-09-28" and doc["approved_on"] == "2026-11-04"


def test_agendas_keep_their_own_date():
    out = links.docs_by_committee_date(_Db([_row("Draft agenda of 28 September 2026", "a.pdf", item=None)]), "agenda")
    assert list(out) == [("BUDG", "2026-11-04")]
    assert "approved_on" not in out[("BUDG", "2026-11-04")][0]
