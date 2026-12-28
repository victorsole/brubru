"""Decentralised EU agency procurement under the Funding & Tenders folder.

Every EU body runs its own tenders, grants and calls for expression of interest
on its own site — data that never reaches TED (below threshold) or the central
F&T Portal. Each is surfaced here as /api/v2/funding/{agency}-{tenders|grants|calls},
all grouped in the "Funding & Tenders" folder (tag v2-funding), backed by
economy_items (body_code = the agency, item_type = tender|grant|eoi_call).

One register_resource per agency-resource; add agencies incrementally.
"""
from __future__ import annotations

from fastapi import APIRouter

from ..economy_endpoints import register_resource

router = APIRouter()

# --- EFCA — European Fisheries Control Agency ----------------------------- #
register_resource(
    router, body_code="efca", item_type="tender", slug="efca-tenders",
    noun="EFCA calls for tender", body_name="the European Fisheries Control Agency",
    acronym="EFCA", tag="v2-funding",
    source="EFCA's procurement table (every procedure it lists) and each procedure's own page.",
    extra="EFCA procurement, the table from 2019, older closed procedures not kept (open and negotiated procedures). Each item "
          "carries `tender_reference`, `status` (EFCA's own Open/Closed, open only while the deadline "
          "is ahead) and `deadline`; `document_date` is the publication date of the linked Funding & "
          "Tenders notice, null where there is none. Calls for interest are at /efca-calls. Filter with q.",
    procurement=True, funding_standard=True,
)
register_resource(
    router, body_code="efca", item_type="eoi_call", slug="efca-calls",
    noun="EFCA calls for expression of interest", body_name="the European Fisheries Control Agency",
    acronym="EFCA", tag="v2-funding",
    source="EFCA's calls-for-expression-of-interest table and each call's own page.",
    extra="EFCA calls for expression of interest (experts, service providers). Each item carries "
          "`tender_reference`, `status` (open while the deadline is ahead) and `deadline`; "
          "`document_date` is the publication date of the linked Funding & Tenders notice. Filter with q.",
    procurement=True, funding_standard=True,
)

# --- Cedefop -------------------------------------------------------------- #
register_resource(
    router, body_code="cedefop", item_type="tender", slug="cedefop-tenders",
    noun="Cedefop calls for tender", body_name="Cedefop", acronym="Cedefop", tag="v2-funding",
    source="every page of the Cedefop public-procurement listing and each procedure's own page.",
    extra="Cedefop's own public procurement, the calls for tenders from 2019 (older closed ones are not kept; "
          "calls for proposals are at /cedefop-grants). Each item carries `tender_reference`, `status` "
          "(open | closed; open only while the deadline is ahead) and `deadline` (the extended "
          "closing date when Cedefop extended it); `document_date` is the Official Publication "
          "Date. The detail body holds the description, the key dates, the TED and Funding & "
          "Tenders links and the list of the procedure's files; `/{item_id}/documents` serves "
          "those files with their extracted text. Filter with q.",
    procurement=True, documents=True, funding_standard=True,
)
register_resource(
    router, body_code="cedefop", item_type="eoi_call", slug="cedefop-calls",
    noun="Cedefop calls for expression of interest", body_name="Cedefop", acronym="Cedefop",
    tag="v2-funding",
    source="every page of the Cedefop public-procurement listing (expression-of-interest procedures).",
    extra="Cedefop calls for expression of interest (e.g. lists of remunerated experts), the whole "
          "archive. Each item carries `tender_reference`, `status` and `deadline`; "
          "`document_date` is the Official Publication Date. The detail body lists the call's "
          "files; `/{item_id}/documents` serves them with their extracted text. Filter with q.",
    procurement=True, documents=True, funding_standard=True,
)
register_resource(
    router, body_code="cedefop", item_type="grant", slug="cedefop-grants",
    noun="Cedefop calls for proposals", body_name="Cedefop", acronym="Cedefop", tag="v2-funding",
    source="every page of the Cedefop public-procurement listing (the procedures whose Procurement "
           "type is Call for proposals) and each call's own page.",
    extra="Cedefop's calls for proposals (grants: the ReferNet framework partnerships and the DG "
          "Education and Culture calls Cedefop published for the Commission), the archive from 2019 "
          "(older closed calls are not kept). Each item carries `call_id` (the call's reference; `tender_reference` is its legacy "
          "name), `status` (open | closed; open only while the deadline is ahead) and `deadline`; `document_date` is the Official Publication Date "
          "or, for pages that state none, the Official Journal day the page names. The detail "
          "body holds the description, the key dates and the list of the call's files; "
          "`/{item_id}/documents` serves those files with their extracted text. Filter with q.",
    procurement=True, documents=True, funding_standard=True, reference_name="call_id",
)

