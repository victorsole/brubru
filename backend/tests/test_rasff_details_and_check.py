"""RASFF: recent notifications carry their own record's hazards and measures and no contact person;
the iRASFF check says "not run" when the API fails, never "nothing missing" (27 Dec 2026)."""
import pathlib
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import check_rasff_irasff as check  # noqa: E402
from services.scrapers import commission_rasff as rasff  # noqa: E402

LIST = {"totalPages": 1, "notifications": [
    {"notifId": 1, "reference": "2026.1", "subject": "A hazard", "ecValidationDate": datetime.now().strftime("%d-%m-%Y 10:00:00")},
    {"notifId": 2, "reference": "2020.1", "subject": "An old one", "ecValidationDate": "01-01-2020 10:00:00"}]}
RECORD = {"lastUpdate": "09-11-2026 11:07:21", "notificationBasis": {"description": "official control"},
          "product": {"description": "chips", "findings": [{"name": "glycidyl esters", "outcome": "7609 ug/kg"}],
                      "measures": [{"takenBy": {"organizationName": "Switzerland"},
                                    "actionTaken": {"description": "recall from consumer"}}]},
          "additionalInformations": [{"contactPerson": "person@example.org"}]}


class _Response:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def test_only_recent_notifications_are_read_in_full(monkeypatch):
    asked = []
    monkeypatch.setattr(rasff, "_already_read", lambda since: set())
    monkeypatch.setattr(rasff.requests, "post", lambda *a, **k: _Response(LIST))
    monkeypatch.setattr(rasff.requests, "get", lambda url, **k: asked.append(url) or _Response(RECORD))
    monkeypatch.setattr(rasff.time, "sleep", lambda s: None)
    recent, old = rasff.ingest_rasff()
    assert len(asked) == 1 and "/id/1/" in asked[0]
    for line in ("Hazard: glycidyl esters 7609 ug/kg", "Measure by Switzerland: recall from consumer",
                 "Product: chips", "Last updated: 09-11-2026"):
        assert line in recent.body_txt
    assert "person@example.org" not in recent.body_txt and "Hazard" not in old.body_txt


def test_an_api_that_fails_is_a_check_not_run(monkeypatch, capsys):
    monkeypatch.setattr(check.requests, "get", lambda *a, **k: _Response({}, 500))
    monkeypatch.setattr(check.rw, "connect", lambda: (_ for _ in ()).throw(AssertionError("not reached")))
    assert check.run(today=date(2026, 12, 27)) == 0
    assert "[SYNC_STATUS] degraded: check not run: iRASFF answered HTTP 500" in capsys.readouterr().out


def test_an_api_that_answers_is_compared(monkeypatch, capsys):
    class _Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, *a): pass
        def fetchall(self): return [("1",)]

    conn = type("C", (), {"cursor": lambda self: _Cur(), "rollback": lambda self: None})()
    monkeypatch.setattr(check.rw, "connect", lambda: conn)
    monkeypatch.setattr(check.requests, "get", lambda *a, **k: _Response([{"NOTIF_ID": 1}, {"NOTIF_ID": 2}]))
    assert check.run(today=date(2026, 12, 27)) == 1
    assert "not stored 1" in capsys.readouterr().out


def test_notifications_without_a_record_are_read_before_the_newest(monkeypatch):
    today = datetime.now(timezone.utc)
    items = [rasff.Item(body_code="commission", item_type="rasff_notification", title=str(n), summary="",
                        public_url=f"u{n}", body_txt="Reference: x", body_html="", guid=str(n),
                        document_date=today - timedelta(days=n)) for n in range(1, 6)]
    asked = []
    monkeypatch.setattr(rasff, "_already_read", lambda since: {"u1", "u2", "u4"})
    monkeypatch.setattr(rasff, "_detail", lambda nid: asked.append(nid) or RECORD)
    monkeypatch.setattr(rasff.time, "sleep", lambda s: None)
    monkeypatch.setattr(rasff, "DETAIL_MAX", 3)
    rasff._add_details(items, today - timedelta(days=45))
    assert asked == ["3", "5", "1"]


def test_an_unreadable_table_keeps_newest_first(monkeypatch):
    import core.database
    monkeypatch.setattr(core.database, "SessionLocal", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    assert rasff._already_read(datetime.now(timezone.utc)) == set()
