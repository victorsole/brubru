"""The completeness check fails on a gap or an empty source, and passes when both sets agree."""
from scripts import check_meps_reports_against_epod as job


class Conn:
    def __init__(self, meps, drafts):
        self.meps, self.drafts = meps, drafts

    def execute(self, stmt):
        return [(x,) for x in (self.meps if stmt is job.SITTING else self.drafts)]


def _source(monkeypatch, meps, drafts):
    monkeypatch.setattr(job.ep, "list_all", lambda path, **kw:
                        [{"identifier": i} for i in (meps if path == "/meps/show-current" else drafts)])


def test_pass_gap_extra_and_empty(monkeypatch):
    _source(monkeypatch, ["1", "2"], ["A-PR-1"])
    assert job.run(Conn(["1", "2"], ["A-PR-1", "OLD-PR-0"]), [2026]) == 0
    assert job.run(Conn(["1"], ["A-PR-1"]), [2026]) == 1
    assert job.run(Conn(["1", "2", "3"], ["A-PR-1"]), [2026]) == 1
    assert job.run(Conn(["1", "2"], []), [2026]) == 1
    _source(monkeypatch, [], [])
    assert job.run(Conn([], []), [2026]) == 1


def test_an_eprs_page_without_the_results_container_says_what_page_it_was():
    import pytest
    from services.scrapers.eprs_sync_service import UnparseableSourceError, parse_thinktank_listing

    with pytest.raises(UnparseableSourceError, match="page title 'Just a moment', \\d+ chars"):
        parse_thinktank_listing("<html><head><title>Just a moment</title></head><body></body></html>")


def test_the_check_is_registered_as_an_audit_so_a_gap_reads_as_degraded():
    from services.sync import source_registry as reg

    spec = [s for s in reg.MEUB_SOURCES if s.key == "check_meps_reports"]
    assert spec and spec[0].is_audit
