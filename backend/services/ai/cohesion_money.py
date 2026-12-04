"""How much cohesion money a region or a country receives, for the chat.

4 December 2026: "¿Cuánto dinero de los fondos de cohesión recibe Andalucía?" was answered with
EUR 18,650 million. The figure does not exist: the model halved a national total it had found in
a press title. The amounts were in `eu_cohesion_finances` all along (one row per programme, fund
and category of region, 2021-2027), and the chat could only read the catalogue of datasets.

`money_block(question)` names the programmes of every region or country in the question and adds
them up. It returns None when the question names no place, so nothing changes for other questions.

Programme titles are in the country's own language ("Cataluña - ERDF", "Cataluna - ESF+"), and
people ask in six languages, so `_ALIASES` maps the foreign names. Titles that are also ordinary
words are left out on purpose ("Marche" is French "marché", "Réunion" is Spanish "reunión").
"""
import re
import time
import unicodedata
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from .cluster_query import COUNTRY_ISO, english_view

_FUND = {
    "ERDF": "ERDF (regional development)",
    "ESF": "ESF+ (social fund)",
    "CF": "Cohesion Fund",
    "JTF": "Just Transition Fund",
}
_COHESION_URL = "https://cohesiondata.ec.europa.eu/programmes/"
_TTL = 6 * 3600
_cache: Dict[str, Any] = {"at": 0.0, "rows": None}

# The regions that have programmes of their own, as the folded first part of the title. An
# explicit list: most other titles are topics ("Social Inclusion", "Just Transition"), and a
# question about a topic must not be answered with the programmes that carry its name. Left out
# on purpose: "Marche" (French "marché"), "Réunion" (Spanish "reunión"), "Sud", "West", "Norte".
_REGIONS = set("""
andalucia|aragon|asturias|baleares|canarias|cantabria|castilla la mancha|castilla leon|cataluna|ceuta
extremadura|galicia|la rioja|madrid|melilla|murcia|navarra|pais vasco|valencia
abruzzo|basilicata|bolzano|calabria|campania|emilia romagna|friuli venezia giulia|lazio|liguria|lombardia
molise|piemonte|puglia|sardegna|sicilia|toscana|trento|umbria|valle d aosta|veneto
auvergne rhone alpes|bourgogne franche comte|bretagne|centre val de loire|corse|grand est|guadeloupe|guyane
hauts de france|ile de france et bassin de la seine|martinique|mayotte|normandie|nouvelle aquitaine|occitanie
pays de la loire|saint martin
brussels capital region|flanders|german speaking community|wallonia
noord nederland|oost nederland|west nederland|zuid nederland
baden wurttemberg|bayern|berlin|brandenburg|bremen|hamburg|hessen|mecklenburg vorpommern|niedersachsen
nordrhein westfalen|rheinland pfalz|saarland|sachsen|sachsen anhalt|schleswig holstein|thuringen
alentejo|algarve|azores|lisbon|madeira
anatoliki makedonia thraki|attiki|dytiki ellada|dytiki makedonia|ionia nisia|ipeiros|kentriki makedonia|kriti
notio aigaio|peloponnisos|sterea ellada|thessalia|voreio aigaio
dolny slask|kujawy i pomorze|lodzkie|lubelskie|lubuskie|malopolska|mazowsze|opolskie|podkarpacie|podlaskie
pomorze|pomorze zachodnie|slaskie|swietokrzyskie|warmia i mazury|wielkopolska
bucharest ilfov|south muntenia|south west oltenia|aland|stockholm
""".replace("\n", "|").strip("|").split("|")) - {""}

