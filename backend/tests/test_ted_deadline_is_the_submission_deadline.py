"""B246: a TED notice's deadline is its submission deadline, never the search answer's `DD`."""
from collections import namedtuple
from datetime import datetime, timezone

import pytest

from scripts import rederive_ted_deadlines as job
from scripts.fetch_tenders import TenderFetcher
from services.tenders.search_fields import FIELDS, deadlines, from_search

# 617628-2026 and 885012-2026 as TED's search answered them on 30 Dec 2026.
CALL = {"publication-number": "617628-2026", "DD": ["2026-09-01T09:00:00+02:00"],
        "DT": ["2026-09-07T09:30:00+02:00"], "deadline-receipt-tender-date-lot": ["2026-09-07+02:00"],
        "deadline-receipt-tender-time-lot": ["09:30:00+02:00"]}
RESTRICTED = {"publication-number": "885012-2026", "DD": ["2027-01-08T14:00:00Z"], "DT": ["2027-01-21T08:00:00Z"],
              "deadline-receipt-request-date-lot": ["2027-01-21Z"], "deadline-receipt-request-time-lot": ["08:00:00Z"]}


def _at(text):
    return datetime.fromisoformat(text)


@pytest.mark.parametrize("notice, deadline", [
    (CALL, "2026-09-07T09:30:00+02:00"), (RESTRICTED, "2027-01-21T08:00:00+00:00"),
    ({"DD": RESTRICTED["DD"], "DT": RESTRICTED["DT"]}, "2027-01-21T08:00:00+00:00"),
    ({k: v for k, v in RESTRICTED.items() if k != "DT"}, "2027-01-21T08:00:00+00:00")])
def test_the_search_answer_gives_the_submission_deadline(notice, deadline):
    assert from_search(notice)["submission_deadline"] == _at(deadline)


def test_dd_alone_is_no_deadline_and_the_request_fields_are_asked_for():
    assert "submission_deadline" not in from_search({"DD": ["2027-01-08T14:00:00Z"]})
    assert {"DT", "deadline-receipt-request-date-lot", "deadline-receipt-request-time-lot"} <= set(FIELDS)


@pytest.mark.parametrize("notice, deadline", [(CALL, "2026-09-07T09:30:00+02:00"),
                                              (RESTRICTED, "2027-01-21T08:00:00+00:00"),
                                              ({"DD": CALL["DD"]}, None)])
def test_the_daily_fetch_stores_it(notice, deadline):
    fetcher = TenderFetcher.__new__(TenderFetcher)
    fetcher.all_notices, fetcher.parser = False, None
    fetcher._calculate_sme_score = lambda tender, parsed: {}
    tender = fetcher._create_tender({**notice, "PD": "2026-09-08"}, None)
    assert tender.submission_deadline == (_at(deadline) if deadline else None)


Row = namedtuple("Row", "pub deadline status form_type")


def test_the_rederive_compares_and_says_which_status_moves():
    now = _at("2026-12-30T00:00:00+00:00")
    lots = {"deadline-receipt-tender-date-lot": ["2027-02-01+00:00", "2027-03-01+00:00"]}
    rows = [Row("617628-2026", _at("2026-09-01T07:00:00+00:00"), "closed", "competition"),
            Row("885012-2026", _at("2027-01-08T14:00:00+00:00"), "open", "competition"),
            Row("late", _at("2026-12-01T00:00:00+00:00"), "closed", "competition"),
            Row("lot", _at("2027-03-01T23:59:59+00:00"), "open", "competition"),
            Row("none", _at("2027-01-08T14:00:00+00:00"), "open", "competition"),
            Row("gone", now, "open", "competition"),
            Row("extended", _at("2027-03-01T00:00:00+00:00"), "open", "competition")]
    notices = {"617628-2026": CALL, "885012-2026": RESTRICTED,
               "late": {"deadline-receipt-tender-date-lot": ["2027-01-15+00:00"]}, "lot": lots,
               "extended": {"deadline-receipt-tender-date-lot": ["2027-02-01+00:00"]},
               "none": {"DD": ["2027-01-08T14:00:00Z"]}}
    changes, counts = job.compare(rows, notices, now)
    assert [c["pub"] for c in changes] == ["617628-2026", "885012-2026", "late"]
    assert [c["will"] for c in changes] == ["closed", "open", "open"]
    assert counts["same"] == 1 and counts["differ"] == 4 and counts["stored_later_left_alone"] == 1 and counts["stored_is_dd"] == 2
    assert counts["status closed to open"] == 1 and counts["not_answered"] == 1
    assert counts["ted_states_none"] == counts["ted_states_none_and_stored_is_dd"] == 1


@pytest.mark.parametrize("args, wrote", [([], False), (["--apply", "--backup", "{tmp}"], True)])
def test_a_dry_run_writes_nothing_and_an_apply_needs_a_backup(monkeypatch, tmp_path, args, wrote):
    row = Row("617628-2026", _at("2026-09-01T07:00:00+00:00"), "closed", "competition")
    written = []
    monkeypatch.setattr(job, "read_stored", lambda since: [row])
    monkeypatch.setattr(job, "ask", lambda session, numbers: {row.pub: CALL})
    monkeypatch.setattr(job, "write", lambda changes, backup: written.append(changes) or len(changes))
    monkeypatch.setattr(job, "sync_ft_copies", lambda db, apply: {})
    monkeypatch.setattr(job, "SessionLocal", lambda: type("Db", (), {"close": lambda self: None})())
    assert job.main([a.format(tmp=tmp_path) for a in args] + ["--pause", "0"]) == 0
    assert bool(written) is wrote
    with pytest.raises(SystemExit):
        job.main(["--apply"])


