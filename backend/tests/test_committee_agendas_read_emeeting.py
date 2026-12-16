"""B028 (15 Dec 2026): /committee-agendas served nothing after 21 July 2026.

The route read the calendar rows of source `ep_committee_agenda`, written by a scrape of the
committees' web pages that died in July. The calendar moved to eMeeting in September under
another source name and the route never followed. It now reads `ep_emeeting_agendas`, the
agendas Brubru collects from eMeeting twice a day; ids it gave before still resolve.

These tests call the REAL handlers (v1 and the generated v2 delegates) over a fake session that
compiles every filter with the PostgreSQL dialect and then applies it to the rows, so a filter on
a column the model lacks, or an operator Postgres cannot take, fails here as it would in production.
"""
from __future__ import annotations

import inspect
import uuid
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import (BinaryExpression, BindParameter, BooleanClauseList, CollectionAggregate,
                                     Grouping, UnaryExpression)
from starlette.requests import Request

from api.v1 import committee_agendas as v1
from api.v2.parliament import committee_agendas as v2
from models.ep_emeeting_agenda import EpEmeetingAgenda
from models.eu_calendar import EUCalendarEvent

FUTURE, PAST = date(2099, 3, 2), date(2001, 1, 15)


def _agenda(oj, code, day, *, refs=(), body="Item 1: Adoption of agenda", read=datetime(2026, 12, 1, tzinfo=timezone.utc),
            changed=None, codes=None):
    return SimpleNamespace(committee_codes=list(codes or [code]),
        id=uuid.uuid4(), oj_reference=oj, committee_code=code, committee_name=f"Committee {code}",
        meeting_date=day, meeting_reference=oj, title=f"Committee {code}: committee meeting agenda, {day}",
        public_url=f"https://example.invalid/{oj}/agenda", agenda_pdf_url=f"https://example.invalid/{oj}/agenda",
        body_txt=body, body_html=f"<p>{body}</p>", items=[], procedure_refs=list(refs),
        rapporteurs=["Rapporteur A"] if refs else [], document_count=len(refs) * 3, event_reference="1",
        source_url=f"https://example.invalid/emeeting/{oj}", first_seen=read, fetched_at=read,
        updated_at=changed or read,
    )


LONG = "Item 2: Data spaces. Documents: draft report, amendments 1 to 240, voting list. " * 10
AGENDAS = [
    _agenda("ITRE(2026)1214_1", "ITRE", date(2026, 12, 14), refs=("2099/0001(COD)",), body=LONG,
            read=datetime(2026, 12, 10, 9, tzinfo=timezone.utc)),
    # Read on 1 Dec, a document added on 12 Dec: the change date is the 12th, the first read stays the 1st.
    _agenda("LIBE(2026)1211_1", "LIBE", date(2026, 12, 11), changed=datetime(2026, 12, 12, 7, tzinfo=timezone.utc)),
    _agenda("CJ13(2026)1214_1", "BUDG", date(2026, 12, 14), refs=("2099/0002(COD)",)),
    _agenda("CJ05(2026)1214_1", "ITRE", date(2026, 12, 14)),   # a joint meeting filed under ITRE, sorts first
    _agenda("BUDG(2026)1214_1", "BUDG", date(2026, 12, 14)),
    _agenda("BUDG(2026)1214_2", "BUDG", date(2026, 12, 14)),
    _agenda("ENVI(2099)0302_1", "ENVI", FUTURE, body="Item 3: Water resilience " + LONG),
    _agenda("ENVI(2001)0115_1", "ENVI", PAST, read=datetime(2026, 6, 5, tzinfo=timezone.utc)),
]
OLD_BUDG = SimpleNamespace(id=uuid.uuid4(), source="ep_committee_agenda", ep_committee_code="BUDG",
                           start_date=date(2026, 12, 14))
OLD_ITRE = SimpleNamespace(id=uuid.uuid4(), source="ep_committee_agenda", ep_committee_code="ITRE",
                           start_date=date(2026, 12, 14))
OLD_NONE = SimpleNamespace(id=uuid.uuid4(), source="ep_committee_agenda", ep_committee_code="EUDS",
                           start_date=date(2026, 7, 16))
