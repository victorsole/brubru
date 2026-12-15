"""Who is Who serves the EU's whole directory (15 Dec 2026, migration 328).

Measured that day against the Publications Office's data: 10,107 units, 16,558 posts, 9,516 people; Brubru served
4,781 departments and 15,718 posts. The job built a department only where a named person sat, keyed by code or
English name; neither is unique, so units were merged (632 shared codes; 336 uncoded units with people under 120
names). A unit is now keyed by its URI, keeps the stored row it owns, and carries parent, type, names and contacts;
a post carries its start date, description, role, status and work contacts."""
import datetime as dt
import sys
from pathlib import Path

import pytest

from services.scrapers import who_is_who_ingest as wi
from tests.who_is_who_answers import CB, ORG, PERSON, MS, answers

_BACKEND = Path(__file__).resolve().parents[1]


def _by(rows, key, value):
    return next(r for r in rows if r[key] == value)


def test_every_unit_is_served_even_with_nobody_in_it():
    depts, _ = wi.build([], answers())
    assert {d["org_uri"] for d in depts} == {CB + "COMP", ORG + "COMP/A1", ORG + "COMP/A2", ORG + "COMP/B", ORG + "COMP/C"}
    assert _by(depts, "org_uri", ORG + "COMP/C")["official_count"] == 0


def test_two_units_with_one_name_and_no_code_stay_two():
    depts, offs = wi.build([], answers())
    a1, a2 = _by(depts, "org_uri", ORG + "COMP/A1"), _by(depts, "org_uri", ORG + "COMP/A2")
    assert a1["name"] == a2["name"] == "Finance" and a1["dept_key"] != a2["dept_key"]
    assert _by(offs, "name", "Ana ROSSI")["org_uri"] == ORG + "COMP/A1"
    assert _by(offs, "name", "Ben SMIT")["org_uri"] == ORG + "COMP/A2"


def test_a_stored_row_is_kept_by_the_unit_that_owns_it():
    # the old scheme merged both "Finance" units into one row keyed "finance": the unit with the most posts, here
    # a tie broken by URI, keeps it (and its id); the other gets a key of its own from its URI
    existing = [("finance", None, "Finance"), ("COMP", None, "Directorate-General for Competition")]
    depts, _ = wi.build(existing, answers())
    assert _by(depts, "org_uri", CB + "COMP")["dept_key"] == "COMP"
    assert _by(depts, "org_uri", ORG + "COMP/A1")["dept_key"] == "finance"
    assert _by(depts, "org_uri", ORG + "COMP/A2")["dept_key"] == "uri:COMP/A2"
    # once a row holds its unit's URI, that decides, whatever the name or code does next
    depts2, _ = wi.build([("finance", ORG + "COMP/A2", "Finance")], answers())
    assert _by(depts2, "org_uri", ORG + "COMP/A2")["dept_key"] == "finance"
    assert _by(depts2, "org_uri", ORG + "COMP/A1")["dept_key"] == "uri:COMP/A1"


def test_an_officials_key_is_unchanged_where_the_unit_keeps_its_row():
    # migration 113's key: person + unit key + position; GovClipping holds these ids
    _, offs = wi.build([("finance", None, "Finance")], answers())
    ana = _by(offs, "name", "Ana ROSSI")
    assert ana["official_key"] == wi.official_key(PERSON + "COM_1", "Ana ROSSI", "finance", "Head of Unit")


def test_a_unit_without_an_english_name_is_named_and_its_people_kept():
    depts, offs = wi.build([], answers())
    b = _by(depts, "org_uri", ORG + "COMP/B")
    assert b["name"] == "Unité B" and b["names"] == {"de": "Referat B", "fr": "Unité B"}
    assert _by(offs, "name", "Chloé DUPONT")["department"] == "Unité B"


def test_one_parent_an_eu_unit_first():
    depts, _ = wi.build([], answers())
    assert _by(depts, "org_uri", ORG + "COMP/A2")["parent_uri"] == CB + "COMP"   # the copy outside the set is not taken
    assert _by(depts, "org_uri", ORG + "COMP/A1")["parent_uri"] == CB + "COMP"


def test_type_label_where_the_source_has_one_and_the_code_always():
    depts, _ = wi.build([], answers())
    a1, a2 = _by(depts, "org_uri", ORG + "COMP/A1"), _by(depts, "org_uri", ORG + "COMP/A2")
    assert (a1["unit_type"], a1["unit_type_code"]) == ("Unit", "UNIT")
    assert (a2["unit_type"], a2["unit_type_code"]) == (None, "29")   # the source gives no label for numeric types


