"""European Council conclusions by reference: main() against a fake register and a fake session."""
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

import core.database
import scripts.sync_euco_conclusions as job


def _cover(number, subject, concl=True, day="19 June 2026", n=1):
    return (f"EUCO {number}/26\n1\nEuropean Council Brussels, {day} (OR. en) EUCO {number}/26 CO EUR {number} "
            f"{f'CONCL {n} ' if concl else ''}NOTE From: General Secretariat To: Delegations "
            f"Subject: {subject} Delegations will find attached the text.\n\n1. Ukraine\n\nThe European Council said.")


REGISTER = {
    "ST-8-2026-INIT": _cover(8, "European Council meeting (18 and 19 June 2026) – Conclusions", n=2),
    "ST-8-2026-COR-2": _cover(8, "European Council meeting (18 and 19 June 2026) – Conclusions", day="30 June 2026"),
    "ST-1-2026-INIT": _cover(1, "European Council meeting (19 March 2026) – Conclusions", day="19 March 2026", n=1),
    "ST-10-2026-INIT": _cover(10, "European Council meeting", concl=False),          # a provisional agenda
    "ST-11-2026-INIT": _cover(11, "European Council meeting (19 March 2026) – minutes", concl=False),
    "ST-12-2026-INIT": _cover(12, "European Council meeting – Draft guidelines for conclusions", concl=False),
}


REAL_CLIENT = httpx.Client


def _client(register, broken=()):
    asked = []

    def handler(request):
        ref = request.url.path.split("/")[3]
        asked.append(ref)
        if ref in broken:
            return httpx.Response(403, text="<html>challenge</html>")
        if ref in register:
            return httpx.Response(200, content=b"%PDF" + register[ref].encode())
        return httpx.Response(404)


    def make(**kw):
        return REAL_CLIENT(transport=httpx.MockTransport(handler), **kw)

    return make, asked


class _Session:
    def __init__(self, held=()):
        self.held, self.added, self.commits = list(held), [], 0

    def query(self, model):
        return SimpleNamespace(filter=lambda *a: SimpleNamespace(all=lambda: self.held))

    def add(self, row):
        self.added.append(row)

    def commit(self):
        self.commits += 1

    def close(self):
        pass


def _run(monkeypatch, register=REGISTER, broken=(), held=(), argv=("--apply", "--from-year", "2026", "--to-year", "2026")):
    make, asked = _client(register, broken)
    db = _Session(held)
    monkeypatch.setattr(job.httpx, "Client", make)
    monkeypatch.setattr(job, "pdf_text", lambda data: data[4:].decode())
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    monkeypatch.setattr(core.database, "SessionLocal", lambda: db)
    return job.main(list(argv)), db, asked


def _held_row(n, concl):
    return SimpleNamespace(document_ref=f"ST {n} 2026 INIT", extra={"concl": concl} if concl else {},
                           item_key=f"euco_conclusions:st-{n}-2026-init", title="old", public_url="", pdf_url="",
                           source_url="", body_txt="", body_html="", document_date=None, fetched_at=None)


class _Weekday(job.datetime):
    day = 28                                  # 28 Dec 2026 is a Monday, 27 a Sunday

    @classmethod
    def now(cls, tz=None):
        return job.datetime(2026, 12, cls.day, 8, 0, tzinfo=tz)


@pytest.fixture(autouse=True)
def _monday(monkeypatch):
    monkeypatch.setattr(_Weekday, "day", 28)
    monkeypatch.setattr(job, "datetime", _Weekday)


def test_a_document_already_read_is_not_downloaded_again(monkeypatch, capsys):
    rc, db, asked = _run(monkeypatch, held=[_held_row(1, 1), _held_row(8, 2)])
    out = capsys.readouterr().out
    assert rc == 0 and "ST-1-2026-INIT" not in asked and "ST-8-2026-INIT" not in asked
    assert not db.added and "[SYNC_STATUS]" not in out and "2 held and not re-read" in out


