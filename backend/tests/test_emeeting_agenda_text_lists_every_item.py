"""B047 (16 Dec 2026): an agenda's text left out every item that had a type.

The composer kept only items WITHOUT a type, meaning to skip structural lines (sitting times,
headings, separators); `_STRUCTURAL` was defined and never used. So 2,513 HDNB items in 780 agendas
and 528 exchanges of views in 260 were missing from body_txt, 976 of them with documents: AFET's
15 April 2026 agenda did not name its exchange of views on a free Iran, and `q=Temu` could not
find IMCO's. Existing texts are rewritten from their stored items without re-dating the agendas.
"""
import importlib.util
import pathlib
from datetime import date
from types import SimpleNamespace

import pytest

from services.scrapers.ep_emeeting_client import _compose_body, in_body

_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "sync_ep_emeeting.py"


def _item(title, code=None, docs=0, number=None):
    sets = [{"type": None, "rapporteurs": [], "documents": [
        {"gepro_code": "MISC", "description": "Miscellaneous", "reference": f"REF-{i}", "pdf_url": None}
        for i in range(docs)]}] if docs else []
    return {"number": number, "type": {"code": code, "value": None, "subType": None} if code else None,
            "title": title, "procedure_ref": None, "procedure_type": None, "document_sets": sets}


@pytest.mark.parametrize("item, listed", [
    (_item("Adoption of agenda"), True),
    (_item("Exchange of views with people advocating for a free Iran", "EOVW", number=13), True),
    (_item("2025 Safety Gate Report: presentation by the Commission", "HDNB"), True),
    (_item("Question Time", "QUTM"), True),
    (_item("15 April 2026, 14.30 - 16.30", "SITT"), False),
    (_item("*** Electronic vote ***", "HEAD"), False),
    (_item("Date of next meeting", "DTMT"), False),
    (_item("Chair's announcements", "CMPR"), False),
    (_item("Subsidiarity (Rule 43)", "HEAD", docs=3), True),       # a structural line carrying documents
    (_item("Chair's announcements", "CMPR", docs=1), True),
    (_item("", "EOVW"), False),
])
def test_which_items_the_text_lists(item, listed):
    assert in_body(item) is listed


def test_the_text_names_an_exchange_of_views_and_its_documents():
    items = [_item("15 April 2026, 14.30 - 16.30", "SITT"),
             _item("In association with the Delegation for relations with Iran (D-IR)", "HDNB"),
             _item("Exchange of views with people advocating for a free Iran", "EOVW", docs=1, number=13)]
    txt, html = _compose_body("Committee on Foreign Affairs", "AFET", date(2026, 4, 15), items, None)
    assert "Item 13: Exchange of views with people advocating for a free Iran" in txt
    assert "Delegation for relations with Iran" in txt and "Miscellaneous REF-0" in txt
    assert "14.30 - 16.30" not in txt
    assert "free Iran" in html


@pytest.fixture(scope="module")
def sync():
    spec = importlib.util.spec_from_file_location("sync_eme_text", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Db:
    """Records the recompose: the read, then per batch set_config, the updates, a commit."""

    def __init__(self, rows):
        self.rows, self.log = rows, []

    def query(self, *cols):
        return self

    def order_by(self, *a):
        return self

    def all(self):
        return self.rows

    def execute(self, stmt, params=None):
        self.log.append(("execute", str(stmt)))

    def filter(self, crit):
        self._id = crit.right.value
        return self

    def update(self, values, synchronize_session=False):
        self.log.append(("update", self._id, sorted(c.key for c in values)))

    def commit(self):
        self.log.append(("commit",))


def _row(i, items, body):
    txt, html = body
    return SimpleNamespace(id=i, committee_name="Committee on Foreign Affairs", committee_code="AFET",
                           meeting_date=date(2026, 4, 15), items=items, agenda_pdf_url=None, body_txt=txt, body_html=html)


def test_recompose_rewrites_only_texts_that_differ_and_keeps_the_change_date(sync):
    full = [_item("Exchange of views on a free Iran", "EOVW", number=13)]
    same = [_item("Adoption of agenda")]
    current = _compose_body("Committee on Foreign Affairs", "AFET", date(2026, 4, 15), same, None)
    stale = ("AFET committee meeting agenda", "<article></article>")      # the text the old composer wrote
    rows = [_row(1, full, stale), _row(2, same, current), _row(3, full, stale)]
    db = _Db(rows)
    assert sync.recompose_bodies(db, apply=True, batch=1) == (3, 2)
    assert db.log == [
        ("execute", "SELECT set_config('brubru.keep_change_signal', txid_current()::text, true)"),
        ("update", 1, ["body_html", "body_txt"]), ("commit",),
        ("execute", "SELECT set_config('brubru.keep_change_signal', txid_current()::text, true)"),
        ("update", 3, ["body_html", "body_txt"]), ("commit",),
    ]


def test_recompose_dry_run_writes_nothing(sync):
    db = _Db([_row(1, [_item("Exchange of views", "EOVW")], ("old", "<article></article>"))])
    assert sync.recompose_bodies(db, apply=False) == (1, 1)
    assert db.log == []
