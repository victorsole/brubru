#!/usr/bin/env python3.12
"""Scrape the EIC Fund public investee portfolio.

Source: https://eic.ec.europa.eu/eic-fund/eic-fund-invested-companies_en
(server-rendered Drupal page, paginated + filterable by 12 sector themes).

Iterates each theme filter, walks pages 0..N until the page is empty, parses
the `ecl-content-block` cards into rows, and upserts into
eic_fund_portfolio_companies. Idempotent on (name) — the first theme seen
"wins" attribution for multi-theme companies (we capture FIRST theme only to
keep the row 1-to-1; the EC website itself follows the same convention in
its card view).

Runs in the weekly tier (api/cron.py); until 27 Dec 2026 nothing ran it and the table was as
read on 15 June. A company the site no longer lists is counted and kept.

Usage:
    python3.12 scripts/scrape_eic_fund_portfolio.py            # dry run
    python3.12 scripts/scrape_eic_fund_portfolio.py --apply
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import httpx
import psycopg2
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # cron runs it as scripts/x.py

PORTFOLIO_URL = "https://eic.ec.europa.eu/eic-fund/eic-fund-invested-companies_en"
# Theme codes discovered from api_funds.md lines 452-463. Names are filled
# in from the first row's "Sector" definition when scraping that theme.
THEME_CODES = [41, 48, 95, 96, 97, 98, 99, 100, 101, 102, 103, 104]
MAX_PAGES = 100
PAUSE = 1.0

UA = "Mozilla/5.0 (compatible; BrubruScraper/1.0; +https://brubru.beresol.eu)"
HEADERS = {"User-Agent": UA, "Accept-Language": "en-GB,en;q=0.9"}


def _db():
    from scripts._db_url import get_database_url   # env first; .env is a dev fallback
    url = get_database_url()
    return psycopg2.connect(url)


def _fetch(client: httpx.Client, theme: int | None, page: int) -> str:
    params = {"page": page}
    if theme is not None:
        params["f[0]"] = f"theme_theme:{theme}"
    r = client.get(PORTFOLIO_URL, params=params, timeout=25, follow_redirects=True)
    r.raise_for_status()
    return r.text


def _parse_cards(html: str) -> list[dict]:
    """Each card is an `ecl-content-block` with title link + description +
    a definition-list of meta (Country, Sector, etc.)."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for block in soup.select(".ecl-content-block"):
        title_link = block.select_one(".ecl-content-block__title a")
        if not title_link:
            continue
        name = title_link.get_text(strip=True)
        href = title_link.get("href", "")
        if not name:
            continue
        # Skip non-company blocks (some pages embed news/events using the
        # same ECL component — they don't have an /eic-fund-portfolio/ slug).
        if "/eic-fund-portfolio/" not in href:
            continue
        desc_el = block.select_one(".ecl-content-block__description")
        description = desc_el.get_text(" ", strip=True) if desc_el else ""

        # Definition list: dt = label ("Country", "Sector", "Stage", ...),
        # dd = value. Pair them up.
        meta: dict[str, str] = {}
        for dl in block.select(".ecl-description-list"):
            terms = dl.select(".ecl-description-list__term")
            defs = dl.select(".ecl-description-list__definition")
            for t, d in zip(terms, defs):
                meta[t.get_text(" ", strip=True).strip().lower()] = d.get_text(" ", strip=True).strip()
        out.append({
            "name": name,
            "country_name": meta.get("country") or None,
            "sector": meta.get("sector") or None,
            "description": description or None,
            "source_url": f"https://eic.ec.europa.eu{href}" if href.startswith("/") else href,
        })
    return out