# --- EMA — European Medicines Agency -------------------------------------- #
register_resource(
    router, body_code="ema", item_type="tender", slug="ema-tenders",
    noun="EMA calls for tender", body_name="the European Medicines Agency", acronym="EMA",
    tag="v2-funding",
    source="the EU Funding & Tenders portal (EMA's notices, by its buyer id), where EMA's own "
           "procurement page sends readers for everything but the current notices.",
    extra="The European Medicines Agency's procurement, from 2019 (older closed procedures are not kept): every EMA "
          "notice on the Funding & Tenders portal (calls for tender, prior information and ex-ante "
          "notices). Each item carries `tender_reference` (the portal notice id), `status` (as on "
          "the portal; a prior notice is closed once its call is out) and `deadline`; "
          "`document_date` is the publication date. The body names EMA's own reference "
          "(EMA/2026/OP/0015), so q finds it. `/{item_id}/documents` serves the notice's files with "
          "their extracted text. Calls for expression of interest (expert pools) are at /ema-calls.",
    procurement=True, documents=True, funding_standard=True,
)
register_resource(
    router, body_code="ema", item_type="eoi_call", slug="ema-calls",
    noun="EMA calls for expression of interest", body_name="the European Medicines Agency",
    acronym="EMA", tag="v2-funding",
    source="the EU Funding & Tenders portal (EMA's notices with the call-for-expression-of-interest "
           "procedure type).",
    extra="EMA's calls for expression of interest for external experts (e.g. medical devices, "
          "scientific and regulatory experts): lists valid for five years, open to applications "
          "except in their last three months. Each item carries `tender_reference`, `status` and "
          "`deadline`; `/{item_id}/documents` serves the call's files with their text.",
    procurement=True, documents=True, funding_standard=True,
)

# --- EFSA — European Food Safety Authority -------------------------------- #
register_resource(
    router, body_code="efsa", item_type="tender", slug="efsa-tenders",
    noun="EFSA calls for tender", body_name="the European Food Safety Authority", acronym="EFSA",
    tag="v2-funding",
    source="the EU Funding & Tenders portal (EFSA's notices, by its buyer id) and EFSA's archive of "
           "procedures below EUR 140k.",
    extra="EFSA procurement, from 2019 (older closed procedures are not kept): every EFSA notice on the Funding & Tenders "
          "portal (calls for tender, prior information and ex-ante notices), plus EFSA's closed "
          "procedures below EUR 140k that only its own site keeps; the kind stated in the body. Each "
          "item carries `tender_reference` (the portal notice id, or EFSA's NP reference), `status` "
          "(as on the portal; a prior notice is closed once its call is out) and `deadline`; "
          "`document_date` is the publication date (for the archive procedures, the date on EFSA's own "
          "procedure page; deadlines are converted from Parma time to UTC). The body lists "
          "each portal notice's files; `/{item_id}/documents` serves them with their extracted text "
          "(title, type, language and date from the portal). Filter with q.",
    procurement=True, documents=True, funding_standard=True,
)

