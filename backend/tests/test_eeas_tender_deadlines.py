"""The deadline an EEAS tender page states, in the wordings the delegations use."""
from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from scripts.backfill_eeas_tender_deadlines import plan
from services.scrapers.economy_eeas import eeas_deadline

_PUB = datetime(2026, 7, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("body, day", [
    ("Interested tenderers are requested to express their interest no later than 27 November 2026.", date(2026, 11, 27)),
    ("please send an email with your contact details by 7 August 2026 to", date(2026, 8, 7)),
    ("The tender must be received no later than 12h00 Dushanbe time on 31/07/2026.", date(2026, 7, 31)),
    ("Date limite pour la manifestation d'intérêt : 15/10/2026 à 17h00", date(2026, 10, 15)),
    ("La date limite pour manifester votre intérêt : 29/01/27 Date indicative de lancement 05/02/27", date(2027, 1, 29)),
    ("Délai d’envoi des candidatures : le jeudi 16 juillet 2026, à 11h00", date(2026, 7, 16)),
    ("Plazo de presentación de las propuestas: 1 de septiembre de 2026 a las 18:00", date(2026, 9, 1)),
    ("Once the deadline for inscription is closed, we write. Send it on or before 31/08/2026", date(2026, 8, 31)),
    ("Base buildings available for occupation by 01/01/2027 at the latest, send photographs", None),
    ("Send your offer. The premises must be available for occupation by 01/09/2026", None),
    ("The deadline for completion of the works is 01/09/2026", None),
    ("The estimated launch of procurement procedure – 01/09/2026", None),
    ("Invitations to tender will be sent : 2 November 2026", None),
    ("express their interest no later than 27 November 2025", None),            # before the page: a slip
    ("express their interest no later than 27 November 2028", None),            # over 400 days after it
    ("The contest is held by 9 May 2027 in Asunción", None),                    # nothing asks to send
])
def test_the_deadline_is_read_only_where_the_page_asks_for_something_by_it(body, day):
    got, _ = eeas_deadline(body, _PUB)
    assert (got.date() if got else None) == day


def test_an_archived_page_and_a_closed_deadline_say_closed():
    assert eeas_deadline("THIS CONTENT HAS BEEN ARCHIVED A call for office furniture") == (None, True)
    assert eeas_deadline("The deadline is now closed.")[1] is True
    assert eeas_deadline("A call for office furniture") == (None, False)


def test_the_backfill_gives_only_what_the_text_states():
    rows = [SimpleNamespace(id=i, title="t", body_txt=body, document_date=_PUB) for i, body in enumerate(
        ["express your interest by 3 December 2026", "express your interest by 3 August 2026",
         "THIS CONTENT HAS BEEN ARCHIVED", "A call for office furniture"])]
    got = [(c["id"], c["status"], c["deadline"] and c["deadline"].date()) for c in plan(rows, date(2026, 10, 1))]
    assert got == [(0, "open", date(2026, 12, 3)), (1, "closed", date(2026, 8, 3)), (2, "closed", None)]


def test_the_reader_gives_a_listed_tender_the_deadline_of_its_page(monkeypatch):
    """The production listing reader, with the browser faked."""
    import playwright.async_api

    from services.scrapers import economy_eeas as eeas

    page_text = "Call for expression of interest\n01.07.2026\nexpress your interest no later than 3 June 2027 by email"
    late = "Call for expression of interest\n01.07.2026\nexpress your interest no later than 3 August 2026 by email"

    class _Any:
        def __getattr__(self, name):
            async def _(*a, **k):
                return self
            return _

        async def evaluate(self, _js):
            return [{"href": "/eeas/a_en", "title": "A", "date": None}, {"href": "/eeas/b_en", "title": "B", "date": None}]

        @property
        def chromium(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    async def _render(page, url, **kwargs):
        return late if url.endswith("b_en") else page_text

    async def _nothing(_ctx):
        return None

    monkeypatch.setattr(playwright.async_api, "async_playwright", _Any)
    monkeypatch.setattr(eeas, "_render", _render)
    monkeypatch.setattr(eeas, "refuse_challenges", _nothing)
    monkeypatch.setattr(eeas, "extract_html", lambda html: (html, html))
    monkeypatch.setattr(eeas, "is_outage_page", lambda _t: False)
    a, b = eeas._run(eeas._scrape_listing("tender", "/x", fetch_bodies=True, scrolls=0, body_cap=5))
    assert a.extras["deadline"].date() == date(2027, 6, 3) and a.document_date.date() == date(2026, 7, 1)
    assert (b.extras["status"], b.extras["deadline"].date()) == ("closed", date(2026, 8, 3))