OTHER_SOURCE = SimpleNamespace(id=uuid.uuid4(), source="ep_emeeting_agenda", ep_committee_code="ITRE",
                               start_date=date(2026, 12, 14))
EVENTS = [OLD_BUDG, OLD_ITRE, OLD_NONE, OTHER_SOURCE]


def _key(col):
    return col.key if hasattr(col, "key") else col.name


def _value(el):
    return el.value if isinstance(el, BindParameter) else el


def _holds(crit, row) -> bool:
    if isinstance(crit, Grouping):
        return _holds(crit.element, row)
    if isinstance(crit, BooleanClauseList):
        parts = [_holds(c, row) for c in crit.clauses]
        return any(parts) if crit.operator is operators.or_ else all(parts)
    assert isinstance(crit, BinaryExpression), type(crit)
    left, right, op = crit.left, crit.right, crit.operator
    if isinstance(right, CollectionAggregate):         # :value = ANY (column)
        col = right.element.element if isinstance(right.element, Grouping) else right.element
        return _value(left) in (getattr(row, _key(col)) or [])
    have, want = getattr(row, _key(left)), _value(right)
    if op is operators.eq:
        return have == want
    if op is operators.ge:
        return have is not None and have >= want
    if op is operators.le:
        return have is not None and have <= want
    if op is operators.ilike_op:
        return have is not None and want.strip("%").lower() in str(have).lower()
    raise AssertionError(f"operator the fake does not know: {op}")


class _Query:
    def __init__(self, model, rows):
        self.model, self.rows, self.criteria, self.orders = model, rows, [], []
        self.column_descriptions = [{"entity": model}]
        self._offset, self._limit = 0, None

    def filter(self, *criteria):
        for c in criteria:
            str(c.compile(dialect=postgresql.dialect()))      # Postgres must accept it
        self.criteria.extend(criteria)
        return self

    def order_by(self, *clauses):
        for c in clauses:
            str(c.compile(dialect=postgresql.dialect()))
        self.orders.extend(clauses)
        return self

    def offset(self, n):
        self._offset = n
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matching(self):
        return [r for r in self.rows if all(_holds(c, r) for c in self.criteria)]

    def count(self):
        return len(self._matching())

    def all(self):
        rows = self._matching()
        for clause in reversed(self.orders):
            desc, col = False, clause
            while isinstance(col, UnaryExpression):      # desc(), nullslast(desc()), asc()
                desc = desc or col.modifier is operators.desc_op
                col = col.element
            rows.sort(key=lambda r, k=_key(col): str(getattr(r, k)), reverse=desc)
        rows = rows[self._offset:]
        return rows[: self._limit] if self._limit is not None else rows

    def first(self):
        rows = self.all()
        return rows[0] if rows else None


class FakeSession:
    def query(self, model):
        return _Query(model, {EpEmeetingAgenda: AGENDAS, EUCalendarEvent: EVENTS}[model])


def _request():
    return Request({"type": "http", "method": "GET", "path": "/api/v1/committee-agendas", "query_string": b"",
                    "headers": [], "server": ("test", 80), "scheme": "http"})


def _list(module=v1, **kw):
    args = dict(committee=None, procedure_reference=None, q=None, upcoming=False, published_from=None,
                published_to=None, updated_from=None, updated_to=None, body_threshold=500, limit=10, page=1)
    args.update(kw)
    return module.list_committee_agendas(request=_request(), user=None, db=FakeSession(), **args)


def _refs(env):
    return [r.external_id for r in env.data]


def test_the_list_reads_the_emeeting_agendas_newest_meeting_first():
    env = _list()
    assert env.total == 8
    assert _refs(env)[:2] == ["ENVI(2099)0302_1", "BUDG(2026)1214_1"]
    assert _refs(env)[-1] == "ENVI(2001)0115_1"