# --- Eurojust ------------------------------------------------------------- #
register_resource(
    router, body_code="eurojust", item_type="tender", slug="eurojust-tenders",
    noun="Eurojust calls for tender", body_name="Eurojust", acronym="Eurojust", tag="v2-funding",
    source="the Eurojust procurement pages (ongoing calls for tender + low/middle-value contracts).",
    extra="Eurojust's own procurement, including the low- and middle-value contracts that are "
          "below the EU threshold and never appear in TED. Each item carries `tender_reference`, "
          "`status` (open only while the deadline is ahead) and `deadline`. Filter with q (e.g. a "
          "reference or a topic such as 'security').",
    procurement=True, funding_standard=True,
)

# --- ETF — European Training Foundation ----------------------------------- #
register_resource(
    router, body_code="etf", item_type="tender", slug="etf-tenders",
    noun="ETF calls for tender", body_name="the European Training Foundation", acronym="ETF",
    tag="v2-funding",
    source="the ETF procurement listing.",
    extra="The European Training Foundation's own procurement (tenders and expression-of-interest "
          "calls), each with its closing date. Filter with q.",
    procurement=True, funding_standard=True,
)

# --- EUAA — EU Agency for Asylum ------------------------------------------ #
register_resource(
    router, body_code="euaa", item_type="tender", slug="euaa-tenders",
    noun="EUAA calls for tender",
    body_name="the European Union Agency for Asylum", acronym="EUAA", tag="v2-funding",
    source="EUAA's notices on the Funding & Tenders portal.",
    extra="EUAA's own procurement: ICT, security, cleaning, interpretation and other service and supply "
          "contracts. Each item carries `tender_reference`, `status` and `deadline`; "
          "`status=open` lists what can still be bid on. Calls for expression of interest are on "
          "/api/v2/funding/euaa-calls. Filter with q.",
    procurement=True, funding_standard=True,
)

register_resource(
    router, body_code="euaa", item_type="eoi_call", slug="euaa-calls",
    noun="EUAA calls for expression of interest",
    body_name="the European Union Agency for Asylum", acronym="EUAA", tag="v2-funding",
    source="the EUAA procurement page.",
    extra="EUAA calls for expression of interest (CEIs) such as the list of external remunerated "
          "experts in asylum-related fields, with reference and closing date. Headline open tenders "
          "are mirrored on the F&T Portal. Filter with q.",
    procurement=True, funding_standard=True,
)

# --- EUDA — EU Drugs Agency (formerly EMCDDA) ----------------------------- #
register_resource(
    router, body_code="euda", item_type="tender", slug="euda-tenders",
    noun="EUDA calls for tender",
    body_name="the European Union Drugs Agency", acronym="EUDA", tag="v2-funding",
    source="the EUDA procurement page (mirrors TED notices).",
    extra="EUDA open procedures — drug-policy development and evaluation, monitoring infrastructure, "
          "REITOX network support — each with its TED notice, reference and closing date. Filter "
          "with q.",
    procurement=True, funding_standard=True,
)

# --- ENISA — EU Agency for Cybersecurity ---------------------------------- #
register_resource(
    router, body_code="enisa", item_type="tender", slug="enisa-tenders",
    noun="ENISA calls for tender", body_name="the EU Agency for Cybersecurity", acronym="ENISA",
    tag="v2-funding",
    source="ENISA's procurement list (every page) and each procedure's page; publication dates "
           "from the linked Funding & Tenders notice.",
    extra="ENISA procurement, from 2019 (older closed procedures are not kept): open, restricted and negotiated calls, "
          "prior information notices. Each item carries `tender_reference` (ENISA's reference), "
          "`status` (open | forthcoming | closed; open only while ENISA says Open and the deadline "
          "is ahead; ENISA's own word, e.g. completed or unfruitful, stays in the body) and "
          "`deadline`; `document_date` is the publication date of the linked portal notice (none "
          "for procedures without one). The body holds the description and budget; "
          "`/{item_id}/documents` serves the procedure's files with their text. Calls for "
          "expression of interest are at /enisa-calls.",
    procurement=True, documents=True, funding_standard=True,
)
register_resource(
    router, body_code="enisa", item_type="eoi_call", slug="enisa-calls",
    noun="ENISA calls for expression of interest", body_name="the EU Agency for Cybersecurity",
    acronym="ENISA", tag="v2-funding",
    source="ENISA's procurement list (calls for expressions of interest) and each call's page.",
    extra="ENISA calls for expression of interest (e.g. lists of external experts), the whole "
          "archive. Each item carries `tender_reference`, `status` and `deadline`; "
          "`/{item_id}/documents` serves the call's files with their text. Filter with q.",
    procurement=True, documents=True, funding_standard=True,
)

