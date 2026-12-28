"""The board list served 102 current members for a board of 62: the reader keyed a person on their
declaration file's address, which changes when it is signed again (28 Dec 2026)."""
from types import SimpleNamespace

from scripts import reconcile_eccc_board as rec
from services.scrapers import economy_eccc


def _table(*people):
    rows = "".join(
        f'<tr><td>{c}</td><td>{s}</td><td>{f}</td><td><a href="{pdf}">Link</a></td><td>Director</td>'
        f'<td>{kind}</td></tr>' for c, s, f, pdf, kind in people)
    return SimpleNamespace(text=f"<table>{rows}</table>")


def _read(monkeypatch, *people):
    monkeypatch.setattr(economy_eccc, "http_get", lambda url: _table(*people))
    return economy_eccc.ingest_eccc_governing_board(fetch_bodies=False)


def test_a_new_declaration_is_the_same_member(monkeypatch):
    (a,) = _read(monkeypatch, ("Austria", "Schmidt", "Caroline", "/a_2025.pdf", "Member"))
    (b,) = _read(monkeypatch, ("Austria", "Schmidt", "Caroline", "/a_2026.pdf", "Member"))
    assert a.public_url == b.public_url == economy_eccc.member_url("Austria", "Caroline Schmidt")
    assert "a_2026.pdf" in b.body_html


def test_the_plan_keeps_the_oldest_row_supersedes_the_copies_and_removes_leavers():
    new = economy_eccc.member_url("Austria", "Caroline Schmidt")
    rows = [(1, "Austria: Caroline Schmidt (Member)", "https://x/a_2025.pdf", False, False),
            (5, "Austria: Schmidt Caroline (Member)", "https://x/a_2026.pdf", False, False),
            (9, "Malta: Gone Person (Alternate)", "https://x/m.pdf", False, False)]
    p = rec.plan(rows, {new})
    assert p["repoint"] == [(1, new)] and p["supersede"] == [(5, 1)] and p["remove"] == [9]


def test_a_row_the_sync_already_wrote_at_the_address_is_the_one_kept():
    new = economy_eccc.member_url("Austria", "Caroline Schmidt")
    rows = [(1, "Austria: Caroline Schmidt (Member)", "https://x/a_2025.pdf", False, False),
            (7, "Austria: Caroline Schmidt (Member)", new, False, False)]
    p = rec.plan(rows, {new})
    assert p["repoint"] == [] and p["supersede"] == [(1, 7)]


class _Conn:
    def __init__(self):
        self.sql = []
        self.committed = False
        outer = self

        class Cur:
            def execute(self, sql, params=None):
                outer.sql.append(sql)

            def fetchall(self):
                return [(1, "Austria: Caroline Schmidt (Member)", "https://x/a.pdf", False, False)]
        self._cur = Cur

    def cursor(self):
        return self._cur()

    def rollback(self):
        pass

    def commit(self):
        self.committed = True


def _page(n):
    return lambda **kw: [SimpleNamespace(public_url=economy_eccc.member_url("Austria", f"Person {i}"))
                         for i in range(n)]


def test_the_dry_run_reads_only():
    conn = _Conn()
    assert rec.main([], conn=conn, reader=_page(30)) == 0
    assert conn.sql[0] == "SET TRANSACTION READ ONLY"
    assert not conn.committed and not any(s.startswith("UPDATE") for s in conn.sql)


def test_a_page_that_was_not_read_changes_nothing():
    conn = _Conn()
    assert rec.main(["--apply"], conn=conn, reader=_page(0)) == 1
    assert conn.sql == [] and not conn.committed
