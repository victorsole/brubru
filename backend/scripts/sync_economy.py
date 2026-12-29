#!/usr/bin/env python3.12
"""
Backfill / refresh the economy_items table for the /api/v2/ecb folder
(ECB + ECB Banking Supervision) and, later, the other economy bodies.

Sources (verified — see services/scrapers/economy_ecb.py):
  ECB     news=RSS+HTML  publication=RSS+PDF/HTML  event=Playwright  legal=Cellar
  ECB SSM news=RSS+HTML  publication=Playwright    event=Playwright

Usage:
  python3.12 scripts/sync_economy.py --body ecb --type all
  python3.12 scripts/sync_economy.py --body ecb_ssm --type news
  python3.12 scripts/sync_economy.py --all-ecb            # ECB + SSM, every type
  python3.12 scripts/sync_economy.py --all-ecb --no-bodies   # skip detail-page fetch
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
from functools import partial
import os
import re
import signal
import sys
import time
from pathlib import Path

import psycopg2  # noqa: E402
from psycopg2.extras import execute_values  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import retention  # noqa: E402
from services.scrapers.economy_common import PARTIAL, NothingRead, SourceBlocked, take_refusals  # noqa: E402
from services.sql_upsert_guard import only_if_changed  # noqa: E402
from services.scrapers import economy_ecb as e          # noqa: E402
from services.scrapers import economy_eba as eba        # noqa: E402
from services.scrapers import economy_esma as esma      # noqa: E402
from services.scrapers import economy_eiopa as eiopa     # noqa: E402
from services.scrapers import economy_esrb as esrb       # noqa: E402
from services.scrapers import economy_srb as srb         # noqa: E402
from services.scrapers import economy_eib as eib         # noqa: E402
from services.scrapers import economy_amla as amla       # noqa: E402
from services.scrapers import economy_eppo as eppo       # noqa: E402
from services.scrapers import economy_esm as esm         # noqa: E402
from services.scrapers import commission_sanctions as commission_sanctions  # noqa: E402
from services.scrapers import commission_funding as commission_funding  # noqa: E402
from services.scrapers import commission_tariff_rulings as commission_tariff_rulings  # noqa: E402
from services.scrapers import eambrosia as eambrosia  # noqa: E402
from services.scrapers import commission_trade_defence as commission_trade_defence  # noqa: E402
from services.scrapers import commission_rasff as commission_rasff  # noqa: E402
from services.scrapers.economy_common import brussels_day  # noqa: E402
from services.scrapers import ep_mep_declarations as ep_mep_declarations  # noqa: E402
from services.scrapers import ep_mep_assistants as ep_mep_assistants  # noqa: E402
from services.scrapers import ep_supporting_analyses as ep_supporting_analyses  # noqa: E402
from services.scrapers import eea_indicators as eea_indicators  # noqa: E402
from services.scrapers import eea_content as eea_content  # noqa: E402
from services.scrapers import eige_content as eige_content  # noqa: E402
from services.scrapers import cedefop_content as cedefop_content  # noqa: E402
from services.scrapers import euaa_content as euaa_content  # noqa: E402
from services.scrapers import fra_databases as fra_databases  # noqa: E402
from services.scrapers import economy_eeas as eeas  # noqa: E402
from services.scrapers import economy_easa as easa  # noqa: E402
from services.scrapers import economy_emsa as emsa  # noqa: E402
from services.scrapers import economy_era as era_agency  # noqa: E402
from services.scrapers import economy_euspa as euspa  # noqa: E402
from services.scrapers import economy_ela as ela  # noqa: E402
from services.scrapers import economy_efca as efca_agency  # noqa: E402
from services.scrapers import economy_eurofound as eurofound  # noqa: E402
from services.scrapers import economy_etf as etf_agency  # noqa: E402
from services.scrapers import economy_eurojust as eurojust_agency  # noqa: E402
from services.scrapers import economy_cepol as cepol_agency  # noqa: E402
from services.scrapers import economy_europol as europol_agency  # noqa: E402
from services.scrapers import economy_frontex as frontex_agency  # noqa: E402
from services.scrapers import economy_cinea as cinea_agency  # noqa: E402
from services.scrapers import economy_eacea as eacea_agency  # noqa: E402
from services.scrapers import economy_hadea as hadea_agency  # noqa: E402
from services.scrapers import economy_eismea as eismea_agency  # noqa: E402
from services.scrapers import economy_ercea as ercea_agency  # noqa: E402
from services.scrapers import economy_rea as rea_agency  # noqa: E402
from services.scrapers import economy_epso as epso_agency  # noqa: E402
from services.scrapers import economy_eas as eas_agency  # noqa: E402
from services.scrapers import economy_cdt as cdt_agency  # noqa: E402
from services.scrapers import economy_cert_eu as cert_eu_agency  # noqa: E402
from services.scrapers import economy_cjeu as cjeu_agency  # noqa: E402
from services.scrapers import economy_eca as eca_agency  # noqa: E402
from services.scrapers import economy_eesc as eesc_agency  # noqa: E402
from services.scrapers import economy_cor as cor_agency  # noqa: E402
from services.scrapers import economy_ombudsman as ombudsman_agency  # noqa: E402
from services.scrapers import economy_edps as edps_agency  # noqa: E402
from services.scrapers import economy_edpb as edpb_agency  # noqa: E402
from services.scrapers import economy_eccc as eccc_agency  # noqa: E402
from services.scrapers import economy_euiss as euiss_agency  # noqa: E402
from services.scrapers import economy_eda as eda_agency  # noqa: E402
from services.scrapers import economy_satcen as satcen_agency  # noqa: E402
from services.scrapers import economy_esdc as esdc_agency  # noqa: E402
from services.scrapers import economy_ju as ju  # noqa: E402
from services.scrapers import economy_aviation as aviation_agency  # noqa: E402
from services.scrapers import economy_cbe as cbe_agency  # noqa: E402
from services.scrapers import economy_ihi as ihi_agency  # noqa: E402
from services.scrapers import economy_chips as chips_agency  # noqa: E402
from services.scrapers import economy_sesar as sesar_agency  # noqa: E402
from services.scrapers import economy_f4e as f4e_agency  # noqa: E402
from services.scrapers import economy_rail as rail_agency  # noqa: E402
from services.scrapers import economy_sns as sns_agency  # noqa: E402
from services.scrapers import agency_procurement as agency_procurement  # noqa: E402
from services.scrapers import agency_consultations as agency_consultations  # noqa: E402
from services.scrapers import echa_candidate_list as echa_candidate_list  # noqa: E402
from services.scrapers import echa_news as echa_news  # noqa: E402
from services.scrapers import euda_publications as euda_publications  # noqa: E402
from services.scrapers import euda_content as euda_content  # noqa: E402
from services.scrapers import economy_berec as berec     # noqa: E402
from services.scrapers import economy_acer as acer       # noqa: E402
from services.scrapers import economy_eit as eit         # noqa: E402
from services.scrapers import economy_enisa as enisa     # noqa: E402
from services.scrapers import economy_eulisa as eulisa   # noqa: E402
from services.scrapers import economy_euipo as euipo     # noqa: E402
from services.scrapers import economy_cpvo as cpvo       # noqa: E402
from services.scrapers import economy_ema as ema         # noqa: E402
from services.scrapers import economy_ecdc as ecdc       # noqa: E402
from services.scrapers import economy_efsa as efsa       # noqa: E402
from services.scrapers import economy_eu_osha as eu_osha # noqa: E402
from services.scrapers import economy_interoperable as interoperable  # noqa: E402
from services.scrapers import economy_eugovtech as eugovtech  # noqa: E402
from scripts._specialised_helpers import ChunkedDb       # noqa: E402

# (body_code, item_type) -> callable returning list[Item]
from services.scrapers import dpp as dpp_scraper

INGESTORS = {
    # Digital Product Passport — only the two feeds that change; the curated
    # acts/sectors/standards/data-points are rebuilt by backfill_dpp_folder.py.
    ("dpp", "news"):            dpp_scraper.ingest_dpp_news,
    ("dpp", "event"):           dpp_scraper.ingest_dpp_events,

    # EU Interoperable — Interoperable Europe Portal (Playwright; local refresh).
    ("interoperable", "news"):       interoperable.ingest_interoperable_news,
    ("interoperable", "event"):      interoperable.ingest_interoperable_events,
    ("interoperable", "solution"):   interoperable.ingest_interoperable_solutions,
    ("interoperable", "collection"): interoperable.ingest_interoperable_collections,
    # EC GovTech — EU GovTech sub-portal (Playwright; local refresh).
    ("eugovtech", "news"):           eugovtech.ingest_eugovtech_news,
    ("eugovtech", "event"):          eugovtech.ingest_eugovtech_events,
    ("eugovtech", "solution"):       eugovtech.ingest_eugovtech_solutions,
    ("eugovtech", "publication"):    eugovtech.ingest_eugovtech_publications,
    ("eugovtech", "topic"):          eugovtech.ingest_eugovtech_topics,
    ("ecb", "dataset"):         e.ingest_ecb_datasets,
    ("ecb", "news"):            e.ingest_ecb_news,
    ("ecb", "publication"):     e.ingest_ecb_publications,
    ("ecb", "event"):           e.ingest_ecb_events,
    ("ecb", "legal"):           e.fetch_ecb_legal_acts,
    ("ecb_ssm", "news"):        e.ingest_ssm_news,
    ("ecb_ssm", "publication"): e.ingest_ssm_publications,
    ("ecb_ssm", "event"):       e.ingest_ssm_events,
    ("eba", "news"):            eba.ingest_eba_news,
    ("eba", "publication"):     eba.ingest_eba_publications,
    ("eba", "event"):           eba.ingest_eba_events,
    ("esma", "news"):           esma.ingest_esma_news,
    ("esma", "publication"):    esma.ingest_esma_publications,
    ("esma", "financial_instrument"): esma.ingest_esma_financial_instruments,
    ("eiopa", "news"):          eiopa.ingest_eiopa_news,
    ("eiopa", "publication"):   eiopa.ingest_eiopa_publications,
    ("eiopa", "event"):         eiopa.ingest_eiopa_events,
    ("esrb", "news"):           esrb.ingest_esrb_news,
    ("esrb", "publication"):    esrb.ingest_esrb_publications,
    ("esrb", "event"):          esrb.ingest_esrb_events,
    ("srb", "news"):            srb.ingest_srb_news,
    ("srb", "publication"):     srb.ingest_srb_publications,
    ("srb", "event"):           srb.ingest_srb_events,
    ("eib", "news"):            eib.ingest_eib_news,
    ("eib", "publication"):     eib.ingest_eib_publications,
    ("eib", "event"):           eib.ingest_eib_events,
    ("eib", "project"):         eib.ingest_eib_projects,
    ("amla", "news"):           amla.ingest_amla_news,
    ("amla", "publication"):    amla.ingest_amla_publications,
    ("amla", "event"):          amla.ingest_amla_events,
    ("eppo", "news"):           eppo.ingest_eppo_news,
    ("eppo", "publication"):    eppo.ingest_eppo_publications,
    ("esm", "news"):            esm.ingest_esm_news,
    ("esm", "publication"):     esm.ingest_esm_publications,
    ("esm", "event"):           esm.ingest_esm_events,
    ("esm", "programme"):       esm.ingest_esm_programmes,
    # European Commission database folders.
    # financial_sanction: scripts/sync_financial_sanctions.py is its one writer (27 Dec 2026).
    ("commission", "funding_recipient"): commission_funding.ingest_eu_funding_recipients,
    ("commission", "tariff_ruling"): commission_tariff_rulings.ingest_tariff_rulings,
    ("commission", "geographical_indication"): eambrosia.ingest_eambrosia_gis,
    ("commission", "third_country_gi"): eambrosia.ingest_eambrosia_third_country,
    # trade_defence_case: scripts/sync_trade_defence.py is its one writer (27 Dec 2026).
    # comitology_committee and expert_group: scripts/sync_commission_registers.py is their one writer (27 Dec 2026).
    # state_aid_case and dma_case: scripts/sync_competition_cases.py is their one writer (27 Dec 2026).
    ("commission", "rasff_notification"): commission_rasff.ingest_rasff,
    ("parliament", "mep_declaration"): ep_mep_declarations.ingest_mep_declarations,
    ("parliament", "mep_assistant_register"): ep_mep_assistants.ingest_mep_assistants,
    ("parliament", "supporting_analysis"): ep_supporting_analyses.ingest_supporting_analyses,
    # council sanctions_regime: scripts/sync_council_sanctions.py is its one writer (27 Dec 2026).
    ("eea", "environmental_indicator"): eea_indicators.ingest_eea_indicators,
    ("eea", "news"): eea_content.ingest_eea_news,
    ("eea", "editorial"): eea_content.ingest_eea_editorials,
    ("eea", "publication"): eea_content.ingest_eea_publications,
    ("eea", "event"): eea_content.ingest_eea_events,
    ("eea", "topic"): eea_content.ingest_eea_topics,
    ("eige", "news"): eige_content.ingest_eige_news,
    ("eige", "event"): eige_content.ingest_eige_events,
    ("eige", "publication"): eige_content.ingest_eige_publications,
    ("eige", "topic"): eige_content.ingest_eige_topics,
    ("cedefop", "news"): cedefop_content.ingest_cedefop_news,
    ("cedefop", "event"): cedefop_content.ingest_cedefop_events,
    ("cedefop", "publication"): cedefop_content.ingest_cedefop_publications,
    ("cedefop", "topic"): cedefop_content.ingest_cedefop_topics,
    ("euaa", "news"): euaa_content.ingest_euaa_news,
    ("euaa", "topic"): euaa_content.ingest_euaa_topics,
    ("fra", "case_law"): fra_databases.ingest_fra_case_law,
    ("efca", "tender"): agency_procurement.ingest_efca_tenders,
    ("efca", "eoi_call"): agency_procurement.ingest_efca_calls,
    ("cedefop", "tender"): agency_procurement.ingest_cedefop_tenders,
    ("cedefop", "eoi_call"): agency_procurement.ingest_cedefop_calls,
    ("cedefop", "grant"): agency_procurement.ingest_cedefop_grants,
    ("ema", "tender"): agency_procurement.ingest_ema_tenders,
    ("ema", "eoi_call"): agency_procurement.ingest_ema_calls,
    ("efsa", "tender"): agency_procurement.ingest_efsa_tenders,
    ("eurojust", "tender"): agency_procurement.ingest_eurojust_tenders,
    ("etf", "tender"): agency_procurement.ingest_etf_tenders,
    # Coverage-gap closers (15 Jun 2026): bring the labelled agencies in
    # line with the ingested ones so the Tenderator agency feed shows all
    # decentralised EU bodies, not just the original 6.
    ("euaa", "eoi_call"): agency_procurement.ingest_euaa_calls,
    ("euaa", "tender"): agency_procurement.ingest_euaa_tenders,
    ("euda", "tender"): agency_procurement.ingest_euda_tenders,
    ("enisa", "tender"): agency_procurement.ingest_enisa_tenders,
    ("enisa", "eoi_call"): agency_procurement.ingest_enisa_calls,
    ("era", "tender"): agency_procurement.ingest_era_tenders,
    ("ecdc", "tender"): agency_procurement.ingest_ecdc_tenders,
    ("echa", "tender"): agency_procurement.ingest_echa_tenders,
    ("echa", "eoi_call"): agency_procurement.ingest_echa_calls,
    ("eige", "tender"): agency_procurement.ingest_eige_tenders,
    ("eige", "eoi_call"): agency_procurement.ingest_eige_calls,
    ("fra", "tender"): agency_procurement.ingest_fra_tenders,
    ("eea", "tender"): agency_procurement.ingest_eea_tenders,
    ("eu_osha", "tender"): agency_procurement.ingest_eu_osha_tenders,
    ("eu_osha", "eoi_call"): agency_procurement.ingest_eu_osha_calls,
    ("eurofound", "tender"): agency_procurement.ingest_eurofound_tenders,
    ("eurofound", "eoi_call"): agency_procurement.ingest_eurofound_calls,
    # Move 3 (15 Jun 2026): EIB procurement via TED API v3
    ("eib", "tender"): agency_procurement.ingest_eib_procurement,
    ("eib", "eoi_call"): agency_procurement.ingest_eib_calls,
    # Move 5 (15 Jun 2026): EU-institution framework contracts via TED API v3.
    # One scraper call writes rows under multiple body_codes (commission/eib/
    # parliament/council/ecb/eeas) with item_type='framework'. Registered
    # against EIB (batch 1 in cron's _ECONOMY_BATCHES) so the daily sweep
    # fires it — commission is explicitly excluded from _ECONOMY_BATCHES so
    # keying off it would leave Move 5 invisible to cron.
    ("eib", "framework"): agency_procurement.ingest_eu_institution_frameworks,
    ("ema", "consultation"): agency_consultations.ingest_ema_consultations,
    ("berec", "consultation"): agency_consultations.ingest_berec_consultations,
    ("eiopa", "consultation"): agency_consultations.ingest_eiopa_consultations,
    ("amla", "consultation"): agency_consultations.ingest_amla_consultations,
    ("echa", "consultation"): agency_consultations.ingest_echa_consultations,
    ("acer", "consultation"): agency_consultations.ingest_acer_consultations,
    ("srb", "consultation"): agency_consultations.ingest_srb_consultations,
    ("ecb_ssm", "consultation"): agency_consultations.ingest_ecb_ssm_consultations,
    ("eba", "consultation"): agency_consultations.ingest_eba_consultations,
    # EASA + ERA consultations: plain HTTP since 28 Dec 2026 (D12); once Playwright-rendered — run with system python3.12
    # (has Chromium), local only; not on Railway cron.
    ("easa", "consultation"): agency_consultations.ingest_easa_consultations,
    ("era", "consultation"): agency_consultations.ingest_era_consultations,
    ("fra", "charter_article"): fra_databases.ingest_fra_charterpedia,
    ("fra", "topic"): fra_databases.ingest_fra_topics,
    ("echa", "svhc_substance"): echa_candidate_list.ingest_echa_candidate_list,
    ("echa", "news"): echa_news.ingest_echa_news,
    ("echa", "topic"): echa_news.ingest_echa_topics,
    ("euda", "publication"): euda_publications.ingest_euda_publications,
    ("euda", "news"): euda_content.ingest_euda_news,
    ("euda", "event"): euda_content.ingest_euda_events,
    ("euda", "topic"): euda_content.ingest_euda_topics,
    ("berec", "news"):          berec.ingest_berec_news,
    ("berec", "publication"):   berec.ingest_berec_publications,
    ("berec", "event"):         berec.ingest_berec_events,
    ("berec", "topic"):         berec.ingest_berec_topics,
    ("acer", "news"):           acer.ingest_acer_news,
    ("acer", "publication"):    acer.ingest_acer_publications,
    ("acer", "topic"):          acer.ingest_acer_topics,
    ("eit", "news"):            eit.ingest_eit_news,
    ("eit", "event"):           eit.ingest_eit_events,
    ("eit", "topic"):           eit.ingest_eit_topics,
    ("enisa", "news"):          enisa.ingest_enisa_news,
    ("enisa", "publication"):   enisa.ingest_enisa_publications,
    ("enisa", "topic"):         enisa.ingest_enisa_topics,
    ("eu_lisa", "news"):        eulisa.ingest_eulisa_news,
    ("eu_lisa", "publication"): eulisa.ingest_eulisa_publications,
    ("eu_lisa", "event"):       eulisa.ingest_eulisa_events,
    ("eu_lisa", "topic"):       eulisa.ingest_eulisa_topics,
    ("euipo", "news"):          euipo.ingest_euipo_news,
    ("euipo", "event"):         euipo.ingest_euipo_events,
    ("euipo", "trademark"):     euipo.ingest_euipo_trademarks,
    ("euipo", "topic"):         euipo.ingest_euipo_topics,
    ("euipo", "geographical_indication"): euipo.ingest_euipo_giview,
    ("cpvo", "news"):           cpvo.ingest_cpvo_news,
    ("cpvo", "publication"):    cpvo.ingest_cpvo_publications,
    ("cpvo", "event"):          cpvo.ingest_cpvo_events,
    ("cpvo", "topic"):          cpvo.ingest_cpvo_topics,
    ("ema", "news"):            ema.ingest_ema_news,
    ("ema", "event"):           ema.ingest_ema_events,
    ("ema", "medicine"):        ema.ingest_ema_medicines,
    ("ema", "topic"):           ema.ingest_ema_topics,
    ("ecdc", "news"):           ecdc.ingest_ecdc_news,
    ("ecdc", "publication"):    ecdc.ingest_ecdc_publications,
    ("ecdc", "surveillance_topic"): ecdc.ingest_ecdc_surveillance,
    ("ecdc", "topic"):          ecdc.ingest_ecdc_topics,
    ("efsa", "news"):           efsa.ingest_efsa_news,
    ("efsa", "publication"):    efsa.ingest_efsa_publications,
    ("efsa", "topic"):          efsa.ingest_efsa_topics,
    ("eu_osha", "news"):        eu_osha.ingest_eu_osha_news,
    ("eu_osha", "publication"): eu_osha.ingest_eu_osha_publications,
    ("eu_osha", "event"):       eu_osha.ingest_eu_osha_events,
    ("eu_osha", "topic"):       eu_osha.ingest_eu_osha_topics,
    # European External Action Service (api_eeas.md) — Playwright-rendered, local
    # only (Chromium not on Railway cron), same as FRA / EASA / ERA.
    ("eeas", "news"):           eeas.ingest_eeas_news,
    ("eeas", "publication"):    eeas.ingest_eeas_publications,
    ("eeas", "event"):          eeas.ingest_eeas_events,
    ("eeas", "tender"):         eeas.ingest_eeas_tenders,
    ("eeas", "topic"):          eeas.ingest_eeas_topics,
    # Decentralised agencies (api_socjust.md) — server-rendered Drupal, plain requests.
    ("easa", "news"):           easa.ingest_easa_news,
    ("easa", "publication"):    easa.ingest_easa_publications,
    ("easa", "event"):          easa.ingest_easa_events,
    ("easa", "topic"):          easa.ingest_easa_topics,
    ("emsa", "news"):           emsa.ingest_emsa_news,
    ("emsa", "publication"):    emsa.ingest_emsa_publications,
    ("emsa", "topic"):          emsa.ingest_emsa_topics,
    ("era", "news"):            era_agency.ingest_era_news,
    ("era", "publication"):     era_agency.ingest_era_publications,
    ("era", "event"):           era_agency.ingest_era_events,
    ("era", "topic"):           era_agency.ingest_era_topics,
    ("euspa", "news"):          euspa.ingest_euspa_news,
    ("euspa", "publication"):   euspa.ingest_euspa_publications,
    ("euspa", "event"):         euspa.ingest_euspa_events,
    ("euspa", "topic"):         euspa.ingest_euspa_topics,
    ("ela", "news"):            ela.ingest_ela_news,
    ("ela", "topic"):           ela.ingest_ela_topics,
    ("efca", "news"):           efca_agency.ingest_efca_news,
    ("efca", "topic"):          efca_agency.ingest_efca_topics,
    ("eurofound", "publication"): eurofound.ingest_eurofound_publications,
    ("eurofound", "topic"):     eurofound.ingest_eurofound_topics,
    ("etf", "news"):            etf_agency.ingest_etf_news,
    ("etf", "event"):           etf_agency.ingest_etf_events,
    ("etf", "topic"):           etf_agency.ingest_etf_topics,
    ("eurojust", "news"):       eurojust_agency.ingest_eurojust_news,
    ("eurojust", "topic"):      eurojust_agency.ingest_eurojust_topics,
    ("cepol", "news"):          cepol_agency.ingest_cepol_news,
    ("cepol", "topic"):         cepol_agency.ingest_cepol_topics,
    ("europol", "news"):        europol_agency.ingest_europol_news,
    ("europol", "topic"):       europol_agency.ingest_europol_topics,
    ("frontex", "news"):        frontex_agency.ingest_frontex_news,
    ("frontex", "topic"):       frontex_agency.ingest_frontex_topics,
    ("cinea", "news"):          cinea_agency.ingest_cinea_news,
    ("cinea", "event"):         cinea_agency.ingest_cinea_events,
    ("cinea", "topic"):         cinea_agency.ingest_cinea_topics,
    ("eacea", "news"):          eacea_agency.ingest_eacea_news,
    ("eacea", "event"):         eacea_agency.ingest_eacea_events,
    ("eacea", "publication"):   eacea_agency.ingest_eacea_publications,
    ("eacea", "topic"):         eacea_agency.ingest_eacea_topics,
    ("hadea", "news"):          hadea_agency.ingest_hadea_news,
    ("hadea", "event"):         hadea_agency.ingest_hadea_events,
    ("hadea", "call"):          hadea_agency.ingest_hadea_calls,
    ("hadea", "tender"):        hadea_agency.ingest_hadea_tenders,
    ("hadea", "topic"):         hadea_agency.ingest_hadea_topics,
    ("eismea", "news"):         eismea_agency.ingest_eismea_news,
    ("eismea", "event"):        eismea_agency.ingest_eismea_events,
    ("eismea", "eic_event"):    eismea_agency.ingest_eismea_eic_events,
    ("eismea", "publication"):  eismea_agency.ingest_eismea_publications,
    ("eismea", "call"):         eismea_agency.ingest_eismea_calls,
    ("eismea", "topic"):        eismea_agency.ingest_eismea_topics,
    ("ercea", "news"):          ercea_agency.ingest_ercea_news,
    ("ercea", "event"):         ercea_agency.ingest_ercea_events,
    ("ercea", "publication"):   ercea_agency.ingest_ercea_publications,
    ("ercea", "topic"):         ercea_agency.ingest_ercea_topics,
    ("rea", "news"):            rea_agency.ingest_rea_news,
    ("rea", "event"):           rea_agency.ingest_rea_events,
    ("rea", "publication"):     rea_agency.ingest_rea_publications,
    ("rea", "topic"):           rea_agency.ingest_rea_topics,
    ("epso", "news"):           epso_agency.ingest_epso_news,
    ("epso", "topic"):          epso_agency.ingest_epso_topics,
    ("eas", "publication"):     eas_agency.ingest_eas_publications,
    ("eas", "topic"):           eas_agency.ingest_eas_topics,
    ("cdt", "news"):            cdt_agency.ingest_cdt_news,
    ("cdt", "topic"):           cdt_agency.ingest_cdt_topics,
    ("cert_eu", "news"):        cert_eu_agency.ingest_cert_eu_news,
    ("cert_eu", "advisory"):    cert_eu_agency.ingest_cert_eu_advisories,
    ("cert_eu", "publication"): cert_eu_agency.ingest_cert_eu_publications,
    ("cert_eu", "topic"):       cert_eu_agency.ingest_cert_eu_topics,
    ("cjeu", "press_release"):  cjeu_agency.ingest_cjeu_press_releases,
    ("cjeu", "case_law"):       cjeu_agency.ingest_cjeu_case_law,
    ("cjeu", "event"):          cjeu_agency.ingest_cjeu_events,
    ("cjeu", "topic"):          cjeu_agency.ingest_cjeu_topics,
    ("eca", "news"):            eca_agency.ingest_eca_news,
    ("eca", "publication"):     eca_agency.ingest_eca_publications,
    ("eca", "event"):           eca_agency.ingest_eca_events,
    ("eca", "topic"):           eca_agency.ingest_eca_topics,
    ("eesc", "news"):           eesc_agency.ingest_eesc_news,
    ("eesc", "press_release"):  eesc_agency.ingest_eesc_press_releases,
    ("eesc", "opinion"):        eesc_agency.ingest_eesc_opinions,
    ("eesc", "event"):          eesc_agency.ingest_eesc_events,
    ("eesc", "topic"):          eesc_agency.ingest_eesc_topics,
    ("cor", "news"):            cor_agency.ingest_cor_news,
    ("cor", "opinion"):         cor_agency.ingest_cor_opinions,
    ("cor", "topic"):           cor_agency.ingest_cor_topics,
    ("ombudsman", "news"):      ombudsman_agency.ingest_ombudsman_news,
    ("ombudsman", "topic"):     ombudsman_agency.ingest_ombudsman_topics,
    ("edps", "news"):           edps_agency.ingest_edps_news,
    ("edps", "press_release"):  edps_agency.ingest_edps_press_releases,
    ("edps", "publication"):    edps_agency.ingest_edps_publications,
    ("edps", "topic"):          edps_agency.ingest_edps_topics,
    ("edpb", "news"):           edpb_agency.ingest_edpb_news,
    ("edpb", "document"):       edpb_agency.ingest_edpb_documents,
    ("edpb", "public_consultation"): edpb_agency.ingest_edpb_public_consultations,
    ("edpb", "topic"):          edpb_agency.ingest_edpb_topics,
    ("eccc", "news"):           eccc_agency.ingest_eccc_news,
    ("eccc", "call"):           eccc_agency.ingest_eccc_calls,
    ("eccc", "governing_board"): eccc_agency.ingest_eccc_governing_board,
    ("eccc", "ncc"):            eccc_agency.ingest_eccc_nccs,
    ("eccc", "topic"):          eccc_agency.ingest_eccc_topics,
    ("euiss", "news"):          euiss_agency.ingest_euiss_news,
    ("euiss", "publication"):   euiss_agency.ingest_euiss_publications,
    ("euiss", "event"):         euiss_agency.ingest_euiss_events,
    ("euiss", "topic"):         euiss_agency.ingest_euiss_topics,
    ("eda", "news"):            eda_agency.ingest_eda_news,
    ("eda", "publication"):     eda_agency.ingest_eda_publications,
    ("eda", "event"):           eda_agency.ingest_eda_events,
    ("eda", "topic"):           eda_agency.ingest_eda_topics,
    ("satcen", "news"):         satcen_agency.ingest_satcen_news,
    ("satcen", "topic"):        satcen_agency.ingest_satcen_topics,
    ("esdc", "news"):           esdc_agency.ingest_esdc_news,
    ("esdc", "topic"):          esdc_agency.ingest_esdc_topics,
    ("hydrogen", "news"): partial(ju.ingest_ecl, "hydrogen", "news"),
    ("hydrogen", "event"): partial(ju.ingest_ecl, "hydrogen", "event"),
    ("hydrogen", "publication"): partial(ju.ingest_ecl, "hydrogen", "publication"),
    ("hydrogen", "topic"): partial(ju.ingest_topics, "hydrogen"),
    ("edctp3", "news"): partial(ju.ingest_ecl, "edctp3", "news"),
    ("edctp3", "event"): partial(ju.ingest_ecl, "edctp3", "event"),
    ("edctp3", "topic"): partial(ju.ingest_topics, "edctp3"),
    ("eurohpc", "news"): partial(ju.ingest_ecl, "eurohpc", "news"),
    ("eurohpc", "event"): partial(ju.ingest_ecl, "eurohpc", "event"),
    ("eurohpc", "topic"): partial(ju.ingest_topics, "eurohpc"),
    ("euratom", "publication"): partial(ju.ingest_ecl, "euratom", "publication"),
    ("euratom", "topic"): partial(ju.ingest_topics, "euratom"),
    ("aviation", "news"):       aviation_agency.ingest_aviation_news,
    ("aviation", "topic"):      aviation_agency.ingest_aviation_topics,
    ("cbe", "news"):            cbe_agency.ingest_cbe_news,
    ("cbe", "topic"):           cbe_agency.ingest_cbe_topics,
    ("ihi", "topic"):           ihi_agency.ingest_ihi_topics,
    ("chips", "news"):          chips_agency.ingest_chips_news,
    ("chips", "event"):         chips_agency.ingest_chips_events,
    ("chips", "topic"):         chips_agency.ingest_chips_topics,
    ("sesar", "news"):          sesar_agency.ingest_sesar_news,
    ("sesar", "publication"):   sesar_agency.ingest_sesar_publications,
    ("sesar", "event"):         sesar_agency.ingest_sesar_events,
    ("sesar", "topic"):         sesar_agency.ingest_sesar_topics,
    ("f4e", "news"):            f4e_agency.ingest_f4e_news,
    ("f4e", "press_release"):   f4e_agency.ingest_f4e_press_releases,
    ("f4e", "publication"):     f4e_agency.ingest_f4e_publications,
    ("f4e", "topic"):           f4e_agency.ingest_f4e_topics,
    ("rail", "news"):           rail_agency.ingest_rail_news,
    ("rail", "topic"):          rail_agency.ingest_rail_topics,
    ("sns", "publication"):     sns_agency.ingest_sns_publications,
    ("sns", "topic"):           sns_agency.ingest_sns_topics,
}

# EMA register datasets (downloadable .xlsx) — one resource per dataset.
# paediatric_plan and post_authorisation (and eba/credit_institution above) are written by the register
# writer (scripts using services/sync/register_writer), their only writer.
INGESTORS.update({("ema", _c["item_type"]): ema.EMA_DATASET_INGESTORS[_c["item_type"]]
                  for _c in ema.EMA_DATASETS if _c["item_type"] not in ("paediatric_plan", "post_authorisation")})
# EFSA scientific databases (Zenodo .xlsx).
INGESTORS.update({("efsa", _c["item_type"]): efsa.EFSA_DATASET_INGESTORS[_c["item_type"]]
                  for _c in efsa.EFSA_DATASETS})

def _longer(col: str) -> str:
    """SQL test: the incoming text of `col` is non-empty and longer than the stored one.

    Sizes in BYTES, read from the row without opening the text (O245, 27 Nov 2026). The test
    used `length(...)`, which fetches and decompresses the whole stored article to count its
    characters: on every run, for every item, about 40% of the database's disk reads. The CASE
    also keeps an empty incoming text from touching the stored one at all. "Longer" in bytes
    and in characters agree whenever the same text comes back, which is the case that matters
    (a feed teaser must not displace the article; the article sent again changes nothing).
    """
    return (f"CASE WHEN NULLIF(btrim(EXCLUDED.{col}), '') IS NULL THEN false "
            f"ELSE octet_length(btrim(EXCLUDED.{col})) > COALESCE(octet_length(economy_items.{col}), 0) END")


# A "topic" is a snapshot of a live reference page, not an article: when the publisher edits it,
# the newer text is the truth, shorter or not. With "longer wins" a page that dropped last year's
# call kept it for good (REA cluster 3, read 28 Dec 2026: stored text still said "closed on 12
# November 2025" while the page listed the 2027 call). The newer text replaces the stored one when
# it reads like the same page: its title matches, it is not a stub, and it is not a fraction of
# what is held (an offline or maintenance page).
_TOPIC_MIN_BYTES = 200
_TOPIC_MIN_SHARE = 0.25


def _replaces_topic() -> str:
    """SQL test: a re-read reference page whose text differs from the stored one.

    A CASE, so that the stored text is opened only for a topic row that passed the size and title
    tests (sizes come from the row header, never length(), O245)."""
    return ("CASE WHEN EXCLUDED.item_type = 'topic' AND octet_length(btrim(coalesce(EXCLUDED.body_txt, ''))) >= "
            f"{_TOPIC_MIN_BYTES} AND lower(btrim(EXCLUDED.title)) = lower(btrim(economy_items.title)) "
            "AND octet_length(btrim(EXCLUDED.body_txt)) >= "
            f"{_TOPIC_MIN_SHARE} * coalesce(octet_length(economy_items.body_txt), 0) "
            "THEN btrim(EXCLUDED.body_txt) IS DISTINCT FROM btrim(economy_items.body_txt) ELSE false END")


def _wins(col: str) -> str:
    """SQL test: the incoming `col` replaces the stored one."""
    return (f"(({_longer(col)}) OR (NULLIF(btrim(EXCLUDED.{col}), '') IS NOT NULL "
            f"AND {_replaces_topic()}))")


_SET_CLAUSE = """
  -- Content columns NEVER regress to empty. A scrape that comes back without a
  -- body or a date is almost always a transient fetch failure, a PDF we cannot
  -- parse, or a fetch_bodies=False discovery run -- not the publisher retracting
  -- the text. Overwriting unconditionally made every backfill temporary: the
  -- 8 Sep run composed 215 bodies and one night of crons had already destroyed
  -- 18 of them, and it silently re-nulled document_date on rows whose date had
  -- been recovered from the item's own page.
  --
  -- COALESCE keeps the stored value when the incoming one is empty; a scrape that
  -- HAS a value still overwrites normally, so genuine updates are not blocked.
  -- creation_date was already protected this way; the content columns were the gap.
  -- Cellar answers the same case-law query with and without the English title; its stand-in
  -- ("Case-law document <CELEX>") never replaces a title already held (27 Dec 2026).
  title         = CASE WHEN left(EXCLUDED.title, 18) = 'Case-law document '
                         AND NULLIF(btrim(economy_items.title), '') IS NOT NULL
                       THEN economy_items.title
                       ELSE COALESCE(NULLIF(btrim(EXCLUDED.title), ''), economy_items.title) END,
  summary       = COALESCE(NULLIF(btrim(EXCLUDED.summary), ''), economy_items.summary),
  -- The LONGER body wins (a topic snapshot: the NEWER one, _replaces_topic), which is not the same
  -- rule as "not empty wins".
  -- The backfill fetched 348 EEA articles in full; this sync ran at 15:01 the same day
  -- and put the 490-character RSS teaser back over every one of them, because a teaser
  -- is non-empty and COALESCE asks nothing else. A feed summary must never displace the
  -- article it summarises. The cost of this rule is a genuinely SHORTENED article keeping
  -- its longer previous text; that is rare, visible in the next fetch, and far cheaper
  -- than silently undoing every backfill each night.
  body_txt      = CASE WHEN """ + _wins("body_txt") + """
                       THEN btrim(EXCLUDED.body_txt) ELSE economy_items.body_txt END,
  body_html     = CASE WHEN """ + _wins("body_html") + """
                       THEN btrim(EXCLUDED.body_html) ELSE economy_items.body_html END,
  document_date = COALESCE(EXCLUDED.document_date, economy_items.document_date),
  -- Keep source_kind describing the body we actually hold: if we retained the
  -- stored body, relabelling it with this run's kind would misreport provenance.
  -- source_kind must describe the body we actually KEPT, so it follows the same test.
  source_kind   = CASE WHEN """ + _wins("body_txt") + """
                       THEN EXCLUDED.source_kind ELSE economy_items.source_kind END,
  guid          = COALESCE(NULLIF(btrim(EXCLUDED.guid), ''), economy_items.guid),
  -- Procurement fields (migration 256). Never regress to empty, like the content
  -- columns above; a run that did not re-read a procedure sends NULL and keeps them.
  tender_reference = COALESCE(NULLIF(btrim(EXCLUDED.tender_reference), ''), economy_items.tender_reference),
  status        = COALESCE(EXCLUDED.status, economy_items.status),
  deadline      = COALESCE(EXCLUDED.deadline, economy_items.deadline),
  creation_date = COALESCE(economy_items.creation_date, EXCLUDED.creation_date),
  -- fetched_at moves only with a write: the guard below skips a row this run would
  -- not change (O237, 9 Nov 2026). "The cron read this feed" is recorded once per
  -- feed in economy_feed_reads (_record_feed_reads), which /api/v2/news/latest and
  -- scraper_health.py read beside max(fetched_at).
  fetched_at    = now()"""

# Skip a row this run would not change (O237, 9 Nov 2026). Every run used to rewrite every item
# it read, because fetched_at = now() made each row "different": a new version in 14 indexes, the
# touch and tsvector triggers re-run over the full text, 30 KB of write log per item, about half
# of the database's WAL over a weekend (1,079 batches, ~16.7 GB). Built from _SET_CLAUSE itself
# (services/sql_upsert_guard.py), so a column added to the SET is compared without anyone
# remembering to. fetched_at is left out on purpose: it always differs.
# The two bodies are not compared by value: comparing reads the whole stored text (O245). Each
# changes exactly when its "longer wins" test is true, so that test stands in for it.
_GUARD = only_if_changed(_SET_CLAUSE, "economy_items", skip=("fetched_at",),
                         changed_when={"body_txt": _wins("body_txt"), "body_html": _wins("body_html")})


_UPSERT = """
INSERT INTO economy_items
  (body_code, item_type, title, summary, public_url, body_txt, body_html,
   document_date, creation_date, source_kind, guid, tender_reference, status, deadline)
