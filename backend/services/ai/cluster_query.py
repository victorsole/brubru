"""English view of a question, for the chat's specialised databases.

Each database block of `context_builder.py` (cohesion data, JRC datasets, trade defence,
infringements, open calls...) has an English detector and searches English text. Measured on
4 December 2026 with one natural question per language: 101 of 118 questions never reached
their database, five languages out of six almost always, English whenever the user wrote a
plural ("cohesion funds", "PDOs", "cartels"). The user then got an answer without the data.

`english_view(question)` rewrites ONLY what those blocks read:
  1. the name of the database topic in Spanish, Catalan, French, Italian or Dutch becomes the
     English words the detector knows ("fondos de cohesión" -> "cohesion fund");
  2. when the question is not in English, question words are dropped and common nouns and
     countries become English, because the block searches its first three words in English text.

The model never sees this text, only the rows it finds. An English question comes back
unchanged: steps 1 and 2 need a foreign phrase or a foreign question word to act.
"""
import re
from typing import List, Tuple

# (pattern, English words the detector in context_builder.py recognises)
_PHRASES: List[Tuple[str, str]] = [
    # cohesion
    (r"fondos? de cohesi[oó]n|fons de cohesi[oó]|fonds de coh[eé]sion|fond[oi] di coesione|cohesiefonds(?:en)?", "cohesion fund"),
    (r"pol[ií]tica de cohesi[oó]n?|politique de coh[eé]sion|politica di coesione|cohesiebeleid", "cohesion policy"),
    (r"fondos? estructurales|fons estructurals|fonds structurels|fond[oi] strutturali|structuurfondsen", "structural fund"),
    (r"\bfeder\b|\bfesr\b|\befro\b", "ERDF"),
    (r"\bfse\+|\besf\+", "ESF+"),
    (r"transici[oó]n? justa|transition juste|transizione giusta|rechtvaardige transitie", "just transition"),
    # JRC
    (r"centro com[uú]n de investigaci[oó]n|centre com[uú] de recerca|centre commun de recherche|"
     r"centro comune di ricerca|gemeenschappelijk centrum voor onderzoek", "Joint Research Centre"),
    (r"(?:datos|dades|donn[eé]es|jeux de donn[eé]es|dati|gegevens|datasets?|conjuntos de datos|conjunts de dades)"
     r"(?:\s+\w+){0,2}\s+(?:del|du|van het|van de|el|le|il|het|heeft het)\s+jrc", "JRC data"),
    (r"(?:informes?|rapports?|rapporti|rapporto|rapporten|estudios?|estudis?|[eé]tudes?|studi)\s+(?:del|du|van het)\s+jrc", "JRC report"),
    # geographical indications
    (r"denominaci[oó]n(?:es)? de origen(?: protegidas?)?|denominaci(?:ó|o|ons) d['’]origen(?: protegid(?:a|es))?|"
     r"appellations? d['’]origine(?: prot[eé]g[eé]es?)?|denominazion[ei] d['’]origine(?: protett[ae])?|"
     r"beschermde oorsprongsbenaming(?:en)?|\bd\.?o\.?p\.?\b|\baop\b", "PDO"),
    (r"indicaci[oó]n(?:es)? geogr[aá]ficas?(?: protegidas?)?|indicaci(?:ó|o|ons) geogr[aà]fi(?:ca|ques)(?: protegid(?:a|es))?|"
     r"indications? g[eé]ographiques?(?: prot[eé]g[eé]es?)?|indicazion[ei] geografic(?:a|he)(?: protett[ae])?|"
     r"(?:beschermde )?geografische aanduiding(?:en)?", "geographical indication"),
    # trade agreements
    (r"acuerdos? de libre comercio|acords? de lliure comer[cç]|accords? de libre[- ][eé]change|"
     r"accord[oi] di libero scambio|vrijhandels(?:akkoord(?:en)?|overeenkomst(?:en)?)", "free trade agreement"),
    (r"acuerdos? comercial(?:es)?|acords? comercials?|accords? commerci(?:al|aux)|accord[oi] commercial[ei]|handelsakkoord(?:en)?", "trade agreement"),
    # trade defence
    (r"(?:derechos?|drets?|droits?|dazi(?:o)?) anti[- ]?d[uú]mping|antidumping(?:rechten|heffing(?:en)?)|anti[- ]?d[uú]mping", "anti-dumping"),
    (r"medidas? de salvaguardia|mesur(?:a|es) de salvaguarda|mesures? de sauvegarde|misur[ae] di salvaguardia|vrijwaringsmaatregel(?:en)?", "safeguard measure"),
    # competition
    (r"ayudas? (?:de estado|estatales)|ajud(?:a|es) d['’]estat|aides? d['’][eé]tat|aiut[oi] di stato|staatssteun", "state aid"),
    (r"c[àá]rtel(?:es|s)?|carteles|cartell[oi]|kartel(?:s|len)?", "cartel"),
    (r"control de concentraciones|contr[oô]le des concentrations|controllo delle concentrazioni|concentratiecontrole", "merger control"),
    # CN codes
    (r"c[oó]digos? (?:nc|sa|taric)|codis? (?:nc|sa|taric)|codes? (?:nc|sh|taric)|codic[ei] (?:nc|sa|taric)|(?:gn|hs|taric)[- ]codes?", "CN code"),
    (r"nomenclatura combina(?:da|ta)|nomenclature combin[eé]e|gecombineerde nomenclatuur", "Combined Nomenclature"),
    # delegated and implementing acts
    (r"actos? delegados?|actes? delegats?|actes? d[eé]l[eé]gu[eé]s?|att[oi] delegat[oi]|gedelegeerde (?:handeling(?:en)?|verordening(?:en)?)", "delegated act"),
    (r"actos? de ejecuci[oó]n|actes? d['’]execuci[oó]|actes? d['’]ex[eé]cution|att[oi] di esecuzione|uitvoeringshandeling(?:en)?", "implementing act"),
    (r"comitolog[ií]a|comitologie\w*", "comitology"),
    # courts
    (r"jurisprud[eè]ncia|jurisprudence|giurisprudenza|rechtspraak|jurisprudentie", "case law"),
    (r"tribunal de just[ií]cia|cour de justice|corte di giustizia|hof van justitie", "Court of Justice"),
    # calls and grants
    (r"convocatorias?(?: de propuestas)?(?: abiertas?)?|convocat[oò]ri(?:a|es)(?: de propostes)?(?: obert(?:a|es))?|"
     r"appels? [aà] propositions?(?: ouverts?)?|band[oi](?: europe[oi])?(?: apert[oi])?|"
     r"open oproep(?:en)?|oproep(?:en)? tot het indienen van voorstellen", "open call"),
    (r"subvenci[oó]n(?:es)? (?:europeas?|de la ue)|subvenci(?:ó|ons) (?:europe(?:a|es)|de la ue)|"
     r"subventions? (?:europ[eé]ennes?|de l['’]ue)|sovvenzion[ei] (?:europe[ae]|dell['’]ue)|(?:eu|europese)[- ]subsidies?", "EU grant"),
    (r"proyectos? (?:europeos? )?de investigaci[oó]n|projectes? (?:europeus? )?de recerca|projets? (?:europ[eé]ens? )?de recherche|"
     r"progett[oi] (?:europe[oi] )?di ricerca|(?:europese )?onderzoeksproject(?:en)?|projets? horizon|proyectos? horizonte?|"
     r"projectes? horitz[oó]|progett[oi] (?:horizon|orizzonte)", "EU-funded research"),
    # infringements
    (r"procedimientos? (?:de|por) (?:infracci[oó]n|incumplimiento)|procediments? d['’]infracci[oó]|proc[eé]dures? d['’]infraction|"
     r"procedur[ae] (?:d['’]|di )infrazione|inbreukprocedures?", "infringement procedure"),
    # sanctions
    (r"lista de sancion(?:es|s)|llista de sancions|liste des sanctions|lista delle sanzioni|sanctielijst|(?:eu-)?sanctielijst", "sanctions list"),
    # Council and Commission documents
    (r"conclusiones del consejo|conclusions del consell|conclusions du conseil|conclusioni del consiglio|raadsconclusies|conclusies van de raad", "Council conclusion"),
    (r"documentos? de la comisi[oó]n|documents? de la comissi[oó]|documents? de la commission|document[oi] della commissione|commissiedocument(?:en)?", "Commission document"),
    # lobby meetings
    (r"lobb?ist(?:as?|es?|i|en|s)?\s+(?:se\s+han\s+reunido\s+con|s['’]han\s+reunit\s+amb|ont\s+rencontr[eé]|hanno\s+incontrato|ontmoetten)|"
     r"lobbyistes?\s+ont\s+rencontr[eé]|lobbyisten\s+ontmoetten", "lobbyists met"),
]
_PHRASES_RE = [(re.compile(r"(?<!\w)(?:" + p + r")(?!\w)", re.IGNORECASE), e) for p, e in _PHRASES]