# --- ERA — EU Agency for Railways ----------------------------------------- #
register_resource(
    router, body_code="era", item_type="tender", slug="era-tenders",
    noun="ERA calls for tender",
    body_name="the European Union Agency for Railways", acronym="ERA", tag="v2-funding",
    source="the ERA procurement listing (open status, listing-item cards).",
    extra="ERA's own procurement — railway-engineering studies, ERTMS support, IT, translation — "
          "each with `status` (open only while the deadline is ahead) and `deadline`. ERA's listing "
          "prints no reference, so `tender_reference` is empty. Filter with q.",
    procurement=True, funding_standard=True,
)

# --- ECDC — European Centre for Disease Prevention and Control ------------ #
register_resource(
    router, body_code="ecdc", item_type="tender", slug="ecdc-tenders",
    noun="ECDC calls for tender",
    body_name="the European Centre for Disease Prevention and Control", acronym="ECDC",
    tag="v2-funding",
    source="every page of the ECDC procurement-and-grants listing and each procedure's own page.",
    extra="ECDC procurement (epidemiological studies, surveillance IT, modelling, training), the "
          "procedures from 2019 (older closed ones are not kept): ex-ante publicity notices, calls for tender and calls for "
          "proposal, the kind stated in the body. Each item carries `tender_reference`, `status` "
          "(open while the deadline is ahead, else closed; ECDC publishes no status) and "
          "`deadline`; `document_date` is the page's publication date. The detail body holds "
          "the description and, for calls for tender, the Funding & Tenders link. Filter with q.",
    procurement=True, documents=True, funding_standard=True,
)

# --- ECHA — European Chemicals Agency ------------------------------------- #
register_resource(
    router, body_code="echa", item_type="tender", slug="echa-tenders",
    noun="ECHA calls for tender",
    body_name="the European Chemicals Agency", acronym="ECHA", tag="v2-funding",
    source="ECHA's current and closed business-opportunity pages and each procedure's own page.",
    extra="ECHA procurement (IUCLID and REACH-IT IT services, scientific data, translation, "
          "chemicals studies), from 2019 (older closed procedures are not kept): open, restricted and negotiated "
          "procedures, market consultations, auctions and contract advertisements, the "
          "procedure type stated in the body. Each item carries `tender_reference`, `status` "
          "(open only while on ECHA's current page with the deadline ahead) and `deadline`; "
          "`document_date` is the publication date of the linked Funding & Tenders notice, "
          "null where there is none (ECHA publishes no date itself). Calls for interest are "
          "at /echa-calls. The body lists the files linked from the procedure page; "
          "`/{item_id}/documents` serves them with their extracted text. Filter with q.",
    procurement=True, documents=True, funding_standard=True,
)
register_resource(
    router, body_code="echa", item_type="eoi_call", slug="echa-calls",
    noun="ECHA calls for expression of interest",
    body_name="the European Chemicals Agency", acronym="ECHA", tag="v2-funding",
    source="ECHA's current and closed business-opportunity pages (calls for interest).",
    extra="ECHA calls for expression of interest (e.g. lists of external experts), the whole "
          "archive. Each item carries `tender_reference`, `status` and `deadline`; "
          "`document_date` is the linked Funding & Tenders notice's publication date, null "
          "where there is none. `/{item_id}/documents` serves the call's files with their "
          "extracted text. Filter with q.",
    procurement=True, documents=True, funding_standard=True,
)