VALUES
  (%(body_code)s, %(item_type)s, %(title)s, %(summary)s, %(public_url)s, %(body_txt)s,
   %(body_html)s, %(document_date)s, %(creation_date)s, %(source_kind)s, %(guid)s,
   %(tender_reference)s, %(status)s, %(deadline)s)
ON CONFLICT (body_code, item_type, public_url) DO UPDATE SET""" + _SET_CLAUSE + _GUARD + """
RETURNING (xmax = 0) AS inserted;
"""


_UPSERT_BATCH = """
INSERT INTO economy_items
  (body_code, item_type, title, summary, public_url, body_txt, body_html,
   document_date, creation_date, source_kind, guid, tender_reference, status, deadline)
VALUES %s
ON CONFLICT (body_code, item_type, public_url) DO UPDATE SET""" + _SET_CLAUSE + _GUARD + """
RETURNING (xmax = 0) AS inserted;
"""


# Item types that report something that ALREADY happened. A future date on these
# is always a parse error -- news cannot be published tomorrow. Deliberately does
# NOT cover tender / eoi_call / event / research_project / grant, which are
# legitimately future-dated: on 19 Aug 2026, 3,433 of 3,434 "future-dated" rows
# were exactly those, and reading that count without the item_type produced a
# phantom regression report. The real defect was a single news row.
# A call or tender's document_date is its publication: an opening or a deadline ahead is not one (funding
# standard 5; 8 HaDEA calls dated by an opening up to June 2027, 1 EEAS tender by its launch, 2 Nov 2026).
_PAST_ONLY_TYPES = {"news", "press_release", "publication", "speech", "statement",
                    "call", "tender", "grant", "eoi_call", "framework"}


def _drop_furniture_bodies(it) -> None:
    """A body that is only a consent banner or a bot check is no body at all.

    The upsert keeps the LONGER body, so junk competes with junk on length: on 17 Oct 2026
    the Court of Auditors run rendered a 334-character cookie banner and it replaced the
    307-character one already stored, on 77 rows (98 of 135 ECA rows hold a banner).
    Sent as NULL, the stored body stays, and a real article fetched later is never
    blocked by a banner that merely happens to be longer.
    """
    from services.news.rendered_article import looks_like_challenge, looks_like_consent_banner_only
    from services.scrapers.economy_common import is_outage_page, looks_like_file_bytes
    bt = getattr(it, "body_txt", None)
    # So is the Commission's outage page, and its 2,770 characters beat most EEAS tender texts: it
    # replaced them, and no later good read could replace it (27 tenders, 2 Nov 2026; register O72).
    if is_outage_page(bt) or is_outage_page(getattr(it, "body_html", None)):
        it.body_txt = None
        it.body_html = None
        return
    # Markup with no text in it is no body either: an EDA news row stored the literal
    # "<body>\n\n</body>" (15 characters) as its body_txt (18 Oct 2026).
    tags_only = bool(bt) and not re.sub(r"<[^>]*>", "", bt).strip()
    # Nor is a file's bytes read as text ("PK... [Content_Types].xml", "%PDF-"): 84 rows, 18 Oct 2026.
    if bt and (tags_only or looks_like_consent_banner_only(bt) or looks_like_challenge(bt)
               or looks_like_file_bytes(bt)):
        it.body_txt = None
        it.body_html = None


# Registers write "no date" as a date: ESMA's FIRDS gives 1900-01-01 and 9999-12-30, EUIPO 1900-01-01
# (105 rows and 1 row, 27 Dec 2026). The source's line stays in body_txt; the date field is empty.
def _reject_placeholder_date(it) -> None:
    d = getattr(it, "document_date", None)
    if d and (d.year >= 9999 or (d.year, d.month, d.day) == (1900, 1, 1)):
        it.document_date = None


def _reject_future_news_date(it) -> None:
    """Null a future document_date on a past-only item type.

    Nulls rather than guesses a date: feed ordering already falls back to
    created_at, so a NULL degrades the item to "undated" instead of parking it
    at the top of every feed until the date passes. On 24 Aug 2026 one eugovtech
    row titled "Startups' Corner Digest | July 2026" carried 2026-12-02 and sat
    above genuinely fresh items.
    """
    d = getattr(it, "document_date", None)
    if not d or getattr(it, "item_type", None) not in _PAST_ONLY_TYPES:
        return
    try:
        day = d.date() if hasattr(d, "date") else d
        if day > _dt.date.today() + _dt.timedelta(days=1):   # 1 day of tz slack
            print(f"[WARN] {it.body_code}/{it.item_type}: future document_date {day} "
                  f"on a past-only type -> nulled ({(it.title or '')[:60]})")
            it.document_date = None
    except Exception:  # noqa: BLE001 - a date guard must never break an ingest
        pass


# A NEW news row is dated or not written (11 September 2026). Same rule, same
# resolver, as the eu_news_items writers: services/news/write_guard.py explains why
# a refusal goes to the run ledger instead of the exit code. News types only;
# publications, events and tenders are outside this rule.
_NEWS_TYPES = {"news", "press_release"}
_UNDATED_REFUSED: list = []
# Resources a site refused this run (economy_common.SourceBlocked): "body/type: why".
_BLOCKED: list = []
# Resources this run did not read in full (they raised, a part of them did, or a procurement list
# that holds rows listed nothing): reported as degraded. Until 27 Dec 2026 an exception only printed
# a line and the run was recorded `success`; EEA tenders had not been read since 5 December.
_FAILED: list = []
_NOTHING_READ: list = []   # resources that expected pages and read none: the run exits 1
_PROCUREMENT_TYPES = ("tender", "eoi_call", "grant")


def _existing_urls(keys) -> set:
    """(body_code, item_type, public_url) triples already stored.

    A fresh SQLAlchemy session rather than the run's ChunkedDb cursor: the upsert
    below reconnects on a dropped Supabase connection, and a query issued on that
    cursor before the upsert would not."""
    from sqlalchemy import text as _text
    from core.database import SessionLocal
    urls = sorted({k[2] for k in keys})
    # With the body and the type, so the table's own unique index answers. By address alone
    # there is no index: each call read all 730,000 rows from disk (about 100 calls and 17 GB
    # in two weeks, O245, 27 Nov 2026).
    bodies, types = sorted({k[0] for k in keys}), sorted({k[1] for k in keys})
    s = SessionLocal()
    try:
        rows = s.execute(_text("SELECT body_code, item_type, public_url FROM economy_items "
                               "WHERE body_code = ANY(:b) AND item_type = ANY(:t) AND public_url = ANY(:u)"),
                         {"b": bodies, "t": types, "u": urls}).all()
    finally:
        s.close()
    return {(r[0], r[1], r[2]) for r in rows}


# A body selling or giving away its own assets is not buying anything: on 20 Oct 2026 the
# tender and call endpoints served nine such notices (ECHA "Notice of public auction -
# furniture" twice, ENISA "Auction Sale of Agency Vehicle", ECDC "Disposal of furniture and ICT
# equipment", an EEAS donation and vehicle auction, and Cedefop's Greek notice giving its old
# equipment away, twice). Procurement types only: the Innovation Fund's "Fixed Premium
# Auction" is a funding competition and is item type grant.
_ASSET_DISPOSAL = re.compile(
    r"\b(?:public\s+auction|auction\s*[-–]?\s*sale|sale\s+by\s+auction|notice\s+of\s+(?:public\s+)?auction"
    r"|sale\s+of\s+(?:used|surplus|old|second-hand|agency)|disposal\s+of|donation\s+of\s+surplus"
    r"|free\s+of\s+charge)\b|δωρεάν", re.I)


def _is_asset_disposal(it) -> bool:
    return it.item_type in ("tender", "eoi_call") and bool(_ASSET_DISPOSAL.search(it.title or ""))


def _refuse_undated_new_news(by_url: dict, *, existing_fn=_existing_urls, resolve=None) -> list:
    """Date NEW undated news items from their own page; drop the ones that stay undated.

    Mutates `by_url`. Stock rows (already stored) pass untouched, as do dated items
    and non-news types. Returns the refusals and appends them to _UNDATED_REFUSED,
    which main() records once at the end of the run.
    """
    undated = [k for k, it in by_url.items() if k[1] in _NEWS_TYPES and not it.document_date]
    if not undated:
        return []
    if resolve is None:
        from services.news.item_date import resolve_item_date as resolve
    listed = [k[2] for k in by_url]   # before refusals are popped: the listing's own hosts
    existing = existing_fn(undated)
    refused = []
    for k in undated:
        if k in existing:
            continue
        dt, why = resolve(k[2])
        if dt is not None:
            by_url[k].document_date = dt
        else:
            by_url.pop(k)
            refused.append({"source_key": f"{k[0]}/{k[1]}", "undated_reason": why,
                            "source_url": k[2]})
    from services.news.write_guard import mark_off_site
    mark_off_site(refused, listed)
    _UNDATED_REFUSED.extend(refused)
    return refused


_REPOINT = """
UPDATE economy_items e SET public_url = %(url)s, item_type = %(it)s
 WHERE e.body_code = %(bc)s AND e.tender_reference = %(ref)s
   AND (e.public_url <> %(url)s OR e.item_type <> %(it)s)
   AND NOT EXISTS (SELECT 1 FROM economy_items x
                    WHERE x.body_code = %(bc)s AND x.item_type = %(it)s AND x.public_url = %(url)s)
