"""The agenda links job: no event read is a failure, some commissioners missed is degraded."""
import scripts.sync_commission_calendar_urls_all as job


def test_outcomes(capsys):
    assert job.outcome({"events_returned": 0, "errors": 0, "no_leader_id": 0}, 27) == 1
    assert "[ERROR]" in capsys.readouterr().out
    assert job.outcome({"events_returned": 90, "errors": 2, "no_leader_id": 1}, 27) == 0
    assert "[SYNC_STATUS] degraded: 3 of 27" in capsys.readouterr().out
    assert job.outcome({"events_returned": 90, "errors": 0, "no_leader_id": 0}, 27) == 0
    assert capsys.readouterr().out == ""