def test_contacts_of_a_unit_and_of_a_post():
    depts, offs = wi.build([], answers())
    assert _by(depts, "org_uri", CB + "COMP")["contact"] == {
        "emails": ["comp-greffe@ec.europa.eu"], "phones": ["+32-2-2991111"],
        "address": "Madou, Place Madou 1, 1210 Brussels, BEL", "homepages": ["https://competition-policy.ec.europa.eu"]}
    ana = _by(offs, "name", "Ana ROSSI")
    assert ana["contact"] == {"emails": ["ana.rossi@ec.europa.eu"], "phones": ["+32-229-12345"],
                              "address": "MADO 12/034, Madou, Place Madou 1, 1210 Brussels, BEL"}
    assert _by(offs, "name", "Ben SMIT")["contact"] is None
    assert "ana.rossi@ec.europa.eu" in ana["body_txt"] and "ana.rossi@ec.europa.eu" in ana["body_html"]


def test_a_post_carries_start_role_and_description_and_never_a_placeholder_date():
    _, offs = wi.build([], answers())
    ana = _by(offs, "name", "Ana ROSSI")
    assert ana["start_date"] == dt.date(2023, 2, 16) and ana["role"] == "Official (head of entity)"
    assert ana["description"] == "Leads the unit" and ana["membership_uri"] == MS + "1"
    assert _by(offs, "name", "Dora NAGY")["start_date"] is None          # 9999-12-31 is the source's "open"


def test_no_gender_or_nationality_is_ever_built():
    depts, offs = wi.build([], answers())
    keys = set().union(*(o.keys() for o in offs), *(d.keys() for d in depts))
    assert not {k for k in keys if any(w in k for w in ("gender", "sex", "citizen", "nationality"))}