"""


def _repoint_by_reference(db: "ChunkedDb", items) -> None:
    """A procurement row's identity is its reference, not its page address.

    Cedefop renamed two procedure pages (old slugs 301 to the new ones) and each rename
    created a second row, because the upsert conflicts on (body_code, item_type,
    public_url). Before the upsert, move a row we already hold under the same
    reference to the item's current URL and type, so the upsert updates it in place.
    Migration 256's partial unique index on (body_code, tender_reference) backs this.
    """
    for it in items:
        ref = (it.extras or {}).get("tender_reference")
        if ref:
            db.cur.execute(_REPOINT, {"url": it.public_url, "it": it.item_type,
                                      "bc": it.body_code, "ref": ref})


# The partial unique index on (body_code, tender_reference) allows one row per reference, and a
# run can carry one reference on several pages: HaDEA prints HADEA/2026/OP/0020 on the prior
# information notice and on the call, and HORIZON-CL4-2026-03 on four Space call pages (26 Oct
# 2026). Sent twice, the batch upsert fails and the body's whole run with it. A reference printed
# on several pages identifies none of them alone, so none of them is given it (before the repoint,
# which would otherwise move the stored row to each page in turn); nor is an item whose reference
# another row already holds and the repoint could not move. The rest of each item is written.

def _leave_expired_out(db: "ChunkedDb", body: str, itype: str, by_url: dict) -> None:
    """Drop the items retention deletes (before 2019) unless the row is still held."""
    old = [k for k, it in by_url.items() if retention.expired_item(
        it.item_type, brussels_day(it.document_date), (it.extras or {}).get("deadline"))]
    if not old:
        return
    held = {r[0] for r in _public_urls(db, body, itype)}
    left = [k for k in old if by_url[k].public_url not in held]
    for k in left:
        del by_url[k]
    if left:
        print(f"[retention] {body}/{itype}: {len(left)} item(s) from before 2019 not written again", flush=True)


def _shared_references_to_none(items) -> None:
    from collections import Counter
    counts = Counter((it.body_code, (it.extras or {}).get("tender_reference")) for it in items)
    for it in items:
        ref = (it.extras or {}).get("tender_reference")
        if ref and counts[(it.body_code, ref)] > 1:
            it.extras["tender_reference"] = None


def _drop_references_held_elsewhere(db: "ChunkedDb", items) -> None:
    todo = [it for it in items if (it.extras or {}).get("tender_reference")]
    if not todo:
        return
    keys = tuple({(it.body_code, it.extras["tender_reference"]) for it in todo})
    db.cur.execute("SELECT body_code, tender_reference, item_type, public_url FROM economy_items "
                   "WHERE (body_code, tender_reference) IN %s", (keys,))
    held = {(b, r): (t, u) for b, r, t, u in db.cur.fetchall()}
    for it in todo:
        owner = held.get((it.body_code, it.extras["tender_reference"]))
        if owner is not None and owner != (it.item_type, it.public_url):
            it.extras["tender_reference"] = None


def _keep_stored_type(items) -> None:
    """A run that did not read a procedure's own page must not reclassify it.

    Cedefop's reader knows tender vs call for expression of interest from the detail
    page's Procurement type; a listing-only row falls back to a guess from the
    reference. On 30 Sep 2026 the first daily run (10:12 UTC) guessed 9 archived calls
    as tenders: 7 were written a second time under 'tender' and 2 were moved there.
    Items marked type_from_page=False take the type of the row already stored for the
    same page (or the same reference), when there is one."""
    todo = [it for it in items if (it.extras or {}).get("type_from_page") is False]
    if not todo:
        return
    from sqlalchemy import text as _text
    from core.database import SessionLocal
    s = SessionLocal()
    try:
        rows = s.execute(_text(
            "SELECT body_code, public_url, tender_reference, item_type FROM economy_items "
            "WHERE body_code = ANY(:b) AND (public_url = ANY(:u) OR tender_reference = ANY(:r))"),
            {"b": sorted({it.body_code for it in todo}),
             "u": [it.public_url for it in todo],
             "r": [it.extras["tender_reference"] for it in todo if it.extras.get("tender_reference")]},
        ).all()
    finally:
        s.close()
    by_url = {(r[0], r[1]): r[3] for r in rows}
    by_ref = {(r[0], r[2]): r[3] for r in rows if r[2]}
    for it in todo:
        stored = by_url.get((it.body_code, it.public_url)) or by_ref.get(
            (it.body_code, it.extras.get("tender_reference")))
        if stored:
            it.item_type = stored


# Ingestors that skip items already stored complete (economy_common.needs_fetch). Each
# re-fetched everything it listed and timed out at 600s on every run until 6 Oct 2026.
_USES_KNOWN = {
    ("srb", "news"), ("srb", "publication"), ("srb", "event"),
    ("parliament", "mep_declaration"), ("parliament", "mep_assistant_register"),
    ("parliament", "supporting_analysis"),
    ("euda", "news"), ("euda", "event"), ("euda", "publication"),
}


# The stored length is only ever asked "is it under 200 characters?" (economy_common.needs_fetch).
# A text of 800 bytes or more has at least 200 characters whatever its alphabet, and its size is
# read from the row; only a short text, which is stored in the row itself, is counted exactly.
# `length()` on every row opened every stored article: 4,085 calls in two weeks (O245).
_KNOWN_ROWS_SQL = (
    "SELECT public_url, title, document_date, "
    "CASE WHEN octet_length(body_txt) >= 800 THEN octet_length(body_txt) "
    "ELSE coalesce(length(body_txt), 0) END, guid "
    "FROM economy_items WHERE body_code = %s AND item_type = %s")


def _known_rows(db: ChunkedDb, body: str, itype: str) -> list:
    db.execute(_KNOWN_ROWS_SQL, (body, itype))
    rows = db.fetchall()
    db.rollback()  # read-only: never hold a transaction open while the ingestor scrapes
    return rows


def _public_urls(db: ChunkedDb, body: str, itype: str) -> list:
    db.execute("SELECT public_url FROM economy_items WHERE body_code = %s AND item_type = %s", (body, itype))
    rows = db.fetchall()
    db.rollback()
    return rows


def _unread_last_time(db: ChunkedDb) -> list[str]:
    """The months the last CJEU reconcile did not reach, from its run row: the job that ever named
    some is found by the text, and only its latest finished run counts."""
    from services.scrapers.economy_cjeu import UNREAD_MARK
    db.execute("SELECT error FROM sync_runs WHERE status IN ('success', 'degraded') AND source_key = "
               "(SELECT source_key FROM sync_runs WHERE error LIKE %s ORDER BY finished_at DESC LIMIT 1) "
               "ORDER BY finished_at DESC LIMIT 1", (f"%{UNREAD_MARK}%",))
    rows = db.fetchall()
    db.rollback()
    text = (rows[0][0] or "") if rows else ""
    listed = text.split(UNREAD_MARK, 1)[1].split(";")[0] if UNREAD_MARK in text else ""
    return re.findall(r"\d{4}-\d{2}", listed)


def _load_known(db: ChunkedDb, body: str, itype: str) -> None:
    from services.scrapers.economy_common import set_known
    set_known(body, itype, _known_rows(db, body, itype))


def _run_one(db: ChunkedDb, body: str, itype: str, *, fetch_bodies: bool, legal_limit: int,
             refetch_all: bool = False, full_year: bool = False) -> int:
    from services.scrapers import economy_common as ec
    fn = INGESTORS[(body, itype)]
    if fetch_bodies and (body, itype) in _USES_KNOWN:
        _load_known(db, body, itype)
    # Every ingestor reaches an item's page through economy_common.fetch_detail_dated,
    # which skips an item this scope already holds complete (13 Oct 2026). The stored
    # rows are read on the first item page asked for, not here: the bulk datasets
    # (118,000 FTS rows, 97,000 ESMA instruments) read no item page at all.
    if fetch_bodies and not refetch_all:
        ec.set_scope(body, itype, lambda: _known_rows(db, body, itype))
    try:
        if itype == "legal":
            items = fn(limit=legal_limit)
        else:
            # --full-year only means something to the CJEU case-law read.
            covered: list[str] = []
            extra = ({"full_year": True, "coverage": covered, "first_months": _unread_last_time(db)}
                     if full_year and (body, itype) == ("cjeu", "case_law") else {})
            items = fn(fetch_bodies=fetch_bodies, **extra)
    finally:
        ec.clear_scope()
    _FAILED.extend(f"{body}/{itype}: {note}" for note in ec.take_partial_reads())
    if not items and itype in _PROCUREMENT_TYPES:
        held_n = len(_public_urls(db, body, itype))
        db.rollback()
        if held_n:
            _FAILED.append(f"{body}/{itype}: listed nothing, {held_n} item(s) held")
    _keep_stored_type(items)
    # Dedupe within this run by the conflict target so a single multi-row INSERT
    # never tries to upsert the same (body_code, item_type, public_url) twice
    # (ON CONFLICT DO UPDATE cannot affect one row twice in the same statement).
    by_url: dict = {}
    for it in items:
        if it.public_url and _is_asset_disposal(it):
            continue
        if it.public_url:
            _reject_placeholder_date(it)
            _reject_future_news_date(it)
            _drop_furniture_bodies(it)
            by_url[(it.body_code, it.item_type, it.public_url)] = it
    _refuse_undated_new_news(by_url)
    _leave_expired_out(db, body, itype, by_url)
    _shared_references_to_none(by_url.values())
    _repoint_by_reference(db, by_url.values())
    _drop_references_held_elsewhere(db, by_url.values())
    rows = [(it.body_code, it.item_type, it.title, it.summary, it.public_url, it.body_txt,
             it.body_html, brussels_day(it.document_date), it.creation_date, it.source_kind, it.guid,
             (it.extras or {}).get("tender_reference"), (it.extras or {}).get("status"),
             (it.extras or {}).get("deadline"))
            for it in by_url.values()]
    if full_year and (body, itype) == ("cjeu", "case_law"):
        held = {r[0] for r in _public_urls(db, body, itype)}
        missing = [url for (_, _, url) in by_url if url not in held]
    # Batched multi-row upsert via execute_values — orders of magnitude fewer
    # round-trips than row-by-row (essential for large datasets like FTS ~118k).
    batch = 500
    n = written = 0
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        for attempt in range(3):
            try:
                # RETURNING gives one row per item inserted or changed; an item the guard
                # skipped returns nothing (O237).
                written_now = len(execute_values(db.cur, _UPSERT_BATCH, chunk, page_size=batch, fetch=True))
                db.commit()
                written += written_now
                break
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                # Supabase dropped the connection — reconnect and retry the chunk.
                try:
                    db.cur.close(); db.conn.close()
                except Exception:
                    pass
                db.conn = psycopg2.connect(db._dsn, connect_timeout=15)
                db.conn.autocommit = db._autocommit
                db.cur = db.conn.cursor()
                if attempt == 2:
                    raise
        n += len(chunk)
        if n % 5000 == 0 or i + batch >= len(rows):
            print(f"    {body}/{itype}: {n}/{len(rows)} upserted", flush=True)
    _record_feed_reads(db, rows)
    if full_year and (body, itype) == ("cjeu", "case_law"):
        if covered:
            print(f"[INFO] cjeu case law reconcile covered {covered[0]}", flush=True)   # in the run's output tail
        if missing:
            print(f"[SYNC_STATUS] degraded: CJEU case law reconcile found {len(missing)} document(s) the "
                  "table lacked (inserted)", flush=True)
    print(f"[OK] {body}/{itype}: upserted {n} items ({written} written, {n - written} unchanged)", flush=True)
    return n


def _record_feed_reads(db: ChunkedDb, rows: list) -> None:
    """Record that this run read each (body_code, item_type) it upserted (O237, 9 Nov 2026).

    fetched_at used to move on every row every run, and two readers take max(fetched_at) per
    feed to tell a scraper that stopped from a publisher that went quiet: /api/v2/news/latest
    (`last_fetched`, `fetch_age_days`) and scripts/scraper_health.py. Rows the guard skips keep
    their fetched_at now, so the read is recorded here, one small row per feed, and both readers
    take the later of the two. Only feeds that returned items: a run that read nothing must go
    stale, exactly as its rows' fetched_at used to.
    """
    counts: dict = {}
    for r in rows:
        counts[(r[0], r[1])] = counts.get((r[0], r[1]), 0) + 1
    if not counts:
        return
    try:
        execute_values(db.cur, """
            INSERT INTO economy_feed_reads (body_code, item_type, items_read)
            VALUES %s
            ON CONFLICT (body_code, item_type) DO UPDATE
               SET scraped_at = now(), items_read = EXCLUDED.items_read, last_updated = now()""",
            [(b, t, c) for (b, t), c in counts.items()])
        db.commit()
    except psycopg2.Error as exc:
        # Not silent: without this row a quiet feed reads as stale (its items are no longer
        # rewritten), so the run says so and the tier records it as degraded.
        db.rollback()
        print(f"[SYNC_STATUS] degraded: feed read not recorded for "
              f"{', '.join(f'{b}/{t}' for b, t in counts)} ({exc.__class__.__name__}: {str(exc).strip().splitlines()[0]})",
              flush=True)


class _OutOfTime(BaseException):
    """The run's time budget ran out. A BaseException, so a scraper's own `except
    Exception` around a page cannot swallow it and carry on."""


# Below this many seconds left, the next resource is not started at all.
_MIN_START_SECONDS = 20


@contextlib.contextmanager
def _deadline(seconds: float):
    """Raise _OutOfTime in this (the main) thread after `seconds`, and every 10 s after
    that until the block is left, so a clean-up that hangs in turn (asyncio cancelling a
    Playwright page) is cut as well. No-op when `seconds` is None."""
    if seconds is None:
        yield
        return

    def _ring(signum, frame):
        raise _OutOfTime()

    old = signal.signal(signal.SIGALRM, _ring)
    signal.setitimer(signal.ITIMER_REAL, max(seconds, 0.01), 10)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def _end_children() -> None:
    """After a stop at the budget, end what this run started (Chromium, the Playwright
    driver): an orphan holding our stdout keeps the cron runner waiting until its kill.
    Only as the leader of our own session, which the cron runner gives every script
    (start_new_session=True); from a terminal the group is the shell's job."""
    try:
        if os.getsid(0) != os.getpid():
            return
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # the group includes this process
        os.killpg(os.getpgrp(), signal.SIGTERM)
    except OSError:
        pass


