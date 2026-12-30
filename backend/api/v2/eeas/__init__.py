"""
/api/v2/eeas — European External Action Service (api_eeas.md).

The EU's diplomatic service, in its own folder. Resources under the folder
prefix: /api/v2/eeas/{news,publications,events,tenders,topics}. The eeas.europa.eu
site is behind a JS / bot wall, so the feeds are rendered with Playwright
(services/scrapers/economy_eeas.py) and refreshed locally, not on the Railway
cron (same constraint as FRA / EUIPO).

EEAS PEOPLE are not here: the 352 EEAS officials live in the EU Who-is-Who and
are served by /api/v2/who-is-who/officials (filter by the EEAS organisation).

Reads from economy_items (body row in migration 144); 5 mandatory datapoints.
Scope: read:economy.
"""
from __future__ import annotations

from ..economy_endpoints import make_single_body_folder

router = make_single_body_folder(
    body_code="eeas", prefix="/eeas",
    body_name="European External Action Service",
    acronym="EEAS", tag="v2-eeas",
    resources=[
        {"item_type": "news", "slug": "news", "noun": "press material",
         "source": "the EEAS press-material listing (press releases, statements, "
                   "speeches and op-eds), rendered from eeas.europa.eu.",
         "extra": "Press releases, statements by the Spokesperson, declarations on "
                  "behalf of the EU, speeches and op-eds from the European External "
                  "Action Service and the EU delegations. Filter with q (e.g. a "
                  "country or theme such as 'Ukraine' or 'sanctions')."},
        {"item_type": "publication", "slug": "publications", "noun": "publications",
         "source": "the EEAS publications listing (documents, research and reports).",
         "extra": "Reports, fact-sheets, infographics, strategy papers and annual "
                  "reports published by the EEAS, including the activities reports on "
                  "countering foreign information manipulation."},
        {"item_type": "event", "slug": "events", "noun": "events",
         "source": "the EEAS events / agenda listing.",
         "extra": "Summits, dialogues, ministerial meetings, conferences and other "
                  "events hosted or attended by the EEAS and the EU delegations."},
        {"item_type": "tender", "slug": "tenders", "noun": "tenders",
         "source": "the EEAS calls-for-tenders listing (ongoing procurement and grants).",
         "extra": "EEAS calls for tenders and grants, ongoing and past: procurement contracts "
                  "for services, supplies or works at headquarters and in the EU "
                  "delegations worldwide. `deadline` is the first deadline the page labels "
                  "(often the one to express interest); `status` follows it, and is empty "
                  "where the page labels no deadline. EEAS pages print no common reference, "
                  "so `tender_reference` is empty on those. The list also carries the EEAS's own TED "
                  "competition and prior-information notices that its website does not (`tender_reference` is "
                  "then TED's procedure identifier): notices where the EEAS is the sole buyer and the notice "
                  "identifies it, or is one of several buyers, one item a procedure. Notices of 2019 to 2023 carry no "
                  "buyer identifier: where the EEAS is their only buyer they are listed on its name alone, and their "
                  "text says so; `status` is closed once TED's deadline has passed (empty for a prior information "
                  "notice with no deadline), and one with the same title as an item published within 14 days is not "
                  "listed again. Closed EEAS procedures that no EEAS page names "
                  "come from the Funding & Tenders portal, with the portal page as `public_url`: TED shows the "
                  "EEAS as a buyer, or TED has no notice under the procedure identifier and the item rests on the "
                  "contracting authority the portal names, which its text says (a joint purchase cannot be ruled "
                  "out there). Where the EEAS buys jointly (TED notices, closed procedures and open portal notices), the "
                  "item says with whom, in `contracting_authority` and in its text, with TED's buyer names. A "
                  "procedure the website shows on two pages is listed once. A TED copy "
                  "is not listed while another item names the same procedure.",
         "procurement": True},
        {"item_type": "topic", "slug": "topics", "noun": "topic pages",
         "source": "a curated set of EEAS thematic and geographic reference pages.",
         "extra": "Snapshots of the EEAS reference pages — its structure and "
                  "organisation, the High Representative / Vice-President, missions and "
                  "operations, the regional desks (Africa, Asia, the neighbourhood, the "
                  "Western Balkans and more) and the thematic priorities (security and "
                  "defence, sanctions, Global Gateway, digital diplomacy, crisis "
                  "response). Each item is the standing text of one page."},
    ],
)
