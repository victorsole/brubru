"""/euco-members is composed from EU Whoiswho: the consilium page has answered a human check since
June (28 Dec 2026). The other walled reference routes say when they were read."""
from datetime import date, datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1 import _euco_members as directory
from api.v1 import european_council as v1
from api.v1._deps import api_user_with_rate_limit
from api.v2.european_council.european_council import members_router
from core.database import get_db

UTC = timezone.utc
STORED = v1.CouncilRegisterItemModel(
    id="00000000-0000-0000-0000-000000000001", content_type="euco_member", title="Members of the European Council",
    body_txt="Old list: Viktor ORBAN", public_url="https://www.consilium.europa.eu/en/european-council/members/",
    creation_date=datetime(2026, 6, 5, tzinfo=UTC), updated_date=datetime(2026, 6, 5, tzinfo=UTC))


def _seat(seat, name, position="Prime Minister", changed=datetime(2026, 12, 15, tzinfo=UTC), removed=None):
    return {"name": name, "position": position, "seat": seat, "fetched_at": datetime(2026, 12, 28, 3, tzinfo=UTC),
            "content_updated_at": changed, "removed_at": removed}


def _full():
    rows = [_seat(s, f"Head of {s}") for s in directory.STATES]
    rows += [_seat("President", "António COSTA", "President"),
             _seat("European Commission", "Ursula VON DER LEYEN", "President"),
             _seat("Cabinet of the President", "Pedro LOURTIE", "Head of Cabinet"),
             _seat("Hungary", "Viktor ORBÁN", removed=datetime(2026, 12, 20, tzinfo=UTC)),
             _seat(None, "Departed", removed=datetime(2026, 12, 20, tzinfo=UTC))]
    return rows


class _DB:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, statement, *a):
        # a departed member's row has no unit any more, and still dates the change
        assert "EURCOU" in str(statement) and "LEFT JOIN" in str(statement)
        return type("R", (), {"mappings": lambda _: self.rows})()


def _client(rows, monkeypatch):
    seen = []

    def stored_list(db, request, content_type, **params):
        seen.append(params)
        return type("E", (), {"data": [STORED]})()

    monkeypatch.setattr("api.v1.european_council._list", stored_list)
    monkeypatch.setattr("api.v1.european_council._detail", lambda db, item_id, kind: STORED)
    app = FastAPI()
    app.include_router(members_router, prefix="/api/v2/european-council")
    app.dependency_overrides[get_db] = lambda: _DB(rows)
    app.dependency_overrides[api_user_with_rate_limit] = lambda: object()
    return TestClient(app), seen


BASE = "/api/v2/european-council/euco-members"


def test_the_entry_lists_the_seats_the_directory_holds_today(monkeypatch):
    c, seen = _client(_full(), monkeypatch)
    one = c.get(BASE).json()["data"][0]
    assert one["id"] == STORED.id and one["public_url"] == directory.DIRECTORY_PAGE
    assert "Hungary: Head of Hungary, Prime Minister" in one["body_txt"] and "ORB" not in one["body_txt"]
    assert "President of the European Council: António COSTA" in one["body_txt"] and "LOURTIE" not in one["body_txt"]
    assert "read by Brubru on 2026-12-28" in one["body_txt"] and "<li><strong>Austria:" in one["body_html"]
    assert one["updated_date"].startswith("2026-12-20")        # a departure is a change
    assert c.get(f"{BASE}/{STORED.id}").json()["body_txt"] == one["body_txt"]
    assert all(seen[0][k] is None for k in ("q", "updated_from", "published_from"))


def test_the_filters_act_on_the_composed_entry(monkeypatch):
    c, seen = _client(_full(), monkeypatch)
    total = lambda q: c.get(f"{BASE}?{q}").json()["total"]
    assert total("q=costa") == 1 and total("q=orban") == 0 and total("published_from=2026-01-01") == 0
    assert total("updated_from=2026-12-19T00:00:00Z") == 1 and total("updated_from=2026-12-21T00:00:00Z") == 0
    assert total("updated_to=2026-12-19T00:00:00Z") == 0 and total("page=2") == 1
    assert c.get(f"{BASE}?page=2").json()["data"] == []
    # the stored row is read unfiltered: its own old text and dates must not decide
    assert all(p["q"] is None and p["updated_from"] is None and p["page"] == 1 for p in seen)


@pytest.mark.parametrize("missing, label", [("Malta", "Malta"), ("President", "President of the European Council"),
                                             ("European Commission", "President of the European Commission")])
def test_a_seat_the_directory_does_not_fill_is_named_as_not_listed(monkeypatch, missing, label):
    c, _ = _client([r for r in _full() if r["seat"] != missing], monkeypatch)
    one = c.get(BASE).json()["data"][0]
    assert f"\n{label}: not listed in EU Whoiswho on 2026-12-28\n" in one["body_txt"]
    assert "Austria: Head of Austria" in one["body_txt"] and "ORB" not in one["body_txt"]      # never the June entry
    assert one["public_url"] == directory.DIRECTORY_PAGE


def test_an_empty_directory_never_brings_the_june_entry_back(monkeypatch):
    c, _ = _client([], monkeypatch)
    one = c.get(BASE).json()["data"][0]
    assert "holds no EU Whoiswho listing" in one["body_txt"] and "ORB" not in one["body_txt"]
    assert c.get(f"{BASE}/{STORED.id}").json()["body_txt"] == one["body_txt"]


def test_the_walled_reference_routes_say_when_they_were_read():
    from api.v2.eurogroup import eurogroup as eg
    from api.v2.european_council import european_council as ec

    for router in (eg.members_router, eg.about_router, eg.work_programme_router, ec.about_router,
                   ec.strategic_agenda_router, ec.euro_summit_router):
        listing = next(r for r in router.routes if "{" not in r.path)
        assert "Read from consilium.europa.eu on 5 June 2026" in listing.description, listing.path
    assert "Synced from" not in v1.MEMBERS_DESCRIPTION
