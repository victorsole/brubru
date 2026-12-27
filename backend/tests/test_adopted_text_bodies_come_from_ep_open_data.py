"""Adopted text bodies come from EP Open Data's XML; doceo's "still being processed" notice is
never a body, neither when written nor when served."""
from datetime import date, datetime
from types import SimpleNamespace

import scripts.sync_adopted_texts_epod as job
from api.v1.texts_adopted import _row_to_item
from services.scrapers.texts_adopted_scraper import is_page_furniture

NOTICE = ("European Parliament resolution of 17 December 2026 on robotics (2026/2911(RSP))\n\n"
          "This text is still being processed for publication in your language. The PDF or WORD "
          "version is already available by clicking on the icon above right.")
XML = ("<SDOCTA><IDENT><STRING>P10_TA(2026)0450</STRING></IDENT><HIDDEN><STRING>(B10-0548/2026)</STRING></HIDDEN>"
       "<TI><STRING>Robotics in Europe</STRING></TI><VISA><P><NO.P>–</NO.P>having regard to the report,</P></VISA>"
       "<ACTION><P><NO.P>1.</NO.P>" + "Calls on the Commission to act on robotics. " * 8 + "</P></ACTION></SDOCTA>").encode()


class Conn:
    def __init__(self, held, needing):
        self.held, self.needing, self.writes, self.commits = held, needing, [], 0

    def execute(self, stmt, params=None):
        if stmt is job.HELD:
            return [(r,) for r in self.held]
        if stmt is job.NEEDING:
            return [(r, None) for r in self.needing]
        self.writes.append((str(stmt).split()[0], params))

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


def _source(monkeypatch, files):
    monkeypatch.setattr(job.ep, "list_all", lambda path, **kw: [{"identifier": i} for i in files] if kw["year"] == 2026 else [])
    monkeypatch.setattr(job.ep, "get_bytes", lambda url, **kw: files.get(url.split("/")[-1].replace("_en.xml", "")))
    monkeypatch.setattr(job.ep, "get_data", lambda path, **kw: [{"title_dcterms": {"en": "A new resolution"},
                                                              "document_date": "2026-12-17"}])


def test_the_notice_is_furniture_and_a_long_text_quoting_it_is_not():
    assert is_page_furniture(NOTICE)
    assert not is_page_furniture("x " * 2000 + "This text is still being processed for publication")


def test_xml_text_keeps_numbering_and_drops_hidden_matter():
    body = job.xml_text(XML)
    assert "– having regard to the report," in body and "1. Calls on the Commission" in body
    assert "B10-0548" not in body


def test_apply_writes_bodies_and_inserts_the_unheld_text(monkeypatch):
    _source(monkeypatch, {"TA-10-2026-0450": XML, "TA-10-2026-0451": XML, "TA-10-2026-0452": None})
    conn = Conn(held=["P10_TA(2026)0450", "P10_TA(2026)0452"], needing=["P10_TA(2026)0450", "P10_TA(2026)0452"])
    assert job.run(conn, True, 0, [2026]) == 0
    assert [(w, p["ref"]) for w, p in conn.writes] == [("INSERT", "P10_TA(2026)0451"), ("UPDATE", "P10_TA(2026)0450")]
    assert conn.commits == 2


def test_dry_run_writes_nothing_and_a_notice_in_the_xml_is_refused(monkeypatch):
    notice = f"<SDOCTA><P>{NOTICE}</P></SDOCTA>".encode()
    _source(monkeypatch, {"TA-10-2026-0450": XML, "TA-10-2026-0451": notice})
    conn = Conn(held=["P10_TA(2026)0450", "P10_TA(2026)0451"], needing=["P10_TA(2026)0450", "P10_TA(2026)0451"])
    assert job.run(conn, False, 0, [2026]) == 0
    assert conn.writes == [] and job.fetch_body("TA-10-2026-0451") is None


def test_an_empty_list_fails_the_run(monkeypatch):
    monkeypatch.setattr(job.ep, "list_all", lambda path, **kw: [])
    assert job.run(Conn([], []), False, 0, [2026]) == 1


def test_the_route_does_not_serve_the_notice_as_the_body():
    row = SimpleNamespace(
        id="00000000-0000-0000-0000-000000000001", ta_reference="P10_TA(2026)0450", title="Robotics",
        description=None, text_type="other", procedure_ref=None, parliamentary_term=10, full_text=NOTICE,
        adoption_date=date(2026, 12, 17), committees=[], rapporteur_name=None, rapporteur_mep_id=None,
        celex_number=None, vote_results=None, related_documents=None, source_url=None, full_text_url=None,
        pdf_url=None, legislative_carriage_id=None, scraped_at=datetime(2026, 12, 18),
        first_seen=datetime(2026, 12, 18), last_updated=datetime(2026, 12, 18), document_date=None)
    item = _row_to_item(row)
    assert "still being processed" not in (item.body_txt or "")


def test_an_unheld_text_of_the_ninth_term_is_never_inserted(monkeypatch):
    _source(monkeypatch, {"TA-9-2024-0001": XML, "TA-10-2026-0451": XML})
    conn = Conn(held=[], needing=[])
    assert job.run(conn, True, 0, [2026]) == 0
    assert [(w, p["ref"]) for w, p in conn.writes] == [("INSERT", "P10_TA(2026)0451")]


def test_one_failed_read_leaves_the_run_green_and_most_failing_turns_it_red(monkeypatch):
    _source(monkeypatch, {"TA-10-2026-0450": XML, "TA-10-2026-0451": XML, "TA-10-2026-0452": XML})
    refs = [f"P10_TA(2026)045{n}" for n in (0, 1, 2)]
    good = job.ep.get_bytes

    def broken(bad):
        def get(url, **kw):
            if any(x in url for x in bad):
                raise OSError("reset")
            return good(url, **kw)
        return get

    monkeypatch.setattr(job.ep, "get_bytes", broken(["0450"]))
    assert job.run(Conn(refs, refs), True, 0, [2026]) == 0
    monkeypatch.setattr(job.ep, "get_bytes", broken(["0450", "0451"]))
    assert job.run(Conn(refs, refs), True, 0, [2026]) == 1