# --- EIGE — European Institute for Gender Equality ------------------------ #
register_resource(
    router, body_code="eige", item_type="tender", slug="eige-tenders",
    noun="EIGE calls for tender",
    body_name="the European Institute for Gender Equality", acronym="EIGE", tag="v2-funding",
    source="EIGE's procurement register (open and closed procedures) and each procedure's page.",
    extra="EIGE's own procurement, from 2019 (older closed procedures are not kept): calls for tender and ex-ante "
          "publicity notices (gender-equality research, indicators, surveys, services). Each item "
          "carries `tender_reference` (EIGE's reference), `status` (open | closed; open only while "
          "the closing date is ahead) and `deadline` (the closing date and time); `document_date` is "
          "the published date. The body holds the procedure's description, its Funding & Tenders "
          "link and any related notice (a site visit, a prior information notice); "
          "`/{item_id}/documents` serves the procedure's files with their extracted text. Calls for "
          "expression of interest are at /eige-calls. Filter with q.",
    procurement=True, documents=True, funding_standard=True,
)
register_resource(
    router, body_code="eige", item_type="eoi_call", slug="eige-calls",
    noun="EIGE calls for expression of interest",
    body_name="the European Institute for Gender Equality", acronym="EIGE", tag="v2-funding",
    source="EIGE's procurement register and its External Experts' Database page.",
    extra="EIGE calls for expression of interest, including the standing call for its External "
          "Experts' Database (no reference or date on its page; open while the database is valid). "
          "Each item carries `tender_reference`, `status` and `deadline`; `/{item_id}/documents` "
          "serves the call's files with their text. Filter with q.",
    procurement=True, documents=True, funding_standard=True,
)

# --- FRA — EU Agency for Fundamental Rights ------------------------------- #
register_resource(
    router, body_code="fra", item_type="tender", slug="fra-tenders",
    noun="FRA calls for tender",
    body_name="the European Union Agency for Fundamental Rights", acronym="FRA",
    tag="v2-funding",
    source="the FRA Ongoing Procedures page (Playwright-rendered, Anubis-protected).",
    extra="FRA procurement — fundamental-rights research, multi-country surveys, FRANET country "
          "correspondent contracts. Headline FRANET appointments run on a multi-year cycle. "
          "Listing returns [] cleanly when no procedures are open. Filter with q.",
    procurement=True, funding_standard=True,
)

# --- EEA — European Environment Agency (F&T-only) ------------------------- #
register_resource(
    router, body_code="eea", item_type="tender", slug="eea-tenders",
    noun="EEA calls for tender",
    body_name="the European Environment Agency", acronym="EEA", tag="v2-funding",
    source="the EU Funding & Tenders portal (EEA's notices, by its buyer id) and EEA's own "
           "procurement-and-grants pages (its calls for interest).",
    extra="EEA procurement, from 2019 (older closed procedures are not kept): every EEA notice on the Funding & "
          "Tenders portal (calls for tender and ex-ante notices), plus EEA's own calls for "
          "expression of interest (remunerated experts, Topic Centres), the kind stated in the "
          "body. Each item carries `tender_reference` (the portal notice id; none for EEA's own "
          "calls), `status` (open, forthcoming or closed, as on the portal) and `deadline`; "
          "`document_date` is the publication date. The body lists each notice's files; "
          "`/{item_id}/documents` serves them with their extracted text (title, type, language and "
          "date from the portal). Filter with q.",
    procurement=True, documents=True, funding_standard=True,
)