def test_each_row_carries_the_agendas_own_fields_and_says_what_it_lacks():
    itre = next(r for r in _list().data if r.external_id == "ITRE(2026)1214_1")
    source = AGENDAS[0]
    assert itre.id == str(source.id) and itre.committee_code == "ITRE" and itre.committee_name == "Committee ITRE"
    assert itre.meeting_date == itre.document_date == date(2026, 12, 14)
    assert itre.agenda_url == source.agenda_pdf_url and itre.public_url == source.public_url
    assert itre.source_url == source.source_url
    assert itre.procedure_refs == ["2099/0001(COD)"] and itre.rapporteurs == ["Rapporteur A"] and itre.document_count == 3
    assert itre.has_body and itre.body_txt == LONG and itre.body_html == f"<p>{LONG}</p>"
    assert itre.creation_date == source.first_seen
    assert itre.updated_date == source.updated_at
    libe = next(r for r in _list().data if r.external_id == "LIBE(2026)1211_1")
    assert libe.updated_date == datetime(2026, 12, 12, 7, tzinfo=timezone.utc) and libe.creation_date != libe.updated_date
    assert itre.joint_meeting is False
    joint = next(r for r in _list().data if r.external_id == "CJ13(2026)1214_1")
    assert joint.joint_meeting is True and joint.committee_code == "BUDG" and joint.has_body is False


@pytest.mark.parametrize("kw, expected", [
    ({"committee": "envi"}, ["ENVI(2099)0302_1", "ENVI(2001)0115_1"]),
    ({"committee": " BUDG "}, ["BUDG(2026)1214_1", "BUDG(2026)1214_2", "CJ13(2026)1214_1"]),
    ({"procedure_reference": "2099/0002(COD)"}, ["CJ13(2026)1214_1"]),
    ({"q": "water resilience"}, ["ENVI(2099)0302_1"]),
    ({"q": "cj13"}, ["CJ13(2026)1214_1"]),
    ({"upcoming": True}, ["ENVI(2099)0302_1"]),
    ({"published_from": date(2026, 12, 14), "published_to": date(2026, 12, 14), "committee": "ITRE"},
     ["CJ05(2026)1214_1", "ITRE(2026)1214_1"]),
    ({"updated_from": datetime(2026, 12, 10, tzinfo=timezone.utc)}, ["ITRE(2026)1214_1", "LIBE(2026)1211_1"]),
    ({"updated_from": datetime(2026, 12, 11, tzinfo=timezone.utc)}, ["LIBE(2026)1211_1"]),
    ({"updated_to": datetime(2026, 6, 30, tzinfo=timezone.utc)}, ["ENVI(2001)0115_1"]),
])
def test_each_filter(kw, expected):
    assert _refs(_list(**kw)) == expected


def test_pages():
    env = _list(limit=2, page=2)
    assert env.total == 8 and _refs(env) == ["BUDG(2026)1214_2", "CJ05(2026)1214_1"]


def test_the_body_threshold_decides_has_body():
    by_ref = {r.external_id: r for r in _list(body_threshold=10).data}
    assert by_ref["CJ13(2026)1214_1"].has_body is True


def _one(raw, module=v1):
    return module.get_committee_agenda_detail(event_id=raw, body_threshold=500, user=None, db=FakeSession())


def test_the_item_route_takes_the_id_and_the_parliaments_reference():
    assert _one(str(AGENDAS[0].id)).external_id == "ITRE(2026)1214_1"
    assert _one("itre(2026)1214_1").external_id == "ITRE(2026)1214_1"
    assert _one(" CJ13(2026)1214_1 ").joint_meeting is True


def test_an_id_from_before_15_december_answers_with_that_committees_own_agenda_of_the_day():
    # BUDG met twice that day and sat in a joint meeting: its own first agenda, not the joint one.
    assert _one(str(OLD_BUDG.id)).external_id == "BUDG(2026)1214_1"
    # ITRE's joint meeting sorts before its own agenda: still its own.
    assert _one(str(OLD_ITRE.id)).external_id == "ITRE(2026)1214_1"


@pytest.mark.parametrize("raw", [str(OLD_NONE.id), str(OTHER_SOURCE.id), str(uuid.uuid4()), "ITRE(2026)0101_9", ""])
def test_what_it_cannot_resolve_is_a_404(raw):
    with pytest.raises(HTTPException) as e:
        _one(raw)
    assert e.value.status_code == 404 and e.value.detail["reason_code"] == "not_found"


def test_v2_delegates_to_the_same_handlers_and_nothing_runs_on_the_event_loop():
    assert _refs(_list(module=v2)) == _refs(_list())
    assert _one("ITRE(2026)1214_1", module=v2).external_id == "ITRE(2026)1214_1"
    for module in (v1, v2):
        for name in ("list_committee_agendas", "get_committee_agenda_detail"):
            assert not inspect.iscoroutinefunction(getattr(module, name)), f"{module.__name__}.{name}"


