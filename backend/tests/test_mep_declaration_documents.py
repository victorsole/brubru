"""Both kinds of MEP declaration become items; the page-link rows keep their own ids."""
from datetime import date

from scripts import sync_mep_declarations_documents as job

DOC = {"identifier": "DCI-1-2025-03-11-9", "document_date": "2025-03-11", "awarenessOfConflict": False,
       "title_dcterms": {"en": "Declaration on awareness of conflicts of interest - X"},
       "is_realized_by": [{"id": "eli/dl/doc/DCI-1/en", "is_embodied_by": [
           {"is_exemplified_by": "distribution/doc/DCI-1-2025-03-11-9_en.pdf"}]}],
       "workHadParticipation": [{"inCapacityOf": {"capacityActivityLabel": "Rapporteur\nECON"}}]}
PDF = ("https://www.europarl.europa.eu/erpl-app-public/mep-documents/DPI/10/"
       "47102ef9-9169-4110-9b64-a7e423f074c0_1721146800271.pdf")


def test_a_conflict_declaration_carries_its_date_and_pdf():
    item = job.conflict_item(DOC)
    assert item.public_url == "https://data.europarl.europa.eu/distribution/doc/DCI-1-2025-03-11-9_en.pdf"
    assert item.guid == DOC["identifier"] and item.document_date.isoformat() == "2025-03-11T00:00:00+00:00"
    assert "no awareness" in item.body_txt and "Rapporteur ECON" in item.body_txt


def test_a_declaration_without_a_pdf_is_not_an_item():
    assert job.conflict_item({**DOC, "is_realized_by": []}) is None


def test_only_financial_pdfs_are_taken_from_a_member_page():
    items = job.financial_items("124701", "Name", [
        ("Original declaration - 16-07-2024 (88 KB)", PDF),
        ("Declaration - Rapporteur", "https://data.europarl.europa.eu/distribution/doc/DCI-1_en.pdf")])
    assert [i.public_url for i in items] == [PDF]
    assert items[0].document_date.date() == date(2024, 7, 16)
    assert items[0].guid.startswith("DPI-124701-") and "text is in the PDF" in items[0].body_txt


def test_the_slice_rotates_through_every_member():
    members = list(range(10))
    seen = set()
    for n in range(4):
        seen.update(job.rotating_slice(members, 3, date.fromordinal(date(2026, 12, 27).toordinal() + n)))
    assert seen == set(members)


def test_a_short_page_does_not_end_the_year(monkeypatch):
    pages = {0: [DOC], 500: [{**DOC, "identifier": "DCI-2"}]}
    monkeypatch.setattr(job.epod, "get_data", lambda path, **p: pages.get(p["offset"], []))
    assert len(job.conflict_items([2025])) == 2
