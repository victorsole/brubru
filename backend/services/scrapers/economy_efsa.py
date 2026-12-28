"""
EFSA — European Food Safety Authority (api_health.md). /api/v2/efsa.

EFSA runs a Drupal site (efsa.europa.eu). Source map (verified):
  - news         : /en/press/rss — the press RSS feed (clean, dated) -> detail HTML.
                   (The /en/news page mixes in multimedia and paginates via JS.)
  - publications : /en/publications — article cards with a heading link and a
                   <time datetime>. Many entries are EFSA Journal outputs hosted on
                   Wiley (external DOI); the 5 datapoints + title + date are always
                   present, body_txt only when the target is fetchable.

EFSA has no separate events feed, so news + publications. No LLM is used.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

from services.scrapers.economy_common import (
    _UA, ingest_xlsx_dataset, raise_if_blocked,
    Item, clean, norm_url, http_get, fetch_detail, _iso_dt, snapshot_topics,
)
from services.scrapers.economy_ecb import ingest_feeds

_BASE = "https://www.efsa.europa.eu"
EFSA_NEWS_FEEDS = [f"{_BASE}/en/press/rss"]

# Curated about + thematic topic landing pages, snapshotted as topics. The
# harvested /en/topics/topic/* set plus core EFSA topics on the same URL pattern
# (snapshot_topics drops any that 404).
_TOPIC_PATHS = [
    "/en/about/about-efsa",
    "/en/topics/genetically-modified-organisms",
    "/en/topics/topic/animal-health",
    "/en/topics/topic/animal-welfare",
    "/en/topics/topic/antimicrobial-resistance",
    "/en/topics/topic/biological-hazards",
    "/en/topics/topic/chemical-contaminants-food-feed",
    "/en/topics/topic/emerging-risks",
    "/en/topics/topic/feed-additives",
    "/en/topics/topic/food-additives",
    "/en/topics/topic/food-contact-materials",
    "/en/topics/topic/food-ingredients",
    "/en/topics/topic/novel-food",
    "/en/topics/topic/nutrition",
    "/en/topics/topic/pesticides",
    "/en/topics/topic/plant-health",
]


def ingest_efsa_news(**kw) -> list[Item]:
    return ingest_feeds("efsa", "news", EFSA_NEWS_FEEDS, **kw)


def ingest_efsa_topics(*, fetch_bodies: bool = True, **_) -> list[Item]:
    return snapshot_topics("efsa", _BASE, _TOPIC_PATHS, fetch_bodies=fetch_bodies)


def _parse_pubs(html: str):
    main = BeautifulSoup(html, "html.parser").select_one("main") or BeautifulSoup(html, "html.parser")
    out = []
    for a_art in main.select("article"):
        a = a_art.select_one("h2 a[href], h3 a[href]") or a_art.find("a", href=True)
        t = a_art.select_one("time[datetime]")
        if not a or not a.get("href") or not t:
            continue
        href = a["href"]
        url = norm_url(href if href.startswith("http") else _BASE + href)
        title = clean(a.get_text(" ", strip=True))
        if not title:
            continue
        out.append((url, title, _iso_dt(t.get("datetime"))))
    return out


def ingest_efsa_publications(*, fetch_bodies: bool = True, max_pages: int = 6) -> list[Item]:
    listing = f"{_BASE}/en/publications"
    items: list[Item] = []
    seen: set[str] = set()
    now = datetime.now(timezone.utc)
    for page in range(max_pages):
        url = listing if page == 0 else f"{listing}?page={page}"
        r = http_get(url)
        if r is None:
            break
        rows = _parse_pubs(r.text)
        new = 0
        for u, title, doc_dt in rows:
            if u in seen:
                continue
            seen.add(u)
            new += 1
            items.append(Item(body_code="efsa", item_type="publication", title=title,
                              public_url=u, document_date=doc_dt, creation_date=now,
                              source_kind="html", guid=u))
        if new == 0:
            break
    if fetch_bodies:
        for it in items:
            body_txt, body_html, kind = fetch_detail(it.public_url)
            it.body_txt, it.body_html = body_txt, body_html
            if kind == "pdf":
                it.source_kind = "pdf"
    return items


# --- EFSA scientific databases (Zenodo .xlsx) -------------------------------
# EFSA publishes its databases as Zenodo datasets. The clean entity tables are
# ingested row-per-record via the shared xlsx ingestor (sheet-aware; rows get a
# synthesised public_url from the dataset page so the UNIQUE constraint holds).
EFSA_DATASETS = [
    {"item_type": "openfoodtox_substance", "slug": "openfoodtox", "noun": "OpenFoodTox substances",
     "xlsx": "https://zenodo.org/api/records/19388272/files/OFT3.0%20export%20repository.xlsx/content",
     "sheet": "REF_SUB",
     "title_cols": ["IupacName", "ChemicalName", "Description"], "url_cols": [], "date_cols": [],
     "record_url": "https://www.efsa.europa.eu/en/data-report/chemical-hazards-database-openfoodtox",
     "extra": "OpenFoodTox 3.0 — EFSA's chemical hazards database: substances with CAS number, IUPAC name and regulatory references."},
    {"item_type": "xylella_host", "slug": "xylella-host-plants", "noun": "Xylella host-plant records",
     "sheet": "observation",
     "title_cols": ["PlantSpecies", "PlantGenus", "PlantName", "Plant"], "url_cols": [], "date_cols": [],
     "record_url": "https://www.efsa.europa.eu/en/data-report/xylella-spp-host-plant-database",
     "extra": "Host plants of Xylella fastidiosa — one record per observation (plant taxon, Xylella species/subspecies, reference, infection type). "
              "Read from the newest version EFSA has published on Zenodo."},
]


# The Xylella database is re-issued about twice a year under a new Zenodo record. The code named
# one record until 28 Dec 2026, so version 14 (29 June 2026, 361 new observations) was never read.
_XYLELLA_VERSIONS = "https://zenodo.org/api/records/18195508/versions?size=25&sort=version"
_XYLELLA_FIRST_HELD = 18195508      # version 13: the stored keys (#row=<n>) are its row numbers
_RECORD_ID = re.compile(r"^RecordID: (\d+)$", re.M)


def _xylella_files() -> list[str]:
    """Download links of version 13 and every later version, oldest first."""
    r = requests.get(_XYLELLA_VERSIONS, headers={"User-Agent": _UA}, timeout=60)
    raise_if_blocked("efsa/xylella_host", r.status_code)
    r.raise_for_status()
    hits = sorted(r.json()["hits"]["hits"], key=lambda h: h["id"])
    hits = [h for h in hits if h["id"] >= _XYLELLA_FIRST_HELD]
    if not hits or hits[0]["id"] != _XYLELLA_FIRST_HELD:
        raise RuntimeError("efsa/xylella_host: Zenodo's version list no longer reaches version 13")
    links = []
    for hit in hits:
        named = [f for f in hit["files"] if "host plant database_version" in f["key"].lower()]
        if len(named) != 1:
            raise RuntimeError(f"efsa/xylella_host: record {hit['id']} has {len(named)} database files")
        links.append(named[0]["links"]["self"])
    return links


def _ingest_xylella(cfg: dict) -> list[Item]:
    """The newest version's records, each under the key its RecordID had first.

    The key is a row number, and EFSA removes records between versions, so the newest file's own
    row numbers would hand one record's key to another. Each version since 13 is read in order:
    a record keeps the number it was first given; a new one takes the next free number.
    """
    keys: dict[str, int] = {}
    newest: list[Item] = []
    for link in _xylella_files():
        items = ingest_xlsx_dataset(link, "efsa", cfg["item_type"], title_cols=cfg["title_cols"],
                                    url_cols=cfg["url_cols"], date_cols=cfg["date_cols"],
                                    sheet=cfg["sheet"], record_url=cfg["record_url"])
        if not items:
            raise RuntimeError(f"efsa/xylella_host: nothing read from {link}")
        first = not keys
        newest = []
        for item in items:
            found = _RECORD_ID.search(item.body_txt or "")
            if not found:
                raise RuntimeError("efsa/xylella_host: a record without a RecordID")
            rid = found.group(1)
            if rid not in keys:
                keys[rid] = int(item.public_url.rsplit("=", 1)[1]) if first else max(keys.values()) + 1
            item.public_url = item.guid = f"{cfg['record_url']}#row={keys[rid]}"
            newest.append(item)
    return newest


def make_efsa_dataset_ingestor(cfg):
    def _ingest(*, fetch_bodies: bool = True, **_):
        if cfg["item_type"] == "xylella_host":
            return _ingest_xylella(cfg)
        return ingest_xlsx_dataset(cfg["xlsx"], "efsa", cfg["item_type"],
                                   title_cols=cfg["title_cols"], url_cols=cfg["url_cols"],
                                   date_cols=cfg["date_cols"], sheet=cfg.get("sheet"),
                                   record_url=cfg["record_url"])
    _ingest.__name__ = f"ingest_efsa_{cfg['item_type']}"
    return _ingest


EFSA_DATASET_INGESTORS = {cfg["item_type"]: make_efsa_dataset_ingestor(cfg) for cfg in EFSA_DATASETS}