def _run_targets(db, targets, run_one, max_seconds: float | None) -> tuple[int, str | None, list[str]]:
    """Run each (body, item_type) in turn: (items stored, the resource stopped at the
    budget or None, the resources not started). One resource failing never stops the
    rest; the budget does, after keeping everything already stored."""
    deadline = time.monotonic() + max_seconds if max_seconds else None
    total, stopped, not_started = 0, None, []
    for body, itype in targets:
        left = None if deadline is None else deadline - time.monotonic()
        if stopped or (left is not None and left < _MIN_START_SECONDS):
            not_started.append(f"{body}/{itype}")
            continue
        try:
            with _deadline(left):
                total += run_one(body, itype)
        except _OutOfTime:
            signal.setitimer(signal.ITIMER_REAL, 0)  # a ring can land before _deadline's own reset
            db.rollback()
            stopped = f"{body}/{itype}"
            print(f"[WARN] {stopped}: stopped at the time budget of {max_seconds:.0f}s", flush=True)
        except SourceBlocked as exc:
            db.rollback()
            _BLOCKED.append(f"{body}/{itype}: {exc}")
            print(f"[WARN] blocked by the site: {body}/{itype}: {exc}", flush=True)
        except NothingRead as exc:
            db.rollback()
            _NOTHING_READ.append(f"{body}/{itype}")
            _FAILED.append(f"{body}/{itype}: {exc}")
            print(f"[ERROR] {body}/{itype}: {exc}", flush=True)
        except Exception as exc:  # one resource failing must not abort the rest
            db.rollback()
            _FAILED.append(f"{body}/{itype}: {type(exc).__name__}: {str(exc).splitlines()[0][:160] if str(exc) else ''}")
            print(f"[ERROR] {body}/{itype}: {exc}", flush=True)
    return total, stopped, not_started