# Words that show the question is not in English.
_MARKERS = set("""
qué cuál cuáles cuánto cuántos cuánta cuántas cómo cuándo dónde quién quiénes están está hay tiene tienen sobre
què quin quina quins quines quant quants quanta quantes quan com on qui hi ha té tenen són és
que sur quel quelle quels quelles quand comment où combien est sont pour avec dans ont
quale quali quanto quanti quante quando dove chi cosa sono è gli sugli sull sulla sulle dell della delle nella nelle negli
welke welk hoeveel wanneer hoe waar wie wat zijn voor het heeft lopen loopt
""".split()) - {"on", "com", "hi", "ha"}

# Dropped from a non-English question: they are never in the database.
_DROP = _MARKERS | set("""
de del la las los el lo un una unos unas y e o en al con por para se han ha he me mi es son que su sus ser
els les li i amb per a hem dels als ens aquest aquesta reunit reunido rebre rep recibe reben reciben financia financen
le les du des au aux et ou il elle ils existe existent y a t-il ont eu paie finance reçoit concernent concerne
il lo gli i un uno di da in con su tra fra ci nel nei allo alla agli alle dal dai dalla paga pagano proyectos projectes progetti projets projecten comité comitè comitato riguardano riguarda riceve ricevono finanzia incontrato hanno
de het een en van in op te bij zijn er over tegen krijgt krijgen betaalt betreft staat behandelt gaat mag tot
existe existen abierto abierta abiertos abiertas pendiente pendientes obert oberts oberta obertes pendents ouvert ouverts ouverte attente
apertos aperto aperti aperte attesa open staan ue eu ocupa ocupe traite aprobado aprobada aprobados aprobadas aprovat aprovats approvati approvate approvato goedgekeurd
dice dit zegt diu dicono decidió decidido décidé decise deciso beslist besliste financian finanzian financen finanziano finanzia
según segons selon secondo volgens a-t-il a-t-elle a-t-on wat wil moet
contra contre contro europeo europea europeos europeas europeu europees europese europei europee européen européenne européens
""".split())

