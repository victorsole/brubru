"""EEA publication text from the item's own PDF (Victor, 28 Dec 2026)."""
from types import SimpleNamespace

import pytest

from scripts import backfill_eea_publication_text as s

TITLE = "Blockchain and the environment"
BODY = "The report of the agency and the state of the environment. " * 80


def _kid(title, n):
    return {"@type": "File", "title": title, "@id": f"https://www.eea.europa.eu/en/x/{n}"}


class _Web:
    def __init__(self, pdfs, kids):
        self.pdfs, self.kids, self.downloads = pdfs, kids, []

    def item(self, url):
        if url.endswith("/pub"):
            return {"items": self.kids}
        n = url.rsplit("/", 1)[1]
        return {"file": {"content-type": "application/pdf", "download": n, "size": 1000, "filename": n}}

    def get(self, url):
        self.downloads.append(url)
        return SimpleNamespace(content=url)


class _Conn:
    def __init__(self, rows):
        self.rows, self.sql, self.rowcount = rows, [], 1

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def fetchall(self):
        return self.rows

    def rollback(self):
        pass

    commit = close = rollback


def _pdfs(monkeypatch, pdfs):
    monkeypatch.setattr(s, "read_pdf", lambda data: (pdfs[data][:4000], pdfs[data], 3, False))


KIDS = [_kid("Annex I " + TITLE, "annex"), _kid("Synthetic biology", "other"), _kid(TITLE, "main")]


def test_the_report_is_chosen_by_title_not_the_annex(monkeypatch):
    pdfs = {"main": TITLE + " " + BODY}
    _pdfs(monkeypatch, pdfs)
    web = _Web(pdfs, KIDS)
    text, note, mark = s.report_text(web, "https://www.eea.europa.eu/en/pub", TITLE)
    assert text == pdfs["main"] and web.downloads == ["main"]


def test_a_pdf_that_does_not_carry_the_title_or_is_not_english_is_left(monkeypatch):
    for bad in ("Another report altogether. " + BODY, TITLE + " " + "Die Umwelt in Europa und der Bericht. " * 90,
                TITLE):
        _pdfs(monkeypatch, {"main": bad})
        assert s.report_text(_Web({}, [_kid(TITLE, "main")]), "https://www.eea.europa.eu/en/pub", TITLE)[0] is None


def test_dry_run_writes_nothing_and_apply_keeps_the_description_and_only_fills_stubs(monkeypatch):
    pdfs = {"main": TITLE + " " + BODY}
    _pdfs(monkeypatch, pdfs)
    row = (7, "https://www.eea.europa.eu/en/pub", TITLE, "A short description.")
    conn = _Conn([row])
    assert s.main([], conn=conn, web=_Web(pdfs, KIDS)) == 0
    assert not any("UPDATE" in q for q, _ in conn.sql)
    conn = _Conn([row])
    assert s.main(["--apply"], conn=conn, web=_Web(pdfs, KIDS)) == 0
    [(q, params)] = [(q, p) for q, p in conn.sql if "UPDATE" in q]
    assert "length(coalesce(body_txt, '')) < %s" in q and params[-1] == s.STUB and params[2] == 7
    assert params[0].startswith("A short description.\n\n" + TITLE)


def _stored(monkeypatch, *, text, cut=False, filename="main", held=""):
    monkeypatch.setattr(s, "read_pdf", lambda data: (TITLE, text, 3, cut))

    class Web(_Web):
        def item(self, url):
            got = super().item(url)
            if "file" in got:
                got["file"]["filename"] = filename
            return got
    conn = _Conn([(7, "https://www.eea.europa.eu/en/pub", TITLE, held)])
    assert s.main(["--apply"], conn=conn, web=Web({}, [_kid(TITLE, "main")])) == 0
    [params] = [p for q, p in conn.sql if "UPDATE" in q]
    return params


@pytest.mark.parametrize("extra", [-10, 0, 5000])
def test_a_body_over_the_cap_ends_by_saying_it_is_cut_with_the_pdf_link(monkeypatch, extra):
    text = (TITLE + " " + BODY * 300)[:s._BODY_CAP + min(extra, 0)]
    body, html, *_ = _stored(monkeypatch, text=text, cut=extra > 0, held="A short description.")
    end = "Text cut at 800,000 characters; full report: main"
    assert len(body) <= s._BODY_CAP and body.endswith(end) and end in html


def test_a_whole_body_carries_no_mark_and_an_introduction_says_so(monkeypatch):
    text = TITLE + " " + BODY
    assert "full report:" not in _stored(monkeypatch, text=text)[0]
    intro = _stored(monkeypatch, text=text, filename="Introduction_to_Guidebook.pdf")[0]
    assert intro.endswith("Introduction only; full report: main")


@pytest.mark.parametrize("pages,size,cut", [(2, 100, False), (9, s._BODY_CAP, True), (1, s._BODY_CAP + 10, True)])
def test_the_pdf_reader_says_when_it_cut(monkeypatch, pages, size, cut):
    page = SimpleNamespace(extract_text=lambda: "word " * (size // 5 + (size % 5 > 0)))
    monkeypatch.setattr("pypdf.PdfReader", lambda f: SimpleNamespace(pages=[page] * pages))
    assert s.read_pdf(b"x")[3] is cut


def test_a_cut_reported_by_the_reader_is_marked_even_when_the_text_is_short(monkeypatch):
    body = _stored(monkeypatch, text=TITLE + " " + BODY, cut=True)[0]
    assert body.endswith("Text cut at 800,000 characters; full report: main")


def test_pages_left_unread_count_as_cut_even_if_what_was_read_is_short(monkeypatch):
    page = SimpleNamespace(extract_text=lambda: " " * (s._BODY_CAP + 10) + "x")
    monkeypatch.setattr("pypdf.PdfReader", lambda f: SimpleNamespace(pages=[page] * 3))
    assert s.read_pdf(b"x")[3] is True
