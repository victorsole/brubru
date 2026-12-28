"""Cedefop rows hold the page's text, not only a title (about 2,000 did not, 27 Dec 2026)."""
from types import SimpleNamespace

from scripts import backfill_cedefop_bodies as b
from services.scrapers import cedefop_content as c

TEXT = "Cedefop looks at how quality assurance in vocational and higher education can be brought together."
PAD = "<!--" + "x" * c.STUB_CHARS + "-->"
PAGE = (f'<div class="field-block-content--body">{"Side block. " * 30}</div>'
        f'<div class="field-node--body"><p>{TEXT}</p><script>x()</script></div>{PAD}')


def item(url, kind="news"):
    return c.Item(body_code="cedefop", item_type=kind, title="T", public_url=url, body_txt="T")


def test_the_node_text_is_taken_not_the_side_block():
    text, html = c.page_body(PAGE)
    assert text == TEXT and "<script>" not in html


def test_the_nightly_job_reads_item_pages_and_leaves_stored_and_category_pages(monkeypatch):
    asked = []
    monkeypatch.setattr(c.time, "sleep", lambda _s: None)
    monkeypatch.setattr(c, "stored_complete", lambda u: u.endswith("/held"))
    monkeypatch.setattr(c, "cedefop_get", lambda u: asked.append(u) or SimpleNamespace(text=PAGE))
    base = "https://www.cedefop.europa.eu/en/"
    items = [item(base + "news/new"), item(base + "news/held"), item(base + "publications/flyers", "publication"),
             item(base + "events/past-events", "event")]
    monkeypatch.setattr(c, "_fetch_listing", lambda *a: items)
    out = c.ingest_cedefop_news()
    assert asked == [base + "news/new"] and out[0].body_txt == TEXT and out[1].body_txt == "T"


class Db:
    rowcount = 1

    def __init__(self):
        self.writes = []

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        if sql.startswith("UPDATE"):
            self.writes.append(params[2])

    def fetchall(self):
        return [(1, "a"), (2, "b")]

    def commit(self):
        pass

    def rollback(self):
        pass


def test_the_backfill_writes_only_with_apply_and_fails_when_the_site_gives_nothing():
    def run(get, *args):
        db = Db()
        return b.main(list(args), conn=db, get=get, sleep=lambda _s: None), db.writes

    good = lambda u: SimpleNamespace(text=PAGE)  # noqa: E731
    assert run(good) == (0, [])
    assert run(good, "--apply") == (0, [1, 2])
    assert run(lambda u: SimpleNamespace(text="stub"), "--apply") == (1, [])


def test_written_counts_the_rows_changed_not_the_texts_found(capsys):
    class Unchanged(Db):
        rowcount = 0

    b.main(["--apply"], conn=Unchanged(), get=lambda u: SimpleNamespace(text=PAGE), sleep=lambda _s: None)
    assert "with_text=2 written=0" in capsys.readouterr().out


def test_a_giant_page_is_capped():
    para = "<p>" + "word " * 200 + "</p>"
    text, html = c.page_body(f'<div class="field-node--body">{para * (c._BODY_CAP // 900)}</div>')
    assert len(text) == c._BODY_CAP and html is None


def test_the_first_challenge_page_stops_the_run_and_says_so(capsys):
    class Many(Db):
        def fetchall(self):
            return [(i, str(i)) for i in range(20)]

    asked = []
    code = b.main(["--apply"], conn=Many(), sleep=lambda _s: None,
                  get=lambda u: asked.append(u) or SimpleNamespace(text="stub"))
    assert len(asked) == 1 and code == 1
    assert "[SYNC_STATUS] degraded" in capsys.readouterr().out