_NOUNS = {}
for en, words in {
    "soil": "suelo suelos sòl sols suolo bodem sol", "erosion": "erosión erosió érosion erosione bodemerosie erosie",
    "fire": "incendio incendios incendi incendis incendie incendies bosbranden branden", "water": "agua aigua eau acqua water",
    "air": "aire air aria lucht", "forest": "bosque bosques bosc boscos forêt forêts foresta foreste bos bossen",
    "olive": "oliva olivas aceituna olives olijfolie olijf olive", "oil": "aceite oli huile olio olie",
    "wine": "vino vinos vi vins vin vino vini wijn wijnen", "cheese": "queso quesos formatge formatges fromage fromages formaggio formaggi kaas",
    "steel": "acero acer acier acciaio staal", "aluminium": "aluminio alumini alluminio", "housing": "vivienda viviendas habitatge habitatges logement logements alloggi alloggio casa huisvesting",
    "hydrogen": "hidrógeno hidrogen hydrogène idrogeno waterstof", "SME": "pyme pymes pime pimes pme pmi mkb kmo's kmo", "energy": "energía energia énergie energie",
    "health": "salud salut santé salute gezondheid", "transport": "transporte transport trasporto trasporti vervoer", "climate": "clima climat klimaat",
    "education": "educación educació éducation istruzione onderwijs", "digital": "digitale numérique digitaal", "agriculture": "agricultura agriculture agricoltura landbouw",
    "Spain": "españa espanya espagne spagna spanje", "France": "francia frança france francia frankrijk", "Italy": "italia itàlia italie italië",
    "Netherlands": "países holanda països pays-bas paesi-bassi nederland", "Germany": "alemania alemanya allemagne germania duitsland", "Belgium": "bélgica bèlgica belgique belgio belgië",
    "Portugal": "portogallo", "Poland": "polonia polònia pologne polen", "Greece": "grecia grècia grèce griekenland", "Hungary": "hungría hongria hongrie ungheria hongarije",
    "Ireland": "irlanda irlande ierland", "Austria": "àustria autriche oostenrijk", "Romania": "rumanía romania roumanie roemenië",
    "Spanish": "español española españoles españolas espanyol espanyola espanyols espanyoles espagnol espagnole espagnols espagnoles spagnolo spagnola spagnoli spagnole spaans spaanse",
    "French": "francés francesa franceses francesas francès francesos franceses français française françaises francese francesi frans franse",
    "Italian": "italiano italiana italianos italianas italià italiana italians italianes italien italienne italiens italiennes italiani italiane italiaans italiaanse",
    "Dutch": "neerlandés neerlandesa neerlandès néerlandais néerlandaise olandese olandesi nederlands nederlandse", "Portuguese": "portugués portuguesa portuguès portugais portugaise portoghese portoghesi portugees portugese",
    "Greek": "griego griega grec grega grecque greco greca grieks griekse", "German": "alemán alemana alemany allemand allemande tedesco tedesca duits duitse",
    "China": "china xina chine cina", "Chinese": "chino china chinos chinas xinès xinesa xinesos chinois chinoise cinese cinesi chinees chinese",
    "Chile": "xile chili cile", "Japan": "japón japó japon giappone", "India": "índia inde", "Asia": "àsia asie azië", "Turkey": "turquía turquia turquie turchia turkije",
    "Catalonia": "cataluña catalunya catalogne catalogna catalonië", "Sicily": "sicilia sicília sicile sicilië", "Wallonia": "valonia valònia wallonie vallonia wallonië",
    "commissioner": "comisario comisaria comissari comissària commissaire commissario commissaria commissaris",
}.items():
    for w in words.split():
        _NOUNS.setdefault(w, en)
