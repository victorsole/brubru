"""The deadline an EEAS tender page states, in the wordings the delegations use."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from scripts import backfill_eeas_tender_deadlines as backfill
from scripts.backfill_eeas_tender_deadlines import plan
from services.scrapers import economy_common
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


_GENEVA = "https://www.eeas.europa.eu/delegations/un-geneva/"
_WTO = "https://www.eeas.europa.eu/delegations/world-trade-organization-wto/"


def _row(i, body, title="t", status=None, deadline=None, at=_GENEVA):
    return SimpleNamespace(id=i, title=title, public_url=f"{at}page-{i}_en", body_txt=body, document_date=_PUB,
                           status=status, deadline=deadline)


def test_the_backfill_gives_only_what_the_text_states():
    rows = [_row(i, body) for i, body in enumerate(
        ["express your interest by 3 December 2026", "express your interest by 3 August 2026",
         "THIS CONTENT HAS BEEN ARCHIVED", "A call for office furniture"])]
    got = [(c["id"], c["status"], c["deadline"] and c["deadline"].date()) for c in plan(rows, date(2026, 10, 1))]
    assert got == [(0, "open", date(2026, 12, 3)), (1, "closed", date(2026, 8, 3)), (2, "closed", None)]


# EEAS-PN-2026-000566 as stored on 29 Dec 2026: archived by the WTO mission, live at the UN mission.
_ARCHIVED_PAGE = ("THIS CONTENT HAS BEEN ARCHIVED The Permanent Mission is launching a call for tenders "
                  "(EEAS-PN-2026-000566) for office furniture.")
_FRENCH = ("La date limite pour manifester votre intérêt (à l’adresse ci-dessous) : 29/01/27 "
           "Date indicative de lancement de l’appel d’offres : 17-18/12/2026")
_FRENCH_TITLE = "PUBLICITE EX ANTE DE L’APPEL D’OFFRES EEAS-PN-2026-000566"
_ENGLISH = "The Mission to the UN is launching a call for tenders (EEAS-PN-2026-000566) for office furniture."


def test_a_deadline_after_the_launch_gives_way_to_an_earlier_one_and_stands_alone():
    assert eeas_deadline(_FRENCH)[0].date() == date(2027, 1, 29)
    two = ("express your interest by 3 December 2026. Deadline: 1 November 2026. "
           "Estimated date of launch: 15 November 2026")
    assert eeas_deadline(two)[0].date() == date(2026, 11, 1)
    for launch, day in (("5 December 2026", date(2026, 12, 3)), ("3 December 2026", date(2026, 12, 3)),
                        ("15 November 2026", date(2026, 11, 1))):
        got = eeas_deadline(f"express your interest by 3 December 2026. Deadline: 1 November 2026. "
                            f"Estimated date of launch: {launch}")[0]
        # the two dates in page order: the first is taken unless it is after the launch
        assert got.date() == day
    on_the_day = ("express your interest by 3 December 2026. Deadline: 15 November 2026. "
                  "Estimated date of launch: 15 November 2026")
    assert eeas_deadline(on_the_day)[0].date() == date(2026, 11, 15)


def test_another_delegations_archived_page_closes_nothing():
    rows = [_row(1, _ARCHIVED_PAGE, at=_WTO), _row(2, _FRENCH, _FRENCH_TITLE), _row(3, _ENGLISH)]
    got = {c["id"]: (c["status"], c["deadline"] and c["deadline"].date()) for c in plan(rows, date(2026, 12, 29))}
    assert got == {1: ("closed", None), 2: ("open", date(2027, 1, 29))}
    stored = [_row(1, _ARCHIVED_PAGE, at=_WTO, status="closed"), _row(3, _ENGLISH, status="open")]
    assert plan(stored, date(2026, 12, 29)) == []


def test_the_same_delegations_archived_page_closes_only_a_row_with_no_deadline_to_come():
    archived = _row(1, _ARCHIVED_PAGE)
    got = {c["id"]: c["status"] for c in plan([archived, _row(2, _FRENCH, _FRENCH_TITLE), _row(3, _ENGLISH)],
                                             date(2026, 12, 29))}
    assert got == {1: "closed", 2: "open", 3: "closed"}
    day = datetime(2026, 12, 30, tzinfo=timezone.utc)
    stored = [_row(1, _ARCHIVED_PAGE, status="closed"), _row(2, _ENGLISH, status="open", deadline=day),
              _row(3, _ENGLISH, status="open"), _row(4, "EEAS-PN-2026-000999", status="open")]
    assert plan(stored, date(2026, 12, 29)) == [
        {"id": 3, "title": "t", "status": "closed", "deadline": None, "was": "open"}]
    assert [c["id"] for c in plan(stored, date(2027, 1, 1))] == [2, 3]        # once the date has passed
    # A page that only mentions the archived notice, under its own number, is another notice.
    relaunch = _row(5, "Replaces EEAS-PN-2026-000566.", "Call EEAS-PN-2026-001000", status="open")
    assert plan([_row(1, _ARCHIVED_PAGE, status="closed"), relaunch], date(2026, 12, 29)) == []
    # Head-office pages have no delegation to share.
    hq = "https://www.eeas.europa.eu/eeas/"
    assert plan([_row(1, _ARCHIVED_PAGE, status="closed", at=hq), _row(2, _ENGLISH, status="open", at=hq)],
                date(2026, 12, 29)) == []


def test_the_backfill_writes_an_open_row_closed_only_while_it_is_open():
    assert "status = 'closed'" in str(backfill._CLOSE) and "AND status = 'open'" in str(backfill._CLOSE)


def test_a_refusal_in_free_text_leaves_the_hosts_refusals_readable():
    economy_common.reset_refusals()
    economy_common.note_refused("EEAS: TED refused, " + "x" * 400)
    assert [len(entry) for entry in economy_common.take_refusals()] == [300]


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


@pytest.mark.parametrize("archived, twin, day, expected", [
    (True, "un-geneva", "", "closed"), (False, "un-geneva", "", None), (True, "wto", "", None),
    (True, "un-geneva", "\nexpress your interest no later than 3 June 2027 by email", "open")])
def test_the_reader_closes_a_notice_archived_on_its_other_page(monkeypatch, archived, twin, day, expected):
    import playwright.async_api

    from services.scrapers import economy_eeas as eeas

    pages = {"a": ("THIS CONTENT HAS BEEN ARCHIVED " if archived else "") + "Call EEAS-PN-2026-000566",
             "b": "Call EEAS-PN-2026-000566\n01.07.2026" + day}

    class _Any:
        url = ""

        def __getattr__(self, name):
            async def _(*a, **k):
                return self
            return _

        async def evaluate(self, _js):
            return [{"href": f"/delegations/{twin}/a_en", "title": "A", "date": None},
                    {"href": "/delegations/un-geneva/b_en", "title": "B", "date": None}]

        @property
        def chromium(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    async def render(_page, url, **_k):
        return url

    async def nothing(_ctx):
        return None

    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: _Any())
    monkeypatch.setattr(eeas, "_render", render)
    monkeypatch.setattr(eeas, "refuse_challenges", nothing)
    monkeypatch.setattr(eeas, "extract_html", lambda url: (pages[url.rsplit("/", 1)[-1][0]], "<p></p>"))
    items = asyncio.run(eeas._scrape_listing("tender", "/x", fetch_bodies=True, scrolls=0, body_cap=5))
    assert items[1].extras["status"] == expected