# --- EU-OSHA — European Agency for Safety and Health at Work -------------- #
register_resource(
    router, body_code="eu_osha", item_type="tender", slug="eu-osha-tenders",
    noun="EU-OSHA calls for tender",
    body_name="the European Agency for Safety and Health at Work", acronym="EU-OSHA",
    tag="v2-funding",
    source="the EU-OSHA procurement archive (calls_archive/<year>, Drupal views-row).",
    extra="EU-OSHA procurement — ESENER survey field-work, sectoral occupational-safety studies, "
          "Healthy Workplaces campaign communications, IT, translation. Each call with reference "
          "and deadline. Filter with q.",
    procurement=True, funding_standard=True,
)
register_resource(
    router, body_code="eu_osha", item_type="eoi_call", slug="eu-osha-calls",
    noun="EU-OSHA calls for expression of interest",
    body_name="the European Agency for Safety and Health at Work", acronym="EU-OSHA",
    tag="v2-funding",
    source="the EU-OSHA calls-for-expression-of-interest listing.",
    extra="EU-OSHA calls for expression of interest (occupational-safety expert pools). Filter with q.",
    procurement=True, funding_standard=True,
)

# --- EIB — European Investment Bank --------------------------------------- #
register_resource(
    router, body_code="eib", item_type="tender", slug="eib-tenders",
    noun="EIB calls for tender",
    body_name="the European Investment Bank", acronym="EIB", tag="v2-funding",
    source="EIB's own procurement register (eib.org/en/about/procurement) and each procedure's page.",
    extra="EIB procurement, from 2019 (older closed procedures are not kept): corporate calls for tender (CFT-, what "
          "EIB buys for itself) and technical-assistance calls (AA-, consultancy for projects EIB "
          "finances). Each item carries `tender_reference` (EIB's reference), `status` (open | "
          "forthcoming | closed; open only while the deadline is ahead, forthcoming when only a "
          "forecast notice is out) and `deadline`; `document_date` is the publication date (the "
          "contract notice's date in the Official Journal). The body holds the procedure's text "
          "and every Official Journal notice (forecast, contract, modification, award) with its "
          "TED link. Calls for expression of interest are at /eib-calls. Filter with q.",
    procurement=True, funding_standard=True,
)
register_resource(
    router, body_code="eib", item_type="eoi_call", slug="eib-calls",
    noun="EIB calls for expression of interest",
    body_name="the European Investment Bank", acronym="EIB", tag="v2-funding",
    source="EIB's own procurement register (ESIF, RRF and other-mandate calls) and each call's page.",
    extra="EIB calls for expression of interest to select financial intermediaries for "
          "shared-management funds (ESIF), the Recovery and Resilience Facility and other mandates, "
          "the archive from 2019 (older closed calls are not kept). Each item carries `tender_reference` (CEOI-), `status` and `deadline` "
          "(the submission deadline, with its time where EIB gives one); `document_date` is the "
          "issue date of the call. The body holds the call's timetable and its Official Journal "
          "notices. Filter with q.",
    procurement=True, funding_standard=True,
)

# --- Eurofound — Foundation for Living and Working Conditions ------------- #
register_resource(
    router, body_code="eurofound", item_type="tender", slug="eurofound-tenders",
    noun="Eurofound calls for tender",
    body_name="the European Foundation for the Improvement of Living and Working Conditions",
    acronym="Eurofound", tag="v2-funding",
    source="the Eurofound procurement sub-pages (above-/below-€140k, Playwright-rendered).",
    extra="Eurofound procurement — large-scale European Working Conditions Survey (EWCS) field-work, "
          "industrial-relations correspondents network, secondary analyses, IT, translation. Filter "
          "with q.",
    procurement=True, funding_standard=True,
)
register_resource(
    router, body_code="eurofound", item_type="eoi_call", slug="eurofound-calls",
    noun="Eurofound calls for expression of interest",
    body_name="the European Foundation for the Improvement of Living and Working Conditions",
    acronym="Eurofound", tag="v2-funding",
    source="the Eurofound expression-of-interest listing (Playwright-rendered).",
    extra="Eurofound calls for expression of interest (correspondent networks, expert pools). Filter with q.",
    procurement=True, funding_standard=True,
)