def test_a_short_answer_stops_the_run_before_anything_is_built(monkeypatch):
    monkeypatch.setattr(wi, "fetch_rows", lambda **k: [{}] * 20000 if "subOrganizationOf+" in k["query"] and
                        "skos:prefLabel ?l }" not in k["query"] else [{}] * 10)
    monkeypatch.setattr(wi.time if hasattr(wi, "time") else __import__("time"), "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="a partial answer, nothing written"):
        wi.fetch_all(pause=0)


def test_every_answer_is_asked_with_its_own_query(monkeypatch):
    asked = []
    monkeypatch.setattr(wi, "fetch_rows", lambda **k: asked.append(k["query"]) or [{}] * 20000)
    wi.fetch_all(pause=0)
    assert len(asked) == 7 and len(set(asked)) == 7 and wi.QUERY in asked


def test_units_that_left_are_marked_and_a_mass_departure_refused(monkeypatch):
    sys.path.insert(0, str(_BACKEND))
    import importlib.util
    spec = importlib.util.spec_from_file_location("sync_who_is_who", _BACKEND / "scripts" / "sync_who_is_who.py")
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    calls = []

    class Conn:
        def __init__(self, listed):
            self.listed = listed

        def execute(self, stmt, params=None):
            calls.append((str(stmt), params))
            return [(k,) for k in self.listed]

    class Begin:
        def __init__(self, listed):
            self.c = Conn(listed)

        def __enter__(self):
            return self.c

        def __exit__(self, *a):
            return False

    class Engine:
        def __init__(self, listed):
            self.listed = listed

        def begin(self):
            return Begin(self.listed)

    monkeypatch.setattr(sync, "engine", Engine([f"k{i}" for i in range(100)]))
    assert sync._mark_departed_units({f"k{i}" for i in range(95)}) == 5
    assert calls[-1][1] == {"k": ["k95", "k96", "k97", "k98", "k99"]}
    with pytest.raises(RuntimeError, match="refusing to mark them removed"):
        sync._mark_departed_units({f"k{i}" for i in range(50)})


# The routes, called: the real queries compiled for PostgreSQL (a test that reads source cannot see a crash).
def _get(path, params):
    from api.v2.who_is_who import router
    from tests.test_funding_standard_phase2 import COMPILED, _OrmDb, _client
    COMPILED.clear()
    r = _client(router, _OrmDb()).get(path, params=params)
    return r, list(COMPILED)


def test_the_departments_list_hides_departed_units_and_takes_the_new_filters():
    r, sql = _get("/api/v2/who-is-who/departments", {})
    assert r.status_code == 200, r.text
    assert "who_is_who_departments.removed_at IS NULL" in sql[0]
    assert "ORDER BY who_is_who_departments.official_count DESC NULLS LAST" in sql[1]
    pid = "1f0c6a52-6f2e-4a55-9d7e-2b8f9f3c1d11"
    r, sql = _get("/api/v2/who-is-who/departments", {"parent_id": pid, "unit_type": "Unit", "order": "updated_asc"})
    assert r.status_code == 200, r.text
    assert "who_is_who_departments.parent_id = " in sql[0] and "who_is_who_departments.unit_type ILIKE" in sql[0]
    assert "ORDER BY who_is_who_departments.content_updated_at ASC" in sql[1]
    r, sql = _get("/api/v2/who-is-who/departments", {"updated_from": "2026-12-15"})
    assert "removed_at IS NULL" not in sql[0]                       # a sync window sees departures
    assert "who_is_who_departments.content_updated_at >= " in sql[0]


def test_a_reference_that_is_not_an_id_matches_nothing_never_the_top_units():
    r, sql = _get("/api/v2/who-is-who/departments", {"parent_id": "agri"})
    assert r.status_code == 200 and "false" in sql[0].lower() and "parent_id IS NULL" not in sql[0]
    r, sql = _get("/api/v2/who-is-who/officials", {"department_id": "agri"})
    assert r.status_code == 200 and "false" in sql[0].lower() and "department_id IS NULL" not in sql[0]


def test_the_officials_list_takes_a_unit_id():
    r, sql = _get("/api/v2/who-is-who/officials", {"department_id": "1f0c6a52-6f2e-4a55-9d7e-2b8f9f3c1d11"})
    assert r.status_code == 200, r.text
    assert "who_is_who_officials.department_id = " in sql[0] and "who_is_who_officials.removed_at IS NULL" in sql[0]


def test_an_item_carries_the_new_fields():
    import uuid
    from types import SimpleNamespace as NS
    from api.v1 import who_is_who as v1
    now = dt.datetime(2026, 12, 15, tzinfo=dt.timezone.utc)
    pid, did = uuid.uuid4(), uuid.uuid4()
    d = v1._to_dept(NS(id=did, org_uri=ORG + "COMP/A1", mnemonic=None, name="Finance", names={"en": "Finance"},
                       unit_type="Unit", unit_type_code="UNIT", parent_id=pid, institution_uri=CB + "COM", official_count=3,
                       contact={"emails": ["a@ec.europa.eu"], "address": "Madou"}, public_url="https://op.europa.eu/x",
                       body_txt="t", body_html="<p>t</p>", first_seen=now, content_updated_at=now, removed_at=None))
    assert d.parent_id == str(pid) and d.unit_type == "Unit" and d.contact.emails == ["a@ec.europa.eu"]
    assert d.contact.phones == [] and d.updated_date == now and d.removed_date is None
    o = v1._to_official(NS(id=uuid.uuid4(), name="Ana ROSSI", honorific="Ms", position="Head of Unit", department="Finance",
                           mnemonic=None, institution_uri=CB + "COM", person_uri=PERSON + "COM_1", public_url=None,
                           body_txt="t", body_html="<p>t</p>", first_seen=now, content_updated_at=now, removed_at=None,
                           membership_uri=MS + "1", department_id=did, start_date=dt.date(2023, 2, 16),
                           role="Official (head of entity)", position_status="Assignment", description="Leads the unit",
                           contact={"emails": ["ana.rossi@ec.europa.eu"], "phones": ["+32-229-12345"]}))
    assert o.department_id == str(did) and o.start_date == dt.date(2023, 2, 16) and o.contact.phones == ["+32-229-12345"]
    assert o.uri == MS + "1" and o.role == "Official (head of entity)"


def test_a_parent_inside_the_directory_wins_over_an_authority_entry_outside_it():
    units = {ORG + "COMP/B", CB + "COMP"}
    assert wi._parent(CB + "OUTSIDE " + ORG + "COMP/B", units) == ORG + "COMP/B"
    assert wi._parent(ORG + "COMP/B " + CB + "COMP", units) == CB + "COMP"      # both inside: the authority entry
    assert wi._parent(CB + "OUTSIDE", units) == CB + "OUTSIDE"                  # only one: kept (linked if it arrives)
    assert wi._parent("", units) is None


def test_no_contact_is_stored_as_sql_null_never_json_null():
    # 15 Dec 2026: the first load stored JSON null for 6,551 units and 8,464 posts without contacts, so
    # `contact IS NOT NULL` counted every row. none_as_null makes a Python None a database NULL.
    from sqlalchemy.dialects import postgresql
    from models.who_is_who import WhoIsWhoDepartment, WhoIsWhoOfficial
    for table, cols in ((WhoIsWhoDepartment.__table__, ("names", "contact")), (WhoIsWhoOfficial.__table__, ("contact",))):
        for c in cols:
            assert table.c[c].type.none_as_null, (table.name, c)
    stmt = postgresql.insert(WhoIsWhoOfficial.__table__).values(official_key="k", name="n", contact=None)
    assert stmt.compile(dialect=postgresql.dialect()).params["contact"] is None