def test_the_write_backs_up_first_and_leaves_a_row_that_moved(monkeypatch, tmp_path):
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    with engine.begin() as c:
        c.execute(text("CREATE TABLE tenders (publication_number text, source text, submission_deadline "
                       "timestamp, updated_at timestamp, status text)"))
        for pub, at in (("a", "2026-09-01 07:00:00"), ("moved", "2026-10-01 00:00:00")):
            c.execute(text("INSERT INTO tenders VALUES (:p, 'ted_api', :d, NULL, 'closed')"), {"p": pub, "d": at})
    monkeypatch.setattr(job, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(job, "refresh_for", lambda db, pubs: None)
    old, new = datetime(2026, 9, 1, 7), datetime(2026, 9, 7, 7, 30)
    changes = [{"pub": p, "old": old, "new": new, "was": "closed", "will": "closed", "why": job._EARLIER}
               for p in ("a", "moved")]
    backup = tmp_path / "b.tsv"
    assert job.write(changes, backup) == 1
    with engine.connect() as c:
        got = dict(c.execute(text("SELECT publication_number, submission_deadline FROM tenders")).fetchall())
    assert got["a"].startswith("2026-09-07 07:30") and got["moved"].startswith("2026-10-01")
    assert backup.read_text().count("\n") == 2


@pytest.mark.parametrize("stored, emptied", [
    ("2027-01-08T14:00:00+00:00", True), ("2027-01-08T15:00:00+01:00", True),       # the same instant
    ("2027-01-08T14:00:30+00:00", False), ("2027-01-08T00:00:00+00:00", False), ("2027-01-09T14:00:00+00:00", False)])
def test_a_deadline_is_emptied_only_when_it_is_exactly_dd_and_only_when_asked(stored, emptied):
    now = _at("2026-12-30T00:00:00+00:00")
    notice = {"DD": ["2027-01-08T14:00:00Z"]}
    row = Row("x", _at(stored), "open", "competition")
    changes, counts = job.compare([row], {"x": notice}, now, empty_dd=True)
    assert [(c["new"], c["will"]) for c in changes] == ([(None, "unknown")] if emptied else [])
    assert counts["to_empty"] == emptied
    assert job.compare([row], {"x": notice}, now)[0] == []


@pytest.mark.parametrize("form_type, emptied", [
    ("competition", True), ("legacy", True),
    ("planning", False), ("consultation", False),       # a PIN; a prior market consultation (pmc)
    (None, False), ("result", False)])
def test_only_a_call_for_competition_is_emptied(form_type, emptied):
    at = "2027-01-08T14:00:00+00:00"
    row = Row("x", _at(at), "open", form_type)
    changes, counts = job.compare([row], {"x": {"DD": [at]}}, _at("2026-12-30T00:00:00+00:00"), empty_dd=True)
    assert [c["will"] for c in changes] == (["unknown"] if emptied else [])
    assert counts["to_empty"] == emptied and counts["ted_states_none_and_stored_is_dd"] == 1


def test_the_write_empties_and_the_backup_says_why(monkeypatch, tmp_path):
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    with engine.begin() as c:
        c.execute(text("CREATE TABLE tenders (publication_number text, source text, submission_deadline "
                       "timestamp, updated_at timestamp, status text)"))
        c.execute(text("INSERT INTO tenders VALUES ('a', 'ted_api', '2027-01-08 14:00:00', NULL, 'open')"))
    monkeypatch.setattr(job, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(job, "refresh_for", lambda db, pubs: None)
    change = {"pub": "a", "old": datetime(2027, 1, 8, 14), "new": None, "was": "open", "will": "unknown",
              "why": job._DD_ONLY}
    assert job.write([change], tmp_path / "b.tsv") == 1
    with engine.connect() as c:
        assert c.execute(text("SELECT submission_deadline FROM tenders")).scalar() is None
    assert (tmp_path / "b.tsv").read_text() == (
        "a\t2027-01-08T14:00:00\topen\t\tunknown\tTED states none, stored is DD\n")


def test_the_stored_rows_are_read_a_month_at_a_time_with_nothing_left_between():
    parts = job.slices(_at("2026-09-01T00:00:00+00:00").date(), _at("2026-12-30T00:00:00+00:00").date())
    assert parts[0][0].isoformat() == "2026-09-01" and parts[-1][1].year == 9999
    assert all(a[1] == b[0] for a, b in zip(parts, parts[1:]))
    assert all((u - s).days <= 30 for s, u in parts[:-1])


def test_a_deadline_on_a_slice_boundary_is_read_once(monkeypatch, tmp_path):
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path}/s.db")
    with engine.begin() as c:
        c.execute(text("CREATE TABLE tenders (publication_number text, source text, submission_deadline "
                       "timestamp, status text, form_type text)"))
        # a bare day, so that sqlite's text comparison sees it equal to the bound of the slice
        c.execute(text("INSERT INTO tenders VALUES ('a', 'ted_api', '2026-10-01', 'open', 'competition')"))
    monkeypatch.setattr(job, "SessionLocal", sessionmaker(bind=engine))
    assert [r.pub for r in job.read_stored(_at("2026-09-01T00:00:00+00:00").date())] == ["a"]
