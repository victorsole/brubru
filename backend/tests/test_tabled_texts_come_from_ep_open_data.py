"""Every report and motion tabled in plenary, dated, from EP Open Data (15 Oct 2026).

plenary-tabled-texts held 46 texts since July 2024 (the 'texts submitted' page lists one
session) and none carried a document_date."""
from datetime import date

from scripts import sync_plenary_tabled_texts as job

REPORT = {
    "identifier": "A-10-2025-0001", "document_date": "2025-01-17",
    "title_dcterms": {"en": "REPORT on the draft Council directive as regards VAT rules for the digital age"},
    "is_realized_by": [{"language": "http://publications.europa.eu/resource/authority/language/ENG",
                        "title_alternative": {"en": "REPORT - ... - (15159/2024 - C10-0170/2024 - 2022/0407(CNS)) - "
                                                     "Committee on Economic and Monetary Affairs - Rapporteur: Ľudovít Ódor"},
                        "is_embodied_by": [{"format": "http://publications.europa.eu/resource/authority/file-type/PDF",
                                            "is_exemplified_by": "distribution/reds_iPlRp/A-10-2025-0001/A-10-2025-0001_en.pdf"}]}],
    "workHadParticipation": [
        {"id": "eli/dl/participation/A-10-2025-0001-257010", "participation_role": "def/ep-roles/RAPPORTEUR",
         "participation_in_name_of": "org/ECON"},
        {"id": "eli/dl/participation/A-10-2025-0001-ECON", "participation_role": "def/ep-roles/AUTHOR",
         "participation_in_name_of": "org/ECON"}],
}


def test_a_report_is_dated_with_its_procedure_rapporteur_and_committee():
    row = job.describe(REPORT)
    assert row["ref"] == "A10/2025/0001" and row["day"] == date(2025, 1, 17)
    assert row["proc"] == "2022/0407(CNS)" and row["rapporteur"] == "Ľudovít Ódor" and row["mep"] == "257010"
    assert row["committees"] == ["ECON"]
    assert row["pdf"] == "https://data.europarl.europa.eu/distribution/reds_iPlRp/A-10-2025-0001/A-10-2025-0001_en.pdf"
    assert row["html"] == "https://www.europarl.europa.eu/doceo/document/A-10-2025-0001_EN.html"


def test_a_motions_author_is_a_group_not_a_committee():
    motion = dict(REPORT, identifier="B-10-2025-0265",
                  workHadParticipation=[{"id": "x-ECR", "participation_role": "def/ep-roles/AUTHOR",
                                         "participation_in_name_of": "org/ECR"}])
    row = job.describe(motion)
    assert row["ref"] == "B10/2025/0265" and row["committees"] == []


def test_the_write_never_blanks_text_or_committees():
    sql = str(job.UPSERT)
    assert "length(coalesce(EXCLUDED.full_text, '')) >= 500" in sql
    assert "cardinality(EXCLUDED.committees) > 0" in sql
    assert "document_date = coalesce(EXCLUDED.document_date, plenary_tabled_texts.document_date)" in sql


def test_a_reports_committee_is_read_from_the_author_organisation_and_rc_is_a_tabled_text():
    """27 Dec 2026: 590 of 625 reports had no committee; joint motions were never read."""
    report = dict(REPORT, identifier="A-10-2025-0039", workHadParticipation=[
        {"had_participant_organization": ["org/CONT"], "participation_role": "def/ep-roles/AUTHOR"}])
    assert job.describe(report)["committees"] == ["CONT"]
    assert job.reference_of("RC-10-2026-0497") == "RC10/2026/0497"


def test_the_route_answers_by_reference_and_by_id_and_refuses_an_unknown_one(monkeypatch):
    import asyncio
    from datetime import datetime
    from types import SimpleNamespace

    import pytest
    from fastapi import HTTPException

    from api.v1 import texts_adopted as v1
    from api.v2.parliament.texts_adopted import texts_submitted_router

    assert "/plenary-tabled-texts/{ta_reference:path}" in [r.path for r in texts_submitted_router.routes]
    row = SimpleNamespace(
        id="00000000-0000-0000-0000-000000000002", ta_reference="A10/2025/0039", title="Discharge",
        description=None, text_type="other", procedure_ref=None, parliamentary_term=10, full_text="x " * 400,
        adoption_date=None, committees=["CONT"], rapporteur_name=None, rapporteur_mep_id=None,
        celex_number=None, vote_results=None, related_documents=None, source_url="https://example.invalid",
        full_text_url=None, pdf_url=None, document_date=date(2025, 3, 1), scraped_at=datetime(2025, 3, 2),
        first_seen=datetime(2025, 3, 2), last_updated=datetime(2025, 3, 2))
    monkeypatch.setattr(v1, "resolve_row", lambda db, model, raw, natural_keys: row if raw == "A10/2025/0039" else None)
    item = asyncio.run(v1.get_text_tabled_detail("A10/2025/0039", db=None))
    assert item.document_date == date(2025, 3, 1) and item.public_url and item.body_txt
    with pytest.raises(HTTPException) as err:
        asyncio.run(v1.get_text_tabled_detail("A10/2025/9999", db=None))
    assert err.value.status_code == 404
