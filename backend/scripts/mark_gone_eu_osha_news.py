"""EU-OSHA news pages that can no longer be fetched (29 Dec 2026, Victor's decision 9).

Each address below was opened on 29 December: all 27 answer 301 to the news listing
(/en/highlights), none is listed at another address, and no other held row carries its title.
They are marked removed_at, never deleted. Only these rows can be touched; no network.
Dry run by default; --apply needs --confirm-removed with the exact number still to mark.

    python3 scripts/mark_gone_eu_osha_news.py
    python3 scripts/mark_gone_eu_osha_news.py --apply --confirm-removed 27
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402

_BASE = "https://osha.europa.eu/en/highlights/"
# (id, last part of the address)
GONE = [
    (5787, "osh-barometer-adds-fresh-data-psychosocial-risks-and-digitalisation-trends-across-eu-workplaces"),
    (5793, "exposure-carcinogens-work-final-workers-exposure-survey-report-now-available"),
    (5794, "together-safer-and-healthier-2026"),
    (5795, "home-care-workers-risk-findings-new-eu-osha-report-highlight-safety-and-health-concerns"),
    (5796, "psychosocial-risks-health-and-social-care-sector-explored-new-reports"),
    (5797, "and-winner-2025-healthy-workplaces-film-award"),
    (5798, "new-report-examines-increase-accidents-health-and-social-care"),
    (5799, "healthy-workplaces-summit-2025-driving-safer-digital-future-through-human-centred-innovation"),
    (5800, "watch-live-healthy-workplaces-summit-close-eu-oshas-campaign-workplace-digitalisation"),
    (5801, "world-mental-health-day-29-eu-workers-suffer-stress-depression-or-anxiety"),
    (5802, "musculoskeletal-health-health-and-social-care-sector"),
    (5803, "innovators-recognised-setting-standard-safety-and-health-digital-age"),
    (5804, "join-european-week-2025-lets-support-safe-and-healthy-digital-workplaces"),
    (5805, "climate-risks-1-3-workers-are-exposed-and-raise-concerns-over-health-and-safety-impacts-new-osh-pulse-survey-reveals"),
    (5806, "say-no-harassment-work-oira"),
    (5807, "osh-barometer-now-features-data-digitalisation-risks-work"),
    (5808, "heat-work-preventing-illness-and-protecting-workers"),
    (5809, "portugal-empowers-small-businesses-and-reinforces-labour-inspections-boost-osh-compliance"),
    (5810, "discover-latest-findings-economic-incentives-and-esg-reporting"),
    (5811, "bilbao-asia-eu-oshas-global-call-invest-workplace-safety-and-health"),
    (5812, "osh-barometer-interactive-data-visualisation-eu-workplace-safety-and-health"),
    (5813, "beat-heat-work-summer-oira"),
    (5814, "belgiums-winning-approach-risk-assessment-oira"),
    (5815, "building-safer-construction-sites-help-labour-id-cards"),
    (5004437, "climate-change-and-osh-unequal-risks-across-sectors-and-occupations"),
    (7570063, "healthy-workplaces-campaign-launch-improving-mental-health-workers-eu-starts-here"),
    (11322553, "managing-flood-risks-new-eu-guidance-occupational-safety-and-health"),
]
_HELD = ("SELECT 1 FROM economy_items WHERE id = :i AND body_code = 'eu_osha' AND item_type = 'news' "
         "AND public_url = :u AND removed_at IS NULL")
_MARK = "UPDATE economy_items SET removed_at = now(), updated_at = now() WHERE id = :i AND removed_at IS NULL"


def main(argv=None, *, session=SessionLocal) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--confirm-removed", type=int, default=None)
    args = ap.parse_args(argv)
    db = session()
    try:
        if not args.apply:
            db.execute(text("SET TRANSACTION READ ONLY"))
        todo = [(i, _BASE + slug) for i, slug in GONE
                if db.execute(text(_HELD), {"i": i, "u": _BASE + slug}).scalar()]
        print(f"[INFO] {len(todo)} of {len(GONE)} listed rows are held and not yet marked")
        for i, url in todo:
            print(f"[INFO] {i} {url}")
        if not args.apply:
            print("[OK] dry run: nothing written")
            return 0
        if args.confirm_removed != len(todo):
            print(f"[ERROR] --confirm-removed must be exactly {len(todo)}; nothing written")
            return 1
        for i, _ in todo:
            db.execute(text(_MARK), {"i": i})
        db.commit()
        print(f"[OK] {len(todo)} row(s) marked removed")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
