"""Facts of every law that has a canon page or a deep-dive, for the "essentials" box and the question data
that frontend/scripts/seo_heads.mjs puts on those pages in six languages.

People type the bare name of a law, its acronym or its number. Until 29 Dec 2026 most pages answered none of them
in a form a search engine or an assistant could lift: 48 of 58 canon pages and all 15 deep-dives had no question data.

Everything comes from our own tables: eu_laws (acts) and legislative_carriages (procedures, the nightly copy of the
Parliament's Legislative Observatory). Nothing is typed by hand except the names, in frontend/scripts/law_names.txt.
Raises rather than write a gap. Run it before a build:  python3.12 backend/scripts/build_law_facts.py
"""
import datetime as dt
import json
import os
import pathlib
import re
import sys

from dotenv import dotenv_values
from sqlalchemy import create_engine, text

ROOT = pathlib.Path(__file__).resolve().parents[2]
NAMES = ROOT / "frontend/scripts/law_names.txt"
OUT = ROOT / "frontend/scripts/law_facts.json"
LANGS = ("en", "es", "fr", "it", "nl", "ca")

# Which act or proposal each page is about. Canon pages say it in their own structured data; these do not.
ACTS = {
    "/eucanon/2018-859_amazon_state_aid/": ["32018D0859"],
    "/eucanon/2020-1412_tirrenia/": ["32020D1412"],
    "/pharma-laws/": ["32026R2648", "32026L2649"],
}
PROPOSALS = {
    "/affordable-housing-act/": "2026/0268(COD)", "/biotech-act/": "2025/0406(COD)", "/chips-act-2/": "2026/0139(COD)",
    "/cloud-ai-act/": "2026/0138(COD)", "/critical-medicines-act/": "2025/0102(COD)", "/csam-regulation/": "2022/0155(COD)",
    "/digital-networks-act/": "2026/0013(COD)", "/eu-inc/": "2026/0074(COD)", "/european-innovation-act/": "2026/0264(COD)",
    "/industrial-accelerator-act/": "2026/0068(COD)", "/kids-act/": "2026/0286(COD)", "/late-payments/": "2023/0323(COD)",
    "/public-procurement-act/": "2026/0265(COD)",
    "/passenger-mobility-package-2026/": "2026/0113(COD) 2026/0114(COD) 2026/0115(COD)",
}
REFS = sorted({r for v in PROPOSALS.values() for r in v.split()})
# The Observatory's words -> the sentence we show. An unknown status stops the build: better than a wrong sentence.
STATUS = {
    "Awaiting committee decision": "committee",
    "Awaiting Parliament's position in 1st reading": "parliament",
    "Awaiting Council's 1st reading position": "council",
    "Procedure completed, awaiting publication in Official Journal": "unpublished",
}
# Regulation 2026/2648 Art. 185 and Directive 2026/2649 (applies from 24 December 2028).
REPLACED = {c: ["32026R2648", "2028-12-24"] for c in ("32000R0141", "32004R0726", "32006R1901")} | {"32001L0083": ["32026L2649", "2028-12-24"]}


# The date in the act's own text was moved later (MDR: Regulation 2020/561) or corrected (Machinery: 20 January 2027,
# corrigendum of 4 July 2023), so "as adopted, it applies from ..." would send the reader to a wrong date.
MOVED = {"32017R0745", "32023R1230"}
DATE = r"(\d{1,2} (?:January|February|March|April|May|June|July|August|September|October|November|December) \d{4})"


def applies(celex: str, body: str) -> str | None:
    """The general date of application, in the act's own final articles. None when the act names no single date."""
    flat = " ".join((body or "").split())
    if celex[5] == "L":
        m = re.search(r"(?:They|Member States) shall (?:\w+ ){0,3}?apply (?:them|those (?:measures|provisions)|the measures) (?:as )?from " + DATE, flat)
    else:
        start = max(flat.rfind("shall enter into force"), 0)
        m = re.search(r"\b(?:it|this Regulation) shall (?:\w+ )?apply (?:as )?from " + DATE, flat[start:start + 900], re.I)
    return dt.datetime.strptime(m[1], "%d %B %Y").date().isoformat() if m else None


def kind(celex: str, title: str) -> str:
    """basic (Parliament and Council), or the Commission's own act: implementing, delegated, decision."""
    if "Implementing" in title[:40]:
        return "implementing"
    if "Delegated" in title[:40]:
        return "delegated"
    if title.startswith("Commission Decision"):
        return "decision"
    if "of the European Parliament and of the Council" not in title[:140] and not title.startswith("Council Regulation"):
        raise ValueError(f"{celex}: which kind of act is this? {title[:90]}")
    return "basic"


