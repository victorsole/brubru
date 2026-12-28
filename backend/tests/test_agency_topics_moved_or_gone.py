"""Topic pages that answer 404 kept being served and moved pages kept their old address (28 Dec 2026)."""
from types import SimpleNamespace

import pytest

from scripts import reconcile_agency_topics as t
from services.scrapers.economy_common import SourceBlocked

A = "https://www.cepol.europa.eu/thematic-areas/a"


def _session(status, final=None):
    return SimpleNamespace(get=lambda u, **k: SimpleNamespace(status_code=status, headers={}, url=final or u, text=""))


@pytest.mark.parametrize("status,final,expected", [
    (200, None, "same"), (404, None, "gone"), (410, None, "gone"), (500, None, "unread"),
    (200, "https://www.cepol.europa.eu/thematic-areas/b", ("moved", "https://www.cepol.europa.eu/thematic-areas/b")),
    (200, A + "/2026", "same"),
    (200, "https://www.cepol.europa.eu/hubs?search_api_fulltext=x", "gone")])
def test_what_an_address_answers(status, final, expected):
    assert t.ask(A, session=_session(status, final), sleep=lambda s: None) == expected


def test_a_wall_is_never_read_as_gone():
    with pytest.raises(SourceBlocked):
        t.ask(A, session=_session(403), sleep=lambda s: None)


class Db:
    def __init__(self, rows):
        self.rows, self.sql, self.committed = rows, [], False

    def cursor(self):
        self.closed = False
        return self

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def fetchall(self):
        return self.rows

    def commit(self):
        self.committed = True

    def rollback(self):
        pass

    closed = True

    def close(self):
        self.closed = True


ROWS = [(1, "efca", "https://e/old"), (2, "efca", "https://e/older"), (3, "efca", "https://e/dead"),
        (4, "cepol", "https://c/x"), (5, "cepol", "https://c/y")]


def _asker(url):
    if url.startswith("https://c/"):
        raise SourceBlocked("cepol: HTTP 429")
    return "gone" if url.endswith("dead") else ("moved", "https://e/new")


def test_two_pages_that_became_one_keep_the_first_id_and_a_wall_stops_its_body(capsys):
    db = Db(ROWS)
    asked = []
    assert t.main(["--apply"], conn=db, asker=lambda u: asked.append(u) or _asker(u)) == 0
    assert [p for s, p in db.sql if s.startswith("UPDATE")] == [(3,), ("https://e/new", "https://e/new", 1), (1, 2)]
    assert "https://c/y" not in asked and "cepol" in capsys.readouterr().out
    assert db.committed


def test_the_dry_run_reads_only():
    db = Db(ROWS[:3])
    assert t.main([], conn=db, asker=_asker) == 0
    assert db.sql[0][0] == "SET TRANSACTION READ ONLY"
    assert not db.committed and not any(s.startswith("UPDATE") for s, _ in db.sql)


@pytest.mark.parametrize("args", [["--apply"], []])
def test_no_database_session_is_open_while_a_page_is_asked_for(args):
    db = Db(ROWS[:3])
    states = []
    t.main(args, conn=db, asker=lambda u: states.append(db.closed) or "same")
    assert states == [True, True, True] and db.closed