# what people write -> the folded place in the programme title
_ALIASES = {
    "andalucia": "andalusia|andalousie|andalusie",
    "cataluna": "catalunya|catalonia|catalogne|catalogna|catalonie",
    "pais vasco": "pais basc|basque country|pays basque|paesi baschi|baskenland|euskadi",
    "canarias": "canary islands|illes canaries|iles canaries|isole canarie|canarische eilanden|islas canarias",
    "baleares": "balearic islands|illes balears|islas baleares|iles baleares|isole baleari|balearen",
    "valencia": "comunitat valenciana|comunidad valenciana|valencian community|pais valencia",
    "castilla leon": "castilla y leon|castella i lleo|castile and leon|castille et leon|castiglia e leon",
    "castilla la mancha": "castella la manxa|castile la mancha|castille la manche",
    "navarra": "navarre",
    "asturias": "asturies",
    "galicia": "galice|galizia|galicie",
    "flanders": "vlaanderen|flandre|flandes|fiandre",
    "wallonia": "wallonie|valonia|vallonia",
    "brussels capital region": "region de bruxelles|region bruxelloise|brussels gewest|region de bruselas|regio de brussel les",
    "bayern": "bavaria|baviera|baviere|beieren",
    "sachsen": "saxony|sajonia|saxe|sassonia|saksen|saxonia",
    "sachsen anhalt": "saxony anhalt|sajonia anhalt|saxe anhalt|sassonia anhalt|saksen anhalt|saxonia anhalt",
    "guyane": "french guiana|guayana francesa|guaiana francesa|guyana francese|frans guyana",
    "niedersachsen": "lower saxony|baja sajonia|basse saxe|bassa sassonia|nedersaksen|baixa saxonia",
    "nordrhein westfalen": "north rhine westphalia|renania del norte westfalia|rhenanie du nord westphalie|renania settentrionale vestfalia|noordrijn westfalen|renania del nord westfalia",
    "hessen": "hesse|assia",
    "thuringen": "thuringia|turingia|thuringe",
    "lombardia": "lombardy|lombardie|llombardia|lombardije",
    "toscana": "tuscany|toscane",
    "piemonte": "piedmont|piemont|piamonte",
    "sicilia": "sicily|sicile|sicilie",
    "sardegna": "sardinia|cerdena|sardenya|sardaigne|sardinie",
    "puglia": "apulia|pouilles|pulla",
    "lazio": "latium",
    "bretagne": "brittany|bretana|bretanya|bretagna",
    "normandie": "normandy|normandia",
    "corse": "corsica|corcega|corsega",
    "occitanie": "occitania",
    "nouvelle aquitaine": "nueva aquitania|nova aquitania|nuova aquitania|new aquitaine",
    "ile de france et bassin de la seine": "ile de france",
    "azores": "acores|azoren|azzorre",
    "lisbon": "lisboa|lisbonne|lissabon|lisbona",
    "madeira": "madere",
    "peloponnisos": "peloponnese|peloponeso|peloponnes",
    "kriti": "crete|creta|kreta",
    "attiki": "attica|atica|attique",
    "thessalia": "thessaly|tesalia|thessalie|tessaglia",
    "dolny slask": "lower silesia|baja silesia|basse silesie|bassa slesia|neder silezie",
    "slaskie": "upper silesia|silesian voivodeship",
    "mazowsze": "mazovia|masovia|mazovie",
    "malopolska": "lesser poland",
    "wielkopolska": "greater poland",
    "pomorze": "pomerania|pomeranie",
}


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").replace("ł", "l").replace("Ł", "L"))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def place_of(title: str) -> str:
    """'Wallonia 2027 – BE – ERDF/JTF' -> 'wallonia'; '' when the title names no place."""
    head = re.split(r"\s+[-–]\s*|\s(?:ERDF|ESF\+)", (title or "").replace("\xa0", " "))[0]
    head = _fold(re.sub(r"\s*(?:Regional Programme.*|20\d\d.*)$", "", head))
    head = {"extermadura": "extremadura", "castilla y leon": "castilla leon", "wallonia brussels": "wallonia",
            "ap bolzano": "bolzano", "ap trento": "trento"}.get(head, head)
    return head if head in _REGIONS else ""


def _rows() -> List[Dict[str, Any]]:
    if _cache["rows"] is not None and time.monotonic() - _cache["at"] < _TTL:
        return _cache["rows"]
    from sqlalchemy import text
    from core.database import SessionLocal

    db = SessionLocal()
    try:
        rows = [dict(r) for r in db.execute(text(
            "SELECT fund, ms, cci, cci_title, total, status_date FROM eu_cohesion_finances "
            "WHERE fund IN ('ERDF','ESF','CF','JTF') AND ms IS NOT NULL AND ms <> 'TC' AND total > 0"
        )).mappings()]
    finally:
        db.close()
    if rows:
        _cache.update(at=time.monotonic(), rows=rows)
    return rows


