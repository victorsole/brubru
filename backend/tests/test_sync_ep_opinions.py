"""Committee opinions from EP Open Data: main() against fake records and a fake store."""
from datetime import date

import pytest

import scripts.sync_ep_opinions as job


class _Conn:
    def close(self):
        pass


def _ids(kind, n):
    return [{"identifier": f"ITRE-{kind}-{700000 + i}"} for i in range(n)]


def _record(identifier):
    return {"data": [{"identifier": identifier, "epNumber": "PE700.001", "document_date": "2025-12-03",
                      "is_realized_by": [{"language": "http://x/ENG", "title_alternative": {"en":
                          "OPINION - of the Committee on X - on the regulation - (COM(2025)0726 - 2025/0726(COD)) "
                          "- Rapporteur for opinion: Sofie Eriksson"}}]}]}


def _run(monkeypatch, argv=("--apply",), listing=800, held=(), unnamed=None, migrated=True, broken=()):
    stored = []

    def get(path, attempts=4):
        if path.startswith("meps?"):
            return {"data": []}
        if path.startswith("committee-documents?"):
            kind = "PA" if "DRAFT" in path else "AD"
            return {"data": _ids(kind, listing)}
        identifier = path.split("/")[1].split("?")[0]
        if identifier in broken or "*" in broken:
            raise RuntimeError("EP API unreachable (last answer: HTTP 503)")
        return _record(identifier)

    monkeypatch.setattr(job, "_get", get)
    monkeypatch.setattr(job.rw, "connect", lambda: _Conn())
    monkeypatch.setattr(job, "read_held", lambda c: (set(held), dict(unnamed or {}), migrated))
    monkeypatch.setattr(job, "store", lambda rows, u: stored.extend(rows))
    return job.main(list(argv)), stored


def test_the_record_becomes_a_row(monkeypatch):
    row = job.row_of("ITRE-AD-781230", "AD", _record("ITRE-AD-781230"))
    assert row["document_type"] == "AD" and row["committee_code"] == "ITRE"
    assert row["procedure_reference"] == "2025/0726(COD)" and row["rapporteur_name"] == "Sofie Eriksson"
    assert row["document_date"] == date(2025, 12, 3) and row["doceo_url"].endswith("ITRE-AD-781230_EN.docx")


def test_the_rapporteur_is_the_member_the_record_names(monkeypatch):
    body = _record("ITRE-AD-781230")
    body["data"][0]["workHadParticipation"] = [
        {"participation_role": "def/ep-roles/RAPPORTEUR_SHADOW_OPINION", "had_participant_person": ["person/1"]},
        {"participation_role": "def/ep-roles/RAPPORTEUR_OPINION", "had_participant_person": ["person/2"]}]
    monkeypatch.setattr(job, "_get", lambda p: {"data": [
        {"identifier": "1", "givenName": "Shadow", "familyName": "Member"},
        {"identifier": "2", "givenName": "Monika", "familyName": "Hohlmeier"}]})
    assert job.row_of("ITRE-AD-781230", "AD", body, job.member_names())["rapporteur_name"] == "Monika Hohlmeier"


def test_only_documents_not_held_are_read(monkeypatch):
    held = [d["identifier"] for d in _ids("AD", 800)] + [d["identifier"] for d in _ids("PA", 797)]
    rc, stored = _run(monkeypatch, held=held)
    assert rc == 0 and sorted(r["ep_identifier"] for r in stored) == [
        "ITRE-PA-700797", "ITRE-PA-700798", "ITRE-PA-700799"]
    assert {r["document_type"] for r in stored} == {"PA"}


def test_a_short_list_an_unapplied_migration_and_a_dry_run_write_nothing(monkeypatch):
    assert _run(monkeypatch, listing=10) == (1, [])
    assert _run(monkeypatch, migrated=False) == (1, [])
    assert _run(monkeypatch, argv=()) == (0, [])


def test_unanswered_records_are_degraded_and_none_answered_fails(monkeypatch, capsys):
    rc, stored = _run(monkeypatch, argv=("--apply", "--limit", "3"), broken=("ITRE-PA-700799",))
    assert rc == 0 and len(stored) == 2 and "[SYNC_STATUS] degraded: 1 records unanswered" in capsys.readouterr().out
    rc, stored = _run(monkeypatch, broken=("*",))
    assert rc == 1 and not stored


@pytest.mark.parametrize("constraint_left, migrated", [((1,), False), (None, True)])
def test_the_old_unique_key_on_the_pe_number_is_read_as_not_migrated(constraint_left, migrated):
    class _Cur:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, *a):
            self.sql = sql

        def fetchall(self):
            return []

        def fetchone(self):
            assert "amendment_documents_pe_reference_key" in self.sql
            return constraint_left

    conn = type("C", (), {"cursor": lambda s: _Cur(), "rollback": lambda s: None})()
    assert job.read_held(conn)[2] is migrated
