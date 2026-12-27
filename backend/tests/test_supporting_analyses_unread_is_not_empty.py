"""EP Think Tank: a refused first page is a block or an error, never an empty year."""
import pytest

from services.scrapers import ep_supporting_analyses as sa
from services.scrapers.economy_common import SourceBlocked


def _session(*statuses):
    answers = list(statuses)

    class _S:
        def get(self, url, timeout):
            status = answers.pop(0) if len(answers) > 1 else answers[0]
            return type("R", (), {"status_code": status, "text": CARD if status == 200 else ""})()
    return _S()


CARD = ('<div class="es_document "><a href="/thinktank/en/document/X_STU(2026)1">'
        '<h3 class="es_document-title"><span class="t-item">A study</span></h3></a></div>')


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(sa.time, "sleep", lambda s: None)


def test_a_refused_first_page_is_a_block_and_a_server_error_an_error():
    with pytest.raises(SourceBlocked, match="HTTP 403"):
        list(sa.walk_year(_session(403), 2026))
    with pytest.raises(RuntimeError, match="HTTP 500"):
        list(sa.walk_year(_session(500), 2026))


def test_a_refused_later_page_keeps_what_was_read():
    assert [i.guid for i in sa.walk_year(_session(200, 403), 2026)] == ["X_STU(2026)1"]
