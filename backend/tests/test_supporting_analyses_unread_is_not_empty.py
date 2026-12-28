"""EP Think Tank: a refused first page is a block or an error, never an empty year."""
import pytest

from services.scrapers import ep_supporting_analyses as sa
from services.scrapers.economy_common import SourceBlocked


def _session(*statuses, headers=None):
    answers = list(statuses)

    class _S:
        asked: list = []

        def get(self, url, timeout):
            status = answers.pop(0) if len(answers) > 1 else answers[0]
            self.asked.append(url)
            self.sent = dict(sa._HEADERS)
            return type("R", (), {"status_code": status, "headers": headers or {},
                                  "text": CARD if status == 200 else ""})()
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


@pytest.mark.parametrize("status, headers", [(202, {"x-amzn-waf-action": "challenge"}), (200, {"x-amzn-waf-action": "challenge"}),
                                             (202, {}), (403, {})])
def test_a_challenge_is_a_wall_asked_once_and_named(status, headers):
    session = _session(status, headers=headers)
    session.asked.clear()
    with pytest.raises(SourceBlocked, match="D12:"):
        list(sa.walk_year(session, 2026))
    assert len(session.asked) == 1


def test_the_request_names_brubru_not_a_browser():
    assert sa._HEADERS["User-Agent"].startswith("Brubru/") and "Mozilla" not in sa._HEADERS["User-Agent"]


@pytest.mark.parametrize("second, said", [(500, "HTTP 500"), (403, "HTTP 403")])
def test_a_later_page_unread_keeps_the_first_and_says_so(second, said):
    sa.PARTIAL.clear()
    session = _session(200, second, second, second)
    assert len(list(sa.walk_year(session, 2026))) == 1
    assert sa.PARTIAL == [f"supporting analyses 2026 stopped at page 2: {said}"]
    sa.PARTIAL.clear()