def find_places(question: str, rows: List[Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    """(folded regions, country codes) named in the question. Regions win over their country."""
    asked = f" {_fold(question)} "
    known = {p for p in (place_of(r["cci_title"]) for r in rows) if p}
    names = {p: p for p in known}
    for place, others in _ALIASES.items():
        if place in known:
            names.update({a: place for a in others.split("|")})
    countries = {_fold(n): iso for n, iso in COUNTRY_ISO.items()}
    regions: List[str] = []
    for name in sorted(names, key=len, reverse=True):      # "sachsen anhalt" before "sachsen"
        if f" {name} " not in asked:
            continue
        asked = asked.replace(f" {name} ", "  ")
        if names[name] not in regions:
            regions.append(names[name])
    if regions:
        return regions[:3], []
    english = f" {_fold(english_view(question))} "
    return [], [iso for n, iso in countries.items() if f" {n} " in english][:3]


def _eur(n: float) -> str:
    return f"EUR {float(n):,.0f} ({float(n) / 1e9:,.2f} billion)" if n >= 1e9 else f"EUR {float(n):,.0f} ({float(n) / 1e6:,.1f} million)"


def money_block(question: str, rows: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
    rows = _rows() if rows is None else rows
    regions, countries = find_places(question, rows)
    if not regions and not countries:
        return None
    out = ["COHESION MONEY, 2021-2027: EU AMOUNTS PLANNED PER PROGRAMME (DG REGIO financial plan, eu_cohesion_finances).",
           "These are the only amounts to give for the places below. They are EU money, without national co-financing."]
    for place in regions:
        mine = [r for r in rows if place_of(r["cci_title"]) == place]
        if not mine:
            continue
        per: Dict[Tuple[str, str, str], float] = defaultdict(float)
        for r in mine:
            per[(r["cci_title"].replace("\xa0", " "), r["fund"], r["cci"])] += float(r["total"])
        out.append(f"\n{place.upper()} ({mine[0]['ms']}): {_eur(sum(per.values()))} in its own regional programmes:")
        out += [f"  - {title}: {_FUND[f]} {_eur(v)} {_COHESION_URL}{cci}"
                for (title, f, cci), v in sorted(per.items(), key=lambda x: -x[1])]
        out.append("  National programmes also spend in this region. The source does not split them by region, "
                   "so say that they come on top and that their regional share is not published here.")
    for iso in countries:
        mine = [r for r in rows if r["ms"] == iso]
        fund: Dict[str, float] = defaultdict(float)
        for r in mine:
            fund[r["fund"]] += float(r["total"])
        if not fund:
            continue
        name = next(n for n, i in COUNTRY_ISO.items() if i == iso)
        out.append(f"\n{name.upper()}: {_eur(sum(fund.values()))} in {len({r['cci'] for r in mine})} programmes "
                   "(cross-border Interreg programmes not included):")
        out += [f"  - {_FUND[f]}: {_eur(v)}" for f, v in sorted(fund.items(), key=lambda x: -x[1])]
    if len(out) == 2:
        return None
    last = max((str(r["status_date"])[:10] for r in rows if r.get("status_date")
                and (place_of(r["cci_title"]) in regions or r["ms"] in countries)), default="not given")
    out.append(f"\nLatest decision on these programmes: {last}. Source: https://cohesiondata.ec.europa.eu/ "
               "(Brubru API: /api/v2/funding/erdf, /esf, /cf, /jtf).")
    return "\n".join(out)


_EU_MONEY = re.compile(
    r"\b(?:eu|european)\s+(?:money|funds?|funding)\b|\b(?:fondos|dinero|ayudas)\s+(?:europe[oa]s?|de\s+la\s+ue)\b|"
    r"\b(?:fons|diners|ajuts)\s+(?:europeus?|de\s+la\s+ue)\b|\b(?:fonds|argent)\s+(?:europ[eé]ens?|de\s+l['’]ue)\b|"
    r"\bfondi\s+(?:europei|dell['’]ue)\b|\beuropese\s+(?:fondsen|subsidies?|middelen)\b|\beu[- ](?:geld|fondsen|middelen)\b",
    re.IGNORECASE)


def asks_for_regional_eu_money(question: str) -> bool:
    """"How much EU money does Sicily get?" names no fund. Only a REGION makes it a cohesion
    question: "EU funding in Spain" can be anything from research grants to farm payments."""
    return bool(question and _EU_MONEY.search(question) and find_places(question, _rows())[0])