def act(row) -> dict:
    n = re.match(r"(?:Commission |Council )?(?:Implementing |Delegated )?(?:Regulation|Directive|Decision) (?:\((E[CU])\) )?(?:No )?(\d+/\d+)(?:/(E[CU]))?", row.title)
    if not n:
        raise ValueError(f"{row.celex}: no number in {row.title[:80]}")
    eif = row.eif[0] if row.eif else None
    k = kind(row.celex, row.title)
    if not row.oj or (k != "decision" and not eif):
        raise ValueError(f"{row.celex}: no Official Journal reference or no entry into force")
    out = {"celex": row.celex, "type": row.celex[5], "kind": k, "num": n[2], "eu": n[1] or n[3], "oj": row.oj, "adopted": row.d}
    if eif:
        out["inForce"] = eif
    if k != "decision" and row.celex not in MOVED and (day := applies(row.celex, row.body)) and day != eif:
        out["applies"] = day
    trade = bool(re.search(r"(countervailing|anti-dumping) dut", row.title[:260]))
    if trade:
        out["trade"] = True   # such duties lapse or are renewed after five years: we do not say "in force"
    if row.procedures:
        # A Council act of 2004 like the Merger Regulation went through consultation, not co-decision.
        out["procedure"] = f"{row.procedures[0]}({'CNS' if row.title.startswith('Council ') else 'COD'})"
    if row.celex in REPLACED:
        out["replacedBy"], out["replacedOn"] = REPLACED[row.celex]
    return out


def database_url() -> str:
    here = pathlib.Path(os.environ.get("BRUBRU_ENV_DIR", ROOT))
    for f in (here / "backend/.env", here / ".env"):
        if f.exists() and (url := dotenv_values(f).get("DATABASE_URL")):
            return url
    sys.exit("no DATABASE_URL: set BRUBRU_ENV_DIR to the checkout that has the .env file")


def main() -> None:
    names = {}
    for line in NAMES.read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        page, *rest = [x.strip() for x in line.split(" | ")]
        if len(rest) != 7 or not all(rest):
            raise ValueError(f"{page}: {len(rest)} columns")
        names[page] = {"names": dict(zip(LANGS, rest)), "also": [x.strip() for x in rest[6].split(",")]}
    pages = dict(ACTS)
    for page in names:
        if page not in ACTS and page not in PROPOSALS:
            html = (ROOT / f"frontend/public{page}index.html").read_text(encoding="utf-8")
            pages[page] = [re.search(r'"legislationIdentifier":\s*"(3\d{4}[RLD]\d{4})"', html)[1]]
    today = dt.date.today().isoformat()
    engine = create_engine(database_url())
    with engine.connect() as c:
        wanted = sorted({x for v in pages.values() for x in v} | {r[0] for r in REPLACED.values()})
        rows = {r.celex: r for r in c.execute(text(
            "select celex, title, procedures, in_force, entry_into_force::text[] eif, oj_reference oj, date::text d, right(body_txt, 400000) body from eu_laws where celex = any(:a)"), {"a": wanted})}
        procs = {r.ref: r for r in c.execute(text(
            "select oeil_procedure_ref ref, oeil_text_body body, oeil_body_fetched_at::date::text read from legislative_carriages where oeil_procedure_ref = any(:a)"), {"a": REFS})}
        published = {p for (p,) in c.execute(text("select unnest(procedures) from eu_laws where procedures && :a"), {"a": [r[:9] for r in REFS]})}
    if missing := set(wanted) - set(rows):
        raise ValueError(f"not in eu_laws: {missing}")
    out = {"checked": today, "acts": {k: act(r) for k, r in rows.items()}, "pages": {}}
    for page, n in names.items():
        entry = dict(n)
        if page in PROPOSALS:
            entry["proposals"] = []
            for ref in PROPOSALS[page].split():
                r = procs[ref]
                if ref[:9] in published:
                    raise ValueError(f"{page}: {ref} is published as a law; it is no longer a proposal")
                words = " ".join(re.split(r"\bPlease go\b", r.body.split("\n Status ", 1)[1])[0].split())
                com = re.search(r"(COM\(\d{4}\))0*(\d+)", r.body)
                entry["proposals"].append({"procedure": ref, "com": f"{com[1]} {com[2]}", "status": STATUS[words], "read": r.read})
        else:
            entry["acts"] = pages[page]
            for cx in pages[page]:
                a = out["acts"][cx]
                if a["kind"] == "basic" and not rows[cx].in_force and a["inForce"] > today:
                    raise ValueError(f"{cx} is not in force yet: the box would say it is")
        out["pages"][page] = entry
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(out['pages'])} pages, {len(out['acts'])} acts, checked {today}")


if __name__ == "__main__":
    main()
