"""Build the EU Law Comply package for the operator duties of the 22nd Russia sanctions package.

Written on 18 December 2026, the day Council Regulation (EU) 2026/2846 entered into
force, as the `/lawdrop` phase-2 step. Phase 1 found no cluster for any sanctions act.

Scope, on purpose: ONLY what Regulation (EU) 2026/2846 adds to or changes in
Regulation (EU) No 833/2014. The standing duties of that regulation, and the asset
freezes of Regulation (EU) No 269/2014, are not restated here; the description says so,
because a company that passed this package alone would not be "sanctions compliant".

Every row was written from the article text in the Official Journal (OJ L, 2026/2846,
17.12.2026), and the standing article it amends was read in the consolidated version of
27 November 2026 (CELEX 02014R0833-20261127). Dates are the ones each article states.

Idempotent: matched by article label, deletes nothing, safe to re-run.

Usage (from backend/):
  python3.12 -m scripts.seed_russia_sanctions_cluster --dry-run
  python3.12 -m scripts.seed_russia_sanctions_cluster --apply
"""
import argparse
import json
import logging
import sys
from pathlib import Path

project_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(project_root / "backend"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(project_root / ".env")
load_dotenv(project_root / "backend" / ".env")
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

from sqlalchemy import text  # noqa: E402

from core.database import SessionLocal  # noqa: E402

CELEX = "32026R2846"
CLUSTER_NAME = "Russia sanctions: what the 22nd package adds (Reg 2026/2846)"
POLICY_AREA = "Trade and Economic Security"
PRIORITY = "high"
DROP = "2026-12-18"
WIND_DOWN = "2027-01-07"
MARCH = "2027-03-19"

DESCRIPTION = (
    "Council Regulation (EU) 2026/2846 of 17 December 2026, the economic part of the 22nd "
    "package of sanctions against Russia. It amends Regulation (EU) No 833/2014 and entered "
    "into force on 18 December 2026. This package covers ONLY what that act adds or changes: "
    "it does not restate the standing prohibitions of Regulation (EU) No 833/2014 or the asset "
    "freezes of Regulation (EU) No 269/2014, which continue to apply. Four dates matter. "
    "18 December 2026: the new bans apply, including transactions with the newly listed banks, "
    "crypto and payment platforms, the energy-sector ban and the sport rules. 7 January 2027: "
    "last day to end financial messaging with the newly listed banks and to end relationships "
    "with the entities listed on 18 December 2026 in Annex XLV, and start of the ban on crypto "
    "providers established in Kyrgyzstan. 30 January 2027: commercial "
    "codes of listed air carriers, unless the Council decides otherwise. 19 March 2027: "
    "maritime services to tankers insured in Russia, posts in the governing bodies of Russian "
    "corporations, fuels refined elsewhere from Russian fuel oil or vacuum gas oil, and the "
    "first alumina report."
)

APPLICABILITY = (
    "Anyone bound by Article 13 of Regulation (EU) No 833/2014: nationals of a Member State "
    "wherever they are, entities incorporated under the law of a Member State inside or outside "
    "the Union, and anyone for business done in whole or in part within the Union. In practice: "
    "banks, payment and crypto-asset service providers, exporters and freight forwarders, fuel "
    "importers and traders, ports, shipowners, ship managers and marine insurers, energy "
    "engineering and service companies, airlines' distribution and code-issuing partners, "
    "directors who sit on Russian boards, and sports and cultural organisations."
)

SEED_TAG = {"source": "lawdrop_curated_seed", "seeded_at": DROP, "law_celex": CELEX}

# (article <=50, text, criticality, applicable_entity <=100, deadline, addressee, interpretive)
REQUIREMENTS = [
    ("Art 5ad + Annex XLV (end ties by 7 January)",
     "Screen counterparties against the replaced Annex XLV and stop every direct or indirect "
     "transaction with the banks, payment providers and crypto-asset service providers "
     "established outside the Union that it lists. For those listed with a date of 18 December "
     "2026, transactions necessary to terminate the relationship are still allowed until "
     "7 January 2027, and so are those needed to end specialised financial messaging services. "
     "The ban also reaches anyone acting on behalf of, or at the direction of, a listed entity "
     "and mirror or successor providers.",
     "critical", "Banks, payment and crypto-asset service providers, and any operator paying through them",
     WIND_DOWN, "economic_operator", False),

    ("Art 5h + Annex XIV (Russian banks added)",
     "Screen against the enlarged Annex XIV and stop every direct or indirect transaction with "
     "the Russian financial institutions added on 18 December 2026, and with entities in Russia "
     "owned for more than 50 % by one of them. Transactions necessary to end the provision of "
     "specialised financial messaging services to them are allowed until 7 January 2027. The "
     "exceptions in Article 5h(1a), for example for diplomatic missions and for Union nationals "
     "who lived in Russia before 24 February 2022, stay in place.",
     "critical", "Banks, financial messaging providers and any operator with payments to or from Russia",
     WIND_DOWN, "economic_operator", False),

    ("Art 5ad(1)(d) and (e) (networks, crypto mining)",
     "Check non-bank counterparties too. The ban now covers a company that merely forms part of "
     "a network offering cross-border payment, netting, set-off or settlement services that "
     "frustrate the sanctions (Annex XLV, Part D), and a company that supports the crypto-asset "
     "infrastructure in Russia, including mining (Part E). A listed counterparty needs no "
     "banking licence to be off limits.",
     "important", "Traders, payment agents, technology suppliers and any operator using payment agents",
     DROP, "economic_operator", False),

    ("Art 5bc + Annex LVII (crypto in Kyrgyzstan)",
     "From 7 January 2027, do not engage in any transaction, directly or indirectly, with any "
     "crypto-asset service provider, or any platform for exchanging or transferring crypto-"
     "assets, established in Kyrgyzstan. It is the first country the Council has placed in Annex "
     "LVII, so the ban covers the whole sector there and not only named firms. Excepted: "
     "transactions by Union nationals who live in Kyrgyzstan and did so before that date.",
     "critical", "Crypto-asset service providers, payment providers and any operator using crypto-assets",
     WIND_DOWN, "economic_operator", False),

    ("Art 3k(1a) + Annex XXXVII (no transit)",
     "Nine more product codes exported from the Union may no longer cross Russia on their way to "
     "another country: stainless steel drill pipe, casing and oil or gas line pipe (7304 24, "
     "7306 11), boilers (8402 19), gas turbines (8411 81, 8411 82), pumps (8413 60, 8413 81, "
     "8414 80) and industrial furnaces (8417 80). Check the route of open shipments to Central "
     "Asia, Mongolia and China, not only the destination.",
     "important", "Exporters, freight forwarders and carriers of pipes, turbines, pumps and furnaces",
     DROP, "economic_operator", False),

    ("Art 5ad(3a) (two banks, ban from 19 June 2027)",
     "JSC Solid Bank and the State Bank for Foreign Economic Affairs of Turkmenistan "
     "(Turkmenvnesheconombank) are listed, but the transaction ban applies to them only from "
     "19 June 2027. The Commission reports to the Council by 19 May 2027 on whether to keep the "
     "two listings, so plan an exit and watch that report.",
     "recommended", "Operators banking with or through either of the two banks",
     "2027-06-19", "economic_operator", False),

    ("Art 3s(2a) and (2b) (tankers insured in Russia)",
     "From 19 March 2027, do not provide any of the services in Article 3s(1) to a tanker for "
     "crude oil, petroleum products or liquefied natural gas whose protection and indemnity "
     "insurance comes from a provider established in Russia: port, anchorage and lock access, "
     "flag registration, financing, insurance and brokering, bunkering, supplies, crew changes, "
     "cargo handling and tugs, or ship-to-ship transfers. This applies even when the ship is on "
     "no list, so ask for the insurance certificate before the service. Distress, emergency "
     "port calls and protection of life and the environment are excepted.",
     "critical", "Ports, shipowners, ship managers, marine insurers, brokers, bunker and tug operators",
     MARCH, "economic_operator", False),

    ("Art 3s + Annex XLII (vessels added)",
     "Update vessel screening by IMO number: ships added to Annex XLII on 18 December 2026 may "
     "not enter Union ports or receive the services in Article 3s(1). The grounds for listing "
     "now include carrying refined petroleum products TO Russia, so deliveries into Russia are "
     "also a warning sign, not only exports from it.",
     "critical", "Ports, shipping companies, charterers, marine insurers and brokers",
     DROP, "economic_operator", False),

    ("Art 3ma(1) (fuels from Russian fuel oil)",
     "From 19 March 2027, do not buy, import or transfer into the Union petroleum products (CN "
     "code 2710) made in a third country from Russian fuel oil or vacuum gas oil. The same ban "
     "has applied to products made from Russian crude oil since 21 January 2026. At import, "
     "provide evidence of the country of origin of the crude oil, fuel oil or vacuum gas oil "
     "used, unless the product comes from a partner country in Annex LI. Products from countries "
     "that were net exporters in the previous calendar year are presumed to be of domestic "
     "origin unless the authority has reasonable grounds to think otherwise.",
     "critical", "Importers, traders and distributors of refined petroleum products",
     MARCH, "economic_operator", False),

    ("Art 3t (Russian energy sector, general ban)",
     "Do not sell, supply, transfer or export goods, technology or services, directly or "
     "indirectly, to anyone in Russia for use in the Russian energy sector, and do not provide "
     "technical assistance, brokering or financing for it. Exempt: oil production projects with "
     "regular commercial production established before 25 February 2025, and software or "
     "assistance urgently needed to prevent a serious accident. A national authority may "
     "authorise supplies for the Union's critical energy supply, diplomatic missions, "
     "humanitarian purposes or the exclusive use of Union-owned subsidiaries in Russia.",
     "critical", "Energy engineering, equipment, software and service companies and their financiers",
     DROP, "economic_operator", False),

    ("Art 3b(1a) (no transit of refining goods)",
     "Goods and technology for oil refining and gas liquefaction listed in Annex X may no longer "
     "cross Russia on their way from the Union to another country. Re-route, or ask the national "
     "authority for an authorisation under Article 3b(4a) before shipping.",
     "important", "Exporters, freight forwarders and carriers of Annex X goods",
     DROP, "economic_operator", False),

    ("Art 3k + Annex XXIII (two new product codes)",
     "Cinchona alkaloids (CN code 2939 20) and nickel alloys (CN code 7502 20) are now in Annex "
     "XXIII, so exporting them to Russia or for use in Russia is banned. Contracts "
     "concluded before 18 December 2026, and ancillary contracts needed to perform them, may be "
     "carried out until 19 March 2027. Reclassify stock and open orders now: after that date a "
     "pre-existing contract is no longer an excuse.",
     "important", "Exporters of cinchona alkaloids (quinine and similar) and of nickel alloys",
     MARCH, "economic_operator", False),

    ("Art 3k(8) (alumina reports, every 3 months)",
     "A company constituted under the law of a Member State but owned or controlled, directly or "
     "indirectly, by a Russian entity must report every sale, supply, transfer or export to "
     "Russia of aluminium oxide (CN code 2818 20 00) to the competent authority where it is "
     "established: by 19 March 2027 and every three months after that. For each shipment: "
     "weight, value, origin, transport document and means of transport, places and dates of "
     "loading and discharge, the contract, the buyer, the consignee in Russia and the volume per "
     "smelter.",
     "important", "Union companies owned or controlled by Russian entities that export alumina",
     MARCH, "economic_operator", False),

    ("Annex IV and Annex VII (new end users and goods)",
     "Update export screening for two lists: the companies added to Annex IV, for which tighter "
     "restrictions on dual-use and advanced technology apply, including companies outside "
     "Russia; and the items added to Annex VII, among them capacitors, pressure sensors, "
     "glycerol of 30 % purity or more, silicon nitride and carbides.",
     "important", "Exporters of dual-use, electronic, chemical and advanced-technology goods",
     DROP, "economic_operator", False),

    ("Art 5aa(1ca) (politically exposed persons)",
     "A politically exposed person, as defined in Article 2(1), point (34), of Regulation (EU) "
     "2024/1624, may not hold any post in the governing body of an entity established in Russia. "
     "This has applied since 18 December 2026, without a transition. Excepted: bodies that "
     "promote democracy, human rights or the rule of law, historical responsibility programmes "
     "or ethnic minorities, and cultural, educational and media bodies.",
     "critical", "Politically exposed persons, and companies that nominate them to Russian boards",
     DROP, "economic_operator", False),

    ("Art 5aa(1cc) (no seats on Russian boards)",
     "From 19 March 2027 nobody bound by the Regulation may hold a post in the governing body of "
     "a corporation with shared capital established in Russia, such as a joint stock or limited "
     "liability company. Excepted: joint ventures concluded before 18 December 2026; "
     "corporations established before that date and owned or controlled by Union or partner-"
     "country nationals or companies; former Union subsidiaries sold under compulsion after "
     "24 February 2022; civil society, cultural, educational and media bodies; and Union "
     "nationals who lived in Russia before 18 December 2026.",
     "critical", "Directors and board members, and companies with joint ventures or stakes in Russia",
     MARCH, "economic_operator", False),

    ("Art 5aa(1cd) (tell the authority about the post)",
     "Relying on one of the exceptions in Article 5aa(1cd) is not silent: the operator must "
     "inform the competent authority of the Member State of incorporation or nationality of any "
     "post in the governing body of such a corporation. The article sets no separate date for "
     "this notice, so prepare it before the ban starts on 19 March 2027.",
     "important", "Operators keeping a seat on a Russian board under an exception",
     None, "economic_operator", False),

    ("Art 3da (codes of listed air carriers)",
     "Do not issue, maintain or allow the continued use of commercial identifiers or codes for "
     "air carriers listed in Regulation (EU) No 269/2014. For carriers in Annex I to that "
     "Regulation this applies from 30 January 2027, unless the Council, having examined the "
     "cases, decides otherwise. Identifiers issued by the International Civil Aviation "
     "Organization are not covered.",
     "important", "Bodies issuing airline codes, booking and ticketing systems, interline partners",
     "2027-01-30", "economic_operator", False),

    ("Art 5ai + Annex LIV (takers of seized firms)",
     "Do not engage in any transaction with the entities in Annex LIV: those that benefited from "
     "the compulsory transfer of companies in Russia previously owned by Union operators, and the "
     "transferred companies themselves. Transactions needed for permitted medical, agricultural "
     "and food products, for access to justice in a Member State and for recovering damages are "
     "excepted.",
     "important", "Companies that lost a Russian subsidiary, and their former suppliers and customers",
     DROP, "economic_operator", False),

    ("Art 5t(2)(g) and (h) (no Russian state money)",
     "Sports federations, associations, teams and clubs, and cultural associations, organisations "
     "and foundations established in the Union may not accept donations, economic benefits or "
     "support, directly or indirectly, from the Government of Russia, from publicly controlled "
     "Russian entities, from companies they own for more than 50 % outside the Union, or from "
     "anyone acting for them. A national authority may authorise an exception under Article "
     "5t(3). Check sponsors and donors, not only public grants.",
     "important", "Sports and cultural organisations established in the Union",
     DROP, "economic_operator", False),

    ("Art 5y (events: flags, teams, officials)",
     "At sporting events on the territory of the Union: no athletes competing on behalf of or "
     "under the flag of the Russian Federation, no teams or delegations of Russian nationals, no "
     "official symbols such as flag, emblem, colours or anthem, and no accreditation of Russian "
     "Government officials in their official capacity. Individual participation that is not under "
     "the flag is not banned by this article, but Member States may go further.",
     "critical", "Organisers and promoters of sporting events in the Union, clubs and athletes",
     DROP, "economic_operator", False),

    ("Art 5z (governing bodies of sport)",
     "International, Union-level and national sports federations established in the Union may not "
     "allow Russian nationals to hold posts in their governing bodies or to exercise voting "
     "rights. This does not apply to people who are also nationals of a Member State, of another "
     "European Economic Area country or of Switzerland.",
     "important", "International, Union-level and national sports federations established in the Union",
     DROP, "economic_operator", False),

    # --- context: binds authorities, or is an option rather than a duty -------------
    ("Art 3db + Annex XLVI (list still empty)",
     "Transactions with entities outside the Union that Annex XLVI lists for frustrating the "
     "aviation prohibitions in Articles 3c, 3d and 3da are banned. The Regulation published that "
     "annex without any name, so there was nobody to screen against on 18 December 2026. Watch "
     "the annex: the ban applies to each name from the date it is added.",
     "recommended", "Airlines, lessors, maintenance companies and parts suppliers", None,
     "economic_operator", True),

    ("Art 5bd (Commission list of crypto wallets)",
     "The Commission is empowered to publish a list of crypto-wallet addresses linked to people "
     "and entities under a transaction ban or an asset freeze. Once published it is a screening "
     "source for crypto-asset service providers. No list was in this Regulation.",
     "recommended", "European Commission", None, "commission", True),

    ("Art 5x (travel notice for Russian diplomats)",
     "A Member State that decides to require notice of travel from Russian diplomatic and "
     "consular staff must follow the conditions of this article, which applies from 19 March "
     "2027. It creates no duty for companies.",
     "recommended", "Member States", MARCH, "member_state", True),

    ("Art 12b (leaving Russia: permits to end 2027)",
     "National authorities may authorise otherwise banned sales, supplies, licences and services "
     "until 31 December 2027 where strictly necessary to divest from Russia or wind down business "
     "there, under the conditions of the article. It is an option on application, not a duty.",
     "recommended", "National competent authorities", "2027-12-31", "national_authority", True),

    ("Art 11c (Russian judgments not enforced)",
     "Courts and authorities in the Union may not recognise or enforce Russian injunctions and "
     "judgments based on Articles 248.1 and 248.2 of the Russian Arbitration Procedure Code, nor "
     "other Russian decisions holding a Union operator liable over a contract affected by these "
     "sanctions. It protects the company; it asks nothing of it.",
     "recommended", "Courts and authorities of the Member States", None, "member_state", True),
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    apply = args.apply and not args.dry_run

    for article, body, crit, entity, *_ in REQUIREMENTS:
        if len(article) > 50 or len(entity) > 100:
            print(f"[ERROR] too long: article {len(article)}/50 {article!r}, entity {len(entity)}/100")
            return 1
    labels = [r[0] for r in REQUIREMENTS]
    if len(labels) != len(set(labels)):
        print("[ERROR] duplicate article labels")
        return 1

    db = SessionLocal()
    plan = []
    try:
        law_id = db.execute(text("SELECT id FROM eu_laws WHERE celex=:x"), {"x": CELEX}).scalar()
        if not law_id:
            print(f"[ERROR] {CELEX} is not in eu_laws.")
            return 1
        cluster_id = db.execute(text("SELECT id FROM law_clusters WHERE name=:n"),
                                {"n": CLUSTER_NAME}).scalar()
        if cluster_id:
            plan.append(f"cluster already present (id {cluster_id})")
        else:
            cluster_id = db.execute(text("""
                INSERT INTO law_clusters (name, primary_law_id, description, applicability,
                    policy_area, priority_level, is_startup_focused, is_published)
                VALUES (:n, :p, :d, :a, :pa, :pr, false, true) RETURNING id"""),
                {"n": CLUSTER_NAME, "p": law_id, "d": DESCRIPTION, "a": APPLICABILITY,
                 "pa": POLICY_AREA, "pr": PRIORITY}).scalar()
            plan.append(f"INSERT law_clusters '{CLUSTER_NAME}' -> id {cluster_id}")
        if not db.execute(text("SELECT 1 FROM cluster_laws WHERE cluster_id=:c AND law_id=:l"),
                          {"c": cluster_id, "l": law_id}).scalar():
            db.execute(text("INSERT INTO cluster_laws (cluster_id, law_id) VALUES (:c,:l)"),
                       {"c": cluster_id, "l": law_id})
            plan.append(f"ATTACH {CELEX} to cluster {cluster_id}")

        added = interp = 0
        for article, body, crit, entity, deadline, addressee, interpretive in REQUIREMENTS:
            if db.execute(text("""SELECT 1 FROM law_requirements
                                   WHERE cluster_id=:c AND law_id=:l AND article=:a"""),
                          {"c": cluster_id, "l": law_id, "a": article}).scalar():
                continue
            meta = {**SEED_TAG, "addressee": addressee}
            if interpretive:
                meta["interpretive"] = "true"
                interp += 1
            db.execute(text("""
                INSERT INTO law_requirements (law_id, cluster_id, article, requirement_text,
                    criticality, applicable_entity, deadline, extra_metadata)
                VALUES (:l,:c,:a,:t,:crit,:e,:d, CAST(:m AS jsonb))"""),
                {"l": law_id, "c": cluster_id, "a": article, "t": body, "crit": crit,
                 "e": entity, "d": deadline, "m": json.dumps(meta)})
            added += 1
        plan.append(f"INSERT {added} requirements ({interp} interpretive, {added - interp} binding)")
        print("=== PLAN ===")
        for p in plan:
            print("  -", p)
        if not apply:
            db.rollback()
            print("\n[DRY-RUN] nothing written. Re-run with --apply")
            return 0
        db.commit()
        rows = db.execute(text("""
            SELECT deadline::text, count(*) FROM law_requirements WHERE cluster_id=:c
               AND COALESCE(extra_metadata->>'interpretive','')<>'true' GROUP BY 1 ORDER BY 1"""),
            {"c": cluster_id}).fetchall()
        print(f"\n[OK] committed. Cluster {cluster_id}; binding rows by date: "
              + ", ".join(f"{d or 'no date'}: {n}" for d, n in rows))
        if not any(d == DROP for d, _ in rows):
            print("[WARN] no binding obligation carries the drop date")
        return 0
    except Exception as exc:
        db.rollback()
        print(f"[ERROR] {type(exc).__name__}: {exc}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