def main() -> None:
    ap = argparse.ArgumentParser(description="Backfill economy_items (ECB folder).")
    ap.add_argument("--body", choices=["dpp", "ecb", "ecb_ssm", "eba", "esma", "eiopa", "esrb", "srb", "eib", "amla", "eppo", "esm", "berec", "acer", "eit", "enisa", "eu_lisa", "euipo", "cpvo",
                             "ema", "ecdc", "efsa", "eu_osha", "commission", "parliament", "council", "eea", "echa", "emsa", "euda", "eige", "cedefop", "euaa", "fra", "eeas", "efca", "eurojust", "etf", "easa", "era", "euspa", "ela", "eurofound", "cepol", "europol", "frontex", "cinea", "eacea", "hadea", "eismea", "ercea", "rea", "epso", "eas", "cdt", "cert_eu", "cjeu", "eca", "eesc", "cor", "ombudsman", "edps", "edpb", "eccc", "euiss", "eda", "satcen", "esdc", "hydrogen", "edctp3", "eurohpc", "euratom", "aviation", "cbe", "ihi", "chips", "sesar", "f4e", "rail", "sns", "interoperable", "eugovtech"])
    ap.add_argument("--type", default="all",
                    help="'all' (every resource registered for the body) or a specific item_type.")
    ap.add_argument("--all-ecb", action="store_true", help="ECB + SSM, every available type")
    ap.add_argument("--no-bodies", action="store_true", help="skip detail-page body fetch (faster)")
    ap.add_argument("--refetch-all", action="store_true",
                    help="fetch every listed item's page again, including the ones stored complete")
    ap.add_argument("--full-year", action="store_true",
                    help="cjeu case_law: the weekly reconcile, the last 24 months and one older quarter, read twice (not only the last two months)")
    ap.add_argument("--legal-limit", type=int, default=200)
    ap.add_argument("--max-seconds", type=float, default=0,
                    help="stop at this many seconds, keep what is stored and report the run "
                         "degraded (0 = no limit; the cron passes one below its kill)")
    ap.add_argument("--fail-on-error", action="store_true",
                    help="exit 1 when a resource raised, was blocked or listed no item at all "
                         "(for a job that runs one resource and is recorded by it)")
    ap.add_argument("--fts-previous-year", action="store_true",
                    help="commission funding_recipient: read the file of two calendar years ago instead of the "
                         "latest one, which the Commission re-saves after it is published")
    args = ap.parse_args()
    if args.fts_previous_year:
        key = ("commission", "funding_recipient")
        INGESTORS[key] = partial(commission_funding.ingest_eu_funding_recipients,
                                           year=_dt.datetime.now(_dt.timezone.utc).year - 2)

    if args.all_ecb:
        targets = [k for k in INGESTORS]
    elif args.body:
        if args.type == "all":
            targets = [(b, t) for (b, t) in INGESTORS if b == args.body]
        else:
            targets = [(args.body, args.type)] if (args.body, args.type) in INGESTORS else []
        if not targets:
            ap.error(f"no ingestor for body={args.body} type={args.type}")
    else:
        ap.error("pass --body or --all-ecb")

    db = ChunkedDb(autocommit=False)
    read_something: set = set()

    def one(body: str, itype: str) -> int:
        n = _run_one(db, body, itype, fetch_bodies=not args.no_bodies,
                     legal_limit=args.legal_limit, refetch_all=args.refetch_all,
                     full_year=args.full_year)
        if n:
            read_something.add((body, itype))
        return n

    try:
        total, stopped, not_started = _run_targets(db, targets, one, args.max_seconds or None)
        print(f"[DONE] total upserted: {total}", flush=True)
        _BLOCKED.extend(take_refusals())   # hosts http_get was refused by (D12)
        if stopped or not_started:
            # Before 14 Oct 2026 the cron killed this run at 600 s: recorded `failed`, with
            # no word on which page it was on. Now it says, and keeps what it stored.
            _end_children()
            from services.sync.freshness import BUDGET_STOP
            print(f"[SYNC_STATUS] degraded: {BUDGET_STOP} ({args.max_seconds:.0f}s) during "
                  f"{stopped or 'none'}; not started: {', '.join(not_started) or 'none'}; "
                  f"{total} item(s) stored"
                  + (f"; blocked by the site ({'; '.join(_BLOCKED)[:300]})" if _BLOCKED else ""), flush=True)
        elif _BLOCKED or _FAILED or PARTIAL:
            # Three ways a run can owe something, named together: A1's _FAILED (a listing not
            # read in full, fed by economy_common.note_partial_read), the site's refusals, and
            # A2's economy_common.PARTIAL (a reader that stopped part-way).
            why = []
            if _FAILED:
                why.append(f"not read in full ({'; '.join(_FAILED)[:500]})")
            if _BLOCKED:
                why.append(f"blocked by the site ({'; '.join(_BLOCKED)[:500]})")
            if PARTIAL:
                why.append(f"read part-way ({'; '.join(PARTIAL)[:500]})")
            print(f"[SYNC_STATUS] degraded: {'; '.join(why)}; {total} item(s) stored", flush=True)

        # New news items nobody could date were NOT upserted. Record them in the
        # ledger (never the exit code; see services/news/write_guard.py).
        if _UNDATED_REFUSED:
            try:
                from core.database import SessionLocal
                from services.news.write_guard import record_refusals
                s = SessionLocal()
                try:
                    record_refusals(s, f"economy_{args.body or 'all_ecb'}", _UNDATED_REFUSED)
                finally:
                    s.close()
            except Exception as exc:  # noqa: BLE001 - reporting must never break a sync
                print(f"[WARN] could not record {len(_UNDATED_REFUSED)} undated refusal(s): "
                      f"{type(exc).__name__}", flush=True)

        # Say what was DROPPED, not only what was upserted. The Interoperable /
        # EU GovTech listings fall back to "the first date-shaped string in the
        # card", which once stored a July digest as 2 December 2026 and pinned it
        # to the top of every recency feed for three months. The guard added on
        # 26 Aug 2026 rejects such rows -- but a rejection nobody prints is just
        # the original silent failure wearing a nicer hat.
        try:
            from services.scrapers.economy_interoperable import future_dated_rejects
            rejected = future_dated_rejects()
            if rejected:
                print(f"[WARN] dropped {len(rejected)} future-dated news item(s) "
                      f"-- a news item cannot be published in the future:", flush=True)
                for title, when in rejected[:5]:
                    print(f"  [WARN]   {when}  {title}", flush=True)
                if len(rejected) > 5:
                    print(f"  [WARN]   ...and {len(rejected) - 5} more", flush=True)
        except Exception as exc:  # noqa: BLE001 - reporting must never break a sync
            print(f"[WARN] could not report future-dated rejects: "
                  f"{type(exc).__name__}", flush=True)
        if _NOTHING_READ:
            print(f"[ERROR] no page was read for {', '.join(_NOTHING_READ)}", flush=True)
            sys.exit(1)
        if args.fail_on_error and not (stopped or not_started):
            empty = [f"{b}/{t}" for b, t in targets if (b, t) not in read_something]
            if empty:
                print(f"[ERROR] nothing was read for {', '.join(empty)}: it raised, was blocked or "
                      f"listed no item", flush=True)
                sys.exit(1)
    finally:
        db.close()


if __name__ == "__main__":
    main()
