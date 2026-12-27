"""Minutes eMeeting lists and the committee pages never gave: added, dated by their own meeting,
with no existing row touched."""
from datetime import datetime

from scripts import sync_committee_minutes_emeeting as job

LISTED = [
    ("AFET", "PE797.576", "Extraordinary meeting of AFET of Wednesday, 4 November 2026", "u1"),
    ("AFET", "PE797.576", "Extraordinary meeting of AFET of Wednesday, 4 November 2026", "u1-again"),
    ("BUDG", "PE797.593", "Committee meeting of BUDG from Wednesday, 4 November 2026 to Thursday, 5 November 2026", "u2"),
    ("DEVE", "PE791.000", "Committee meeting of DEVE of Monday, 13 July 2026", "u3"),
    ("AFET", "PE797.999", "Committee meeting of AFET of Wednesday, 4 November 2026", "u4"),
    ("ECON", "PE700.000", "Committee meeting of ECON of Monday, 3 April 2023", "u5"),
    ("ECON", "PE797.001", "Committee meeting of ECON", "u6"),
]
HELD = [("DEVE", "PE791.000v01-00", datetime(2026, 7, 13))]


def test_only_missing_minutes_are_planned_one_per_committee_and_day():
    rows, skipped = job.plan(LISTED, HELD)
    assert [(r["code"], r["pe"]) for r in rows] == [("AFET", "PE797.576"), ("BUDG", "PE797.593")]
    assert rows[0]["day"] == datetime(2026, 11, 4) and rows[1]["day_end"] == datetime(2026, 11, 5)
    assert rows[0]["title"] == "MINUTES - Wednesday, 4 November 2026"
    assert skipped["held"] == 1 and skipped["older"] == 1
    assert skipped["no_date"] == ["ECON PE797.001"] and len(skipped["same_day"]) == 1


class Conn:
    def __init__(self, listed, held):
        self.listed, self.held, self.inserted, self.committed = listed, held, [], False

    def execute(self, stmt, params=None):
        if stmt is job.LISTED or stmt is job.HELD:
            rows = self.listed if stmt is job.LISTED else self.held
            return type("R", (), {"fetchall": lambda _: rows})()
        self.inserted.append(params["pe"])

    def commit(self):
        self.committed = True


def test_dry_run_writes_nothing_apply_inserts_and_an_empty_list_fails():
    dry = Conn(LISTED, HELD)
    assert job.run(dry, False) == 0 and dry.inserted == [] and not dry.committed
    wet = Conn(LISTED, HELD)
    assert job.run(wet, True) == 0 and wet.inserted == ["PE797.576", "PE797.593"] and wet.committed
    assert job.run(Conn([], HELD), False) == 1