def test_a_held_number_still_counts_towards_completeness(monkeypatch, capsys):
    rc, db, _ = _run(monkeypatch, held=[_held_row(1, 1)])
    assert [r.document_ref for r in db.added] == ["ST 8 2026 INIT"]
    assert "[SYNC_STATUS]" not in capsys.readouterr().out


def test_sunday_morning_and_a_row_without_its_number_are_read(monkeypatch):
    _, _, asked = _run(monkeypatch, held=[_held_row(1, None)], argv=("--from-year", "2026", "--to-year", "2026"))
    assert "ST-1-2026-INIT" in asked
    monkeypatch.setattr(_Weekday, "day", 27)
    _, _, asked = _run(monkeypatch, held=[_held_row(8, 2)], argv=("--from-year", "2026", "--to-year", "2026"))
    assert "ST-8-2026-INIT" in asked


def test_only_conclusions_are_stored_with_the_old_key_form(monkeypatch):
    rc, db, asked = _run(monkeypatch)
    assert rc == 0
    assert sorted(r.item_key for r in db.added) == ["euco_conclusions:st-1-2026-init", "euco_conclusions:st-8-2026-init"]
    assert not any("-COR-" in ref or "-REV-" in ref for ref in asked)
    row = next(r for r in db.added if r.item_key.endswith("st-8-2026-init"))
    assert (row.document_ref, row.document_date) == ("ST 8 2026 INIT", date(2026, 6, 19))
    assert row.title == "European Council meeting (18 and 19 June 2026) – Conclusions"
    assert "The European Council said." in row.body_txt and "<p>" in row.body_html
    assert "ST-37-2026-INIT" in asked and "ST-38-2026-INIT" not in asked      # 25 absences after 12


def test_a_changed_row_keeps_its_id_and_moves_its_change_date(monkeypatch):
    old = SimpleNamespace(id="keep", item_key="euco_conclusions:st-8-2026-init", title="old", public_url="x",
                          pdf_url="x", source_url="x", body_txt="one line", body_html="", extra={},
                          document_date=date(2026, 6, 19), document_ref="ST 8 2026 INIT", fetched_at=None,
                          content_type="euco_conclusions")
    rc, db, _ = _run(monkeypatch, held=[old])
    assert rc == 0 and old.id == "keep" and old.fetched_at is not None and "Ukraine" in old.body_txt
    assert [r.item_key for r in db.added] == ["euco_conclusions:st-1-2026-init"]


def test_dry_run_writes_nothing(monkeypatch):
    rc, db, _ = _run(monkeypatch, argv=("--from-year", "2026", "--to-year", "2026"))
    assert rc == 0 and not db.added and not db.commits


def test_a_wall_is_not_an_absence(monkeypatch, capsys):
    rc, db, _ = _run(monkeypatch, broken=("ST-9-2026-INIT",))
    assert rc == 0 and "[SYNC_STATUS] degraded" in capsys.readouterr().out
    rc, db, asked = _run(monkeypatch, broken=tuple(f"ST-{n}-2026-INIT" for n in range(1, 201)))
    assert rc == 1 and not db.added and len(asked) == 8


def test_no_conclusions_at_all_fails(monkeypatch):
    rc, db, _ = _run(monkeypatch, register={"ST-10-2026-INIT": REGISTER["ST-10-2026-INIT"]})
    assert rc == 1 and not db.added


def test_a_missing_conclusions_number_is_named_and_degrades(monkeypatch, capsys):
    register = {k: v for k, v in REGISTER.items() if k != "ST-1-2026-INIT"}
    rc, _, _ = _run(monkeypatch, register=register)
    out = capsys.readouterr().out
    assert rc == 0 and "[SYNC_STATUS] degraded: conclusions numbers not found: {2026: [1]}" in out


def test_a_full_set_is_not_degraded(monkeypatch, capsys):
    _run(monkeypatch)
    assert "[SYNC_STATUS]" not in capsys.readouterr().out