_NOUNS["china"] = "China"  # a country in es; the feminine adjective is the same word

# Country names the infringement and geographical-indication blocks filter on.
COUNTRY_ISO = {
    "Austria": "AT", "Belgium": "BE", "Bulgaria": "BG", "Croatia": "HR", "Cyprus": "CY", "Czechia": "CZ",
    "Denmark": "DK", "Estonia": "EE", "Finland": "FI", "France": "FR", "Germany": "DE", "Greece": "EL",
    "Hungary": "HU", "Ireland": "IE", "Italy": "IT", "Latvia": "LV", "Lithuania": "LT", "Luxembourg": "LU",
    "Malta": "MT", "Netherlands": "NL", "Poland": "PL", "Portugal": "PT", "Romania": "RO", "Slovakia": "SK",
    "Slovenia": "SI", "Spain": "ES", "Sweden": "SE",
}

_TOKEN = re.compile(r"[^\s,;:!?¿¡()\"«»]+")
_ELISION = re.compile(r"(?<!\w)(?:dell|dall|all|sull|nell|quell|qu|[dlnsmtcj])['’](?=\w)", re.IGNORECASE)


_REFERENCE = re.compile(r"\b(?:COM|SWD|JOIN|SEC|C)\s*\(\d{4}\)\s*\d+(?:\s+final)?")


def english_view(question: str) -> str:
    """Return the question as the English detectors and searches should read it."""
    if not question:
        return question
    out = question
    found: List[str] = []

    def _mark(eng: str):
        def _sub(_m):
            found.append(eng)
            return f" \x00{len(found) - 1}\x00 "   # protected from the word pass below
        return _sub

    refs = 0
    for m in _REFERENCE.findall(question):      # "COM(2026) 546" must survive the word pass
        out = out.replace(m, _mark(m)(None), 1)
        refs += 1
    for rx, eng in _PHRASES_RE:
        out = rx.sub(_mark(eng), out)
    words = {w.lower().strip(".'’") for w in _TOKEN.findall(_ELISION.sub(" ", question))}
    if words & _MARKERS:
        kept = []
        for w in _TOKEN.findall(_ELISION.sub(" ", out)):
            bare = w.lower().strip(".'’")
            if w.startswith("\x00"):
                kept.append(w)
            elif bare and bare not in _DROP:
                kept.append(_NOUNS.get(bare, w.strip(".")))
        out = " ".join(kept)
    elif len(found) == refs:
        return question      # an English question is never altered
    out = re.sub("\x00(\\d+)\x00", lambda m: found[int(m.group(1))], out)
    return re.sub(r"\s+", " ", out).strip()


def sharpen_terms(clauses: List[str], params: dict) -> str:
    """Make a block's term search precise, in place, and return its ORDER BY prefix.

    * a term of three letters or fewer must start a word: "%SME%" matched "asseSSMEnt",
      so a question about small firms returned whatever was published last;
    * rows that match more of the terms come first ("soil erosion" returned the newest
      dataset that said either word, drought indicators, before the erosion ones).
    """
    for i, clause in enumerate(clauses):
        name = re.search(r":(\w+)", clause).group(1)
        term = str(params[name]).strip("%")
        if len(term) <= 3:
            clauses[i] = clause.replace(f"ILIKE :{name}", f"~* :{name}")
            params[name] = r"\y" + re.escape(term)
    if len(clauses) < 2:
        return ""
    return "(" + " + ".join(f"CASE WHEN {c} THEN 1 ELSE 0 END" for c in clauses) + ") DESC, "