def test_the_v2_docs_point_at_v2_and_carry_the_coverage_note():
    from main import app
    routes = {r.path: r for r in app.routes if getattr(r, "path", "").startswith("/api/v2/parliament/committee-agendas")}
    assert set(routes) == {"/api/v2/parliament/committee-agendas", "/api/v2/parliament/committee-agendas/{event_id}"}
    for r in routes.values():
        assert "/api/v1/" not in r.description and "What it does not cover" in r.description
        assert "—" not in r.summary and "—" not in r.description


def test_the_emeeting_route_filters_on_the_change_date_too():
    import asyncio
    from api.v1 import ep_emeeting
    env = asyncio.run(ep_emeeting.list_emeeting_agendas(
        request=_request(), committee=None, procedure_ref=None, q=None, published_from=None, published_to=None,
        updated_from=datetime(2026, 12, 11, tzinfo=timezone.utc), updated_to=None, limit=25, page=1, user=None,
        db=FakeSession()))
    assert [r.oj_reference for r in env.data] == ["LIBE(2026)1211_1"]
    assert env.data[0].updated_date == datetime(2026, 12, 12, 7, tzinfo=timezone.utc)


# --- O277 (16 Dec 2026): a joint meeting is listed under every committee taking part ----------

def test_a_joint_meeting_is_found_under_each_of_its_committees(monkeypatch):
    rows = [
        _agenda("CJ13(2026)1214_1", "BUDG", date(2026, 12, 14), codes=["BUDG", "CONT"]),
        _agenda("CONT(2026)1210_1", "CONT", date(2026, 12, 10)),
        _agenda("BUDG(2026)1214_1", "BUDG", date(2026, 12, 14)),
    ]
    import sys
    monkeypatch.setattr(sys.modules[__name__], "AGENDAS", rows)
    for module in (v1, v2):
        assert sorted(_refs(_list(module, committee="cont"))) == ["CJ13(2026)1214_1", "CONT(2026)1210_1"]
        assert sorted(_refs(_list(module, committee="BUDG"))) == ["BUDG(2026)1214_1", "CJ13(2026)1214_1"]
        joint = next(r for r in _list(module, committee="CONT").data if r.external_id.startswith("CJ"))
        assert joint.committee_code == "BUDG" and joint.committee_codes == ["BUDG", "CONT"] and joint.joint_meeting


def test_an_agenda_without_a_list_yet_still_names_its_committee(monkeypatch):
    import sys
    row = _agenda("ENVI(2026)1201_1", "ENVI", date(2026, 12, 1))
    row.committee_codes = []          # a row written before the first run after migration 332
    monkeypatch.setattr(sys.modules[__name__], "AGENDAS", [row])
    assert _list(v1).data[0].committee_codes == ["ENVI"]


def test_the_emeeting_route_finds_a_joint_meeting_under_each_committee(monkeypatch):
    """/parliament/emeeting reads the same table: the same filter, the same list (v1 and v2)."""
    import asyncio
    import sys
    from api.v1 import ep_emeeting as em1
    from api.v2.parliament import ep_emeeting as em2
    rows = [
        _agenda("CJ13(2026)1214_1", "BUDG", date(2026, 12, 14), codes=["BUDG", "CONT"]),
        _agenda("CONT(2026)1210_1", "CONT", date(2026, 12, 10)),
        _agenda("BUDG(2026)1214_1", "BUDG", date(2026, 12, 14)),
    ]
    monkeypatch.setattr(sys.modules[__name__], "AGENDAS", rows)
    kw = dict(procedure_ref=None, q=None, published_from=None, published_to=None, updated_from=None,
              updated_to=None, limit=25, page=1, user=None, db=FakeSession())
    for module in (em1, em2):
        env = asyncio.run(module.list_emeeting_agendas(request=_request(), committee="cont", **kw))
        assert sorted(r.oj_reference for r in env.data) == ["CJ13(2026)1214_1", "CONT(2026)1210_1"]
        assert next(r for r in env.data if r.oj_reference.startswith("CJ")).committee_codes == ["BUDG", "CONT"]
