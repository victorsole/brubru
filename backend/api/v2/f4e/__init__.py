"""/api/v2/f4e — Fusion for Energy (api_euratom_ju.md)."""
from __future__ import annotations
from ..economy_endpoints import make_single_body_folder
router = make_single_body_folder(
    body_code="f4e", prefix="/f4e", body_name="Fusion for Energy", acronym="F4E", tag="v2-f4e",
    resources=[
        {"item_type": "news", "slug": "news", "noun": "news items", "source": "the F4E website's news posts (about 400, from 2019).",
         "extra": "Fusion for Energy news on ITER components, contracts, milestones and the European fusion supply chain, with the full text. Filter with q (e.g. ITER or a component)."},
        {"item_type": "press_release", "slug": "press-releases", "noun": "press releases", "source": "the F4E press-releases archive (PDF list).",
         "extra": "Fusion for Energy press releases on ITER components, contracts, milestones and the European fusion supply chain (English copies; the PDF is linked). F4E has added no release to this archive since 5 March 2025; its current announcements are at /f4e/news. Filter with q (e.g. ITER or a component)."},
        {"item_type": "publication", "slug": "publications", "noun": "publications", "source": "the F4E publications archive (PDF list).",
         "extra": "F4E factsheets, posters, brochures and reports on ITER and fusion (the PDF is linked)."},
        {"item_type": "topic", "slug": "topics", "noun": "topic pages", "source": "a curated set of F4E about, fusion-explainer, ITER and governance pages.",
         "extra": "Snapshots of F4E's mission and values, what-is-fusion and merits-of-fusion explainers, developing fusion, ITER and the device, the story so far, governance and committees, and how to get involved."},
    ],
)