# ISO-3166 alpha-2 codes for the EU + Horizon-associated countries that
# show up most often in the EIC Fund portfolio. Anything not mapped stays NULL.
_COUNTRY_TO_ISO = {
    "Austria": "AT", "Belgium": "BE", "Bulgaria": "BG", "Croatia": "HR",
    "Cyprus": "CY", "Czechia": "CZ", "Czech Republic": "CZ",
    "Denmark": "DK", "Estonia": "EE", "Finland": "FI", "France": "FR",
    "Germany": "DE", "Greece": "GR", "Hungary": "HU", "Iceland": "IS",
    "Ireland": "IE", "Israel": "IL", "Italy": "IT", "Latvia": "LV",
    "Lithuania": "LT", "Luxembourg": "LU", "Malta": "MT",
    "Netherlands": "NL", "The Netherlands": "NL",
    "Norway": "NO", "Poland": "PL", "Portugal": "PT", "Romania": "RO",
    "Slovakia": "SK", "Slovenia": "SI", "Spain": "ES", "Sweden": "SE",
    "Switzerland": "CH", "Türkiye": "TR", "Turkey": "TR", "United Kingdom": "GB",
    "Ukraine": "UA", "Serbia": "RS", "Albania": "AL",
}


def _iso(country_name: str | None) -> str | None:
    if not country_name:
        return None
    return _COUNTRY_TO_ISO.get(country_name.strip())


def read_listing(client: httpx.Client, theme: int | None) -> list[dict]:
    """Every card of one listing (the whole portfolio, or one theme), page by page."""
    cards: list[dict] = []
    for page in range(MAX_PAGES):
        found = _parse_cards(_fetch(client, theme, page))
        time.sleep(PAUSE)
        if not found:
            return cards
        cards += found
    raise RuntimeError(f"still listing after {MAX_PAGES} pages")


def read_portfolio(client: httpx.Client) -> tuple[dict, list[str]]:
    """({name: company}, problems). The unfiltered listing is the portfolio; the themed ones
    only label it (some companies have no theme; of several the last read wins)."""
    companies = {c["name"]: {**c, "theme_code": None, "theme_name": None}
                 for c in read_listing(client, None)}
    if not companies:
        raise RuntimeError("the portfolio page listed no company")
    problems: list[str] = []
    for theme in THEME_CODES:
        try:
            cards = read_listing(client, theme)
        except (httpx.HTTPError, RuntimeError) as exc:
            problems.append(f"theme {theme}: {type(exc).__name__}")
            continue
        theme_name = next((c["sector"] for c in cards if c.get("sector")), None)
        for c in cards:
            if c["name"] in companies:
                companies[c["name"]].update(theme_code=theme, theme_name=theme_name)
    return companies, problems


UPSERT = """
INSERT INTO eic_fund_portfolio_companies
    (name, country, country_name, theme_code, theme_name, description, source_url)
VALUES (%(name)s, %(country)s, %(country_name)s, %(theme_code)s, %(theme_name)s,
        %(description)s, %(source_url)s)
ON CONFLICT (name) DO UPDATE SET
    theme_code   = COALESCE(EXCLUDED.theme_code, eic_fund_portfolio_companies.theme_code),
    theme_name   = COALESCE(EXCLUDED.theme_name, eic_fund_portfolio_companies.theme_name),
    description  = COALESCE(EXCLUDED.description, eic_fund_portfolio_companies.description),
    country      = COALESCE(EXCLUDED.country, eic_fund_portfolio_companies.country),
    country_name = COALESCE(EXCLUDED.country_name, eic_fund_portfolio_companies.country_name),
    scraped_at   = NOW()
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="Write (default: dry run).")
    args = ap.parse_args(argv)
    try:
        with httpx.Client(headers=HEADERS) as client:
            companies, problems = read_portfolio(client)
    except (httpx.HTTPError, RuntimeError) as exc:
        print(f"[ERROR] the EIC Fund portfolio was not read: {type(exc).__name__}: {exc}")
        return 1
    conn = _db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM eic_fund_portfolio_companies")
        held = {r[0] for r in cur.fetchall()}
        if args.apply:
            for c in companies.values():
                cur.execute(UPSERT, {**c, "country": _iso(c.get("country_name"))})
            conn.commit()
    finally:
        conn.close()
    print(f"[{'OK' if args.apply else 'DRY-RUN'}] {len(companies)} companies listed, "
          f"{len(set(companies) - held)} new, {len(held - set(companies))} held but no longer listed")
    if problems:
        print(f"[SYNC_STATUS] degraded: some themes were not read ({'; '.join(problems)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
