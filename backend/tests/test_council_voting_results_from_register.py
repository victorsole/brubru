"""/council-voting-results is built from the voting-result sheets of the Council's register, with the
tally joined by document number; ids saved from the old table keep resolving (27 Dec 2026)."""
import pathlib
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api.v1._deps import api_user_with_rate_limit  # noqa: E402
from api.v2.council.council_register import votes_router  # noqa: E402
from core.database import get_db  # noqa: E402
from scripts import sync_council_votes as sync  # noqa: E402

UTC = timezone.utc


def _sheet(n, ref, when, subject):
    number, year = ref.split("-")[1:3]
    return {"id": f"00000000-0000-0000-0000-00000000000{n}", "external_id": ref,
            "url": f"https://data.consilium.europa.eu/doc/document/{ref}/en/pdf",
            "title": f"Voting result - {subject} - Adoption of the legislative act - 4214th meeting of the Council",
            "body": f"{number} /26 VOTE 79 Interinstitutional File: 2026/0044 (COD) NOTE Subject: Voting result {subject} "
                    "4214th meeting of the COUNCIL OF THE EUROPEAN UNION (Transport, Telecommunications and Energy "
                    "Council (Transport)), 30 November 2026, Brussels",
            "published_date": when, "updated_at": when, "created_at": when}


SHEETS = [_sheet(1, "ST-16638-2026-INIT", datetime(2026, 11, 30, tzinfo=UTC), "REGULATION on wine names"),
          _sheet(2, "ST-9727-2026-INIT", datetime(2026, 5, 28, tzinfo=UTC), "DIRECTIVE on excise")]
TALLY = {"vote_key": "council-ST-16638-2026-INIT", "votes_for": 26, "votes_against": 1, "votes_abstention": 0,
         "country_breakdown": {"votes": {"BE": "for", "HU": "against"}, "confidence": "high"},
         "created_at": datetime(2026, 12, 8, tzinfo=UTC)}


class _Result(list):
    def mappings(self):
        return self


class _Old:
    document_ref = "ST 9727 2026 INIT"


class _DB:
    old = None

    def execute(self, statement, *a):
        return _Result([TALLY] if "ep_roll_call_votes" in str(statement) else SHEETS)

    def query(self, *a):
        return self

    def filter(self, *a):
        return self

    def first(self):
        return self.old


def _client(db):
    app = FastAPI()
    app.include_router(votes_router, prefix="/api/v2/council")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[api_user_with_rate_limit] = lambda: object()
    return TestClient(app)


def test_the_list_carries_the_sheet_and_the_tally():
    r = _client(_DB()).get("/api/v2/council/council-voting-results")
    assert r.status_code == 200 and r.json()["total"] == 2
    first, second = r.json()["data"]
    assert first["title"] == "REGULATION on wine names"
    assert (first["interinstitutional_ref"], first["council_configuration"], first["document_ref"]) == (
        "2026/0044(COD)", "TTE", "ST 16638 2026 INIT")
    assert (first["votes_for"], first["votes_against"], first["country_votes"]["HU"]) == (26, 1, "against")
    assert "against: 1 (HU)" in first["body_txt"] and first["updated_date"].startswith("2026-12-08")
    assert second["votes_for"] is None and "not read yet" in second["body_txt"]


def test_filters_and_incremental_sync():
    c = _client(_DB())
    get = lambda q: [d["document_ref"] for d in c.get(f"/api/v2/council/council-voting-results?{q}").json()["data"]]
    assert get("q=excise") == ["ST 9727 2026 INIT"]
    assert get("published_from=2026-11-01") == ["ST 16638 2026 INIT"]
    assert get("updated_from=2026-12-01T00:00:00Z") == ["ST 16638 2026 INIT"]
    assert get("council_configuration=ECOFIN") == []


def test_an_id_saved_from_the_old_table_still_resolves():
    db = _DB()
    c = _client(db)
    assert c.get(f"/api/v2/council/council-voting-results/{SHEETS[0]['id']}").status_code == 200
    assert c.get("/api/v2/council/council-voting-results/5384199d-d085-4910-8627-4885701239ab").status_code == 404
    db.old = _Old()
    r = c.get("/api/v2/council/council-voting-results/5384199d-d085-4910-8627-4885701239ab")
    assert r.status_code == 200 and r.json()["document_ref"] == "ST 9727 2026 INIT"
    # A1's id contract: an id that is not a UUID is refused as malformed (422), never looked up.
    assert c.get("/api/v2/council/council-voting-results/not-an-id").status_code == 422


class _Session:
    def __init__(self, newest, rows):
        self.newest, self.rows, self.added = newest, rows, []

    def execute(self, statement, params=None):
        sql = str(statement)
        return type("R", (), {"scalar": lambda _: self.newest, "scalars": lambda _: [],
                              "mappings": lambda _: self.rows if "NOT EXISTS" in sql else []})()

    def add(self, row):
        self.added.append(row)

    def close(self):
        pass


def test_the_dry_run_lists_without_reading_and_fails_when_sheets_stop(monkeypatch, capsys):
    monkeypatch.setattr(sync, "fetch_pdf", lambda url: (_ for _ in ()).throw(AssertionError("no fetch")))
    rows = [{"external_id": "ST-1-2026-INIT", "url": "u", "title": "t", "published_date": SHEETS[0]["published_date"]}]
    db = _Session(datetime(2026, 12, 18, tzinfo=UTC), rows)
    monkeypatch.setattr(sync, "SessionLocal", lambda: db)
    assert sync.main([], today=date(2026, 12, 27)) == 0
    assert "ST-1-2026-INIT" in capsys.readouterr().out and not db.added
    assert sync.main([], today=date(2027, 6, 1)) == 1


def test_a_sheet_whose_picture_cannot_be_read_gets_no_row(monkeypatch):
    rows = [{"external_id": "ST-1-2026-INIT", "url": "u", "title": "t", "published_date": SHEETS[0]["published_date"]}]
    db = _Session(datetime(2026, 12, 18, tzinfo=UTC), rows)
    monkeypatch.setattr(sync, "SessionLocal", lambda: db)
    monkeypatch.setattr(sync, "fetch_pdf", lambda url: b"%PDF")
    monkeypatch.setattr(sync, "parse_pdf", lambda pdf: {"has_vote_image": True, "vote_image": b"x"})
    monkeypatch.setattr(sync, "vision_extract", lambda *a, **k: None)
    assert sync.main(["--apply"], today=date(2026, 12, 27)) == 1 and not db.added


def test_a_withheld_reading_says_so_and_not_participating_is_listed():
    from api.v1._council_votes_from_register import sheet_from
    withheld = {**TALLY, "votes_for": None, "votes_against": None, "votes_abstention": None,
                "country_breakdown": {"votes": {}, "review": ["for: 25 rows"], "confidence": "low",
                                      "unverified_votes": {"DK": "for"}}}
    s = sheet_from(SHEETS[0], withheld)
    assert s.tally_confidence == "low" and s.votes_for is None and not s.country_votes
    assert "did not match the totals printed" in s.body_txt and "DK" not in s.body_txt
    opted = {**TALLY, "country_breakdown": {"votes": {"DK": "not_participating", "BE": "for"}, "confidence": "high"}}
    assert "not participating: 1 (DK)" in sheet_from(SHEETS[0], opted).body_txt
