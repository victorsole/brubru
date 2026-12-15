"""Who is Who ingest — the EU interinstitutional directory via the EU SPARQL endpoint.

The directory (op.europa.eu/web/who-is-who) is published as structured data through
the EU SPARQL endpoint (publications.europa.eu/webapi/rdf/sparql) — the same query
data.europa.eu exposes as the "EU Whoiswho" dataset. Seven queries return every
organisational unit (with parent, type, names, contacts) and every post held (with its
holder, start date, description, role and work contacts) across all EU institutions.
No PDF parsing, no WAF.

Feeds who_is_who_departments + who_is_who_officials (migrations 113, 234, 328).
"""

from __future__ import annotations

import hashlib
import html as _html
import logging
import re
from datetime import date as _date
from typing import Optional

logger = logging.getLogger(__name__)

SPARQL_ENDPOINT = "http://publications.europa.eu/webapi/rdf/sparql"
ORG_PAGE = "https://op.europa.eu/en/web/who-is-who/organization/-/organization/{code}"
DIRECTORY_URL = "https://op.europa.eu/en/web/who-is-who"
# Each official has a REAL page on EU Whoiswho, keyed by the tail of their person URI.
# Reported by GovClipping on 1 October 2026: "les urls a person_uri i a public_url porten
# a pagines web que no existeixen". Both were constructed and both 404:
#
#   public_url  was ORG_PAGE with the FULL DOTTED mnemonic ("EDPS.EDPB.LCE") -> 404.
#               Only the top-level code resolves ("EDPS" -> 200). Worse, 13,238 of the
#               18,377 officials have no mnemonic at all and were handed the bare
#               directory URL, which resolves but points at a search page, not at them.
#   person_uri  is publications.europa.eu/resource/directory/person/<id>, which 404s as a
#               page AND under Accept: application/rdf+xml. It is an internal SPARQL
#               identifier, not an address, so it must never be presented as a link.
#
# PERSON_PAGE was verified against 6 random officials before being adopted: 6/6 returned
# 200 and the page title named the person we store (EP_DPPE256815 -> "Mr Marjan SAREC",
# COM_000037D63D -> "Cristina RUEDA CATRY").
#
# That sample was not enough, and the claim that first stood here -- that every one of the
# 18,377 rows carries a person_uri, so every official can have a page of their own -- was
# wrong. 600 rows carry a person id of the form UNDEFINED_<something>: the directory's own
# placeholder for a record with no published page. All 6 sampled ids happened to be real
# ones, so the defect shipped. Those 600 are mostly agency staff (ENISA, EASA, CPVO, ACER,
# Frontex...) who exist in the SPARQL directory but have no Whoiswho page, and stripping
# the UNDEFINED_ prefix does not reveal one: both forms 404.
PERSON_PAGE = "https://op.europa.eu/en/web/who-is-who/person/-/person/{person_id}"

# The directory's placeholder for "this person has no published page".
NO_PERSON_PAGE_MARKER = "UNDEFINED"


def person_page_id(pid: str) -> str:
    """The id the Whoiswho PAGE uses, which is not always the SPARQL person id.

    Found by Victor on 2 Oct 2026, after 5,311 officials had been marked as having no
    page: the directory writes some ids differently in its page URLs.
      COR_COR_2038234  -> COR_2038234    (the institution prefix is doubled in SPARQL)
      EESC_EESC_2038818 -> EESC_2038818
      EIB_EIB-2955     -> EIB_EIB2955    (the hyphen is dropped)
    Each rule was verified on 4 random dead rows of its family, 12/12 returning 200,
    and on the three pages Victor found by name. Hex ids (COM, ERCEA, EACI, EEAS, REA)
    were tested with their leading zeros stripped and still 404: they keep their id.
    """
    fam, sep, rest = pid.partition("_")
    if not sep:
        return pid
    if rest.startswith(fam + "_"):
        rest = rest[len(fam) + 1:]
    if fam == "EIB" and rest.startswith("EIB-"):
        rest = "EIB" + rest[4:]
    return f"{fam}_{rest}"


def undefined_page_id(pid: str, institution_uri: Optional[str]) -> Optional[str]:
    """The page id for an UNDEFINED_ placeholder: the institution's code replaces the prefix.

    Found by Victor on 7 Oct 2026 (UNDEFINED_EMA_I1014 -> EMEA_EMA_I1014, UNDEFINED_NRE525717
    -> EUROFOUND_NRE525717) and verified on 25 random placeholders, 25/25 returning 200 with
    the person named in the page title. The 575 officials this covers had been served with
    no public_url since 2 Oct, when the placeholder was read as "no page exists".
    """
    code = (institution_uri or "").rstrip("/").rsplit("/", 1)[-1].strip()
    rest = pid.split("_", 1)[1] if "_" in pid else ""
    return f"{code}_{rest}" if code and rest else None


def _person_page(person_uri: Optional[str], mnemonic: Optional[str],
                 institution_uri: Optional[str] = None) -> Optional[str]:
    """The official's own Whoiswho page, or None when they do not have one.

    Returns None rather than a substitute. The organisation page was considered for the
    600 and rejected: it resolves for only 123 of them, and it is a page about a body,
    not about the person the row describes. Presenting it as that official's public_url
    is the same error as the 404 it would replace -- a link that does not lead to the
    thing it claims. A client can tell an empty field is empty; it cannot tell that a
    200 points at the wrong page.

    The dotted-mnemonic fallback below stays for departments, whose rows reach this with
    no person id at all. Never return a URL built from a dotted mnemonic ("EDPS.EDPB.LCE"):
    the organisation route rejects it, so it is a 404 dressed as a link.
    """
    if person_uri:
        pid = person_uri.rstrip("/").rsplit("/", 1)[-1].strip()
        if pid and NO_PERSON_PAGE_MARKER not in pid:
            return PERSON_PAGE.format(person_id=person_page_id(pid))
        if pid:
            # A placeholder id: the page lives under the institution's code instead.
            page_id = undefined_page_id(pid, institution_uri)
            return PERSON_PAGE.format(person_id=page_id) if page_id else None
    if mnemonic:
        return ORG_PAGE.format(code=mnemonic.split(".", 1)[0])
    return DIRECTORY_URL


# The directory's data, asked in seven queries (15 Dec 2026, migration 328). One query used to
# return only units that had a named person, keyed by code or English name: about 5,300 of the
# 10,107 units were never served, and units sharing a code (632 codes) or a name were merged.
# Each answer below was checked against an independent COUNT the day it was written:
# 10,107 units, 16,558 posts, 9,516 people, 9,100 units and 8,050 posts with contacts,
# 6,753 posts with an email, 7,048 with a phone.
PREFIXES = """PREFIX euvoc:<http://publications.europa.eu/ontology/euvoc#> PREFIX org:<http://www.w3.org/ns/org#>
PREFIX skos:<http://www.w3.org/2004/02/skos/core#> PREFIX vcard:<http://www.w3.org/2006/vcard/ns#>
PREFIX foaf:<http://xmlns.com/foaf/0.1/> PREFIX useC:<http://publications.europa.eu/resource/authority/use-context/>
PREFIX cb:<http://publications.europa.eu/resource/authority/corporate-body/>
"""
# The unit URI is projected as text: grouped by ?org with a property path in an OPTIONAL, the endpoint
# returns the same blank node for every group. The post query keeps its grouped variables plain: projected
# as text there, the endpoint answers 400 (both 15 Dec 2026).
UNITS_QUERY = PREFIXES + """SELECT (SAMPLE(STR(?org)) AS ?uri) (GROUP_CONCAT(DISTINCT STR(?par); separator=" ") AS ?parents)
(SAMPLE(STR(?mn)) AS ?mnem) (SAMPLE(STR(?cbi)) AS ?inst) (GROUP_CONCAT(DISTINCT STR(?ty); separator=" ") AS ?types)
(SAMPLE(STR(?site)) AS ?site) WHERE {
?org org:subOrganizationOf+ cb:EURUN .
OPTIONAL { ?org org:subOrganizationOf ?par }
OPTIONAL { ?org org:identifier ?mn FILTER(datatype(?mn)=useC:MNEMONIC) }
OPTIONAL { ?org org:identifier ?cbi FILTER(datatype(?cbi)=useC:WHOISWHO-institution-uri) }
OPTIONAL { ?org org:classification ?ty }
OPTIONAL { ?org euvoc:contactPoint/org:hasSite ?site }
} GROUP BY ?org"""
NAMES_QUERY = PREFIXES + """SELECT (SAMPLE(STR(?org)) AS ?uri) (GROUP_CONCAT(CONCAT(LANG(?l), "|", STR(?l)); separator="\\n") AS ?labels)
WHERE { ?org org:subOrganizationOf+ cb:EURUN . ?org skos:prefLabel ?l } GROUP BY ?org"""
QUERY = PREFIXES + """SELECT ?ms ?person ?org (SAMPLE(?gN) AS ?given)
(SAMPLE(?fN) AS ?family) (SAMPLE(STR(?hon)) AS ?hon) (SAMPLE(STR(?pos)) AS ?position) (SAMPLE(STR(?sd)) AS ?start)
(SAMPLE(STR(?def)) AS ?description) (SAMPLE(STR(?rq)) AS ?role) (SAMPLE(STR(?ps)) AS ?pstatus) WHERE {
?org org:subOrganizationOf+ cb:EURUN . ?ms org:organization ?org . ?person org:hasMembership ?ms .
?person foaf:familyName ?fN ; foaf:givenName ?gN .
OPTIONAL { ?person vcard:hasHonorificPrefix ?hon }
OPTIONAL { ?ms euvoc:positionComplement ?pos FILTER(LANGMATCHES(LANG(?pos),"en")) }
OPTIONAL { ?ms euvoc:startDate ?sd } OPTIONAL { ?ms skos:definition ?def FILTER(LANGMATCHES(LANG(?def),"en")) }
OPTIONAL { ?ms euvoc:roleQualification ?rq } OPTIONAL { ?ms euvoc:positionStatus ?ps }
} GROUP BY ?ms ?person ?org"""
UNIT_CONTACTS_QUERY = PREFIXES + """SELECT (SAMPLE(STR(?org)) AS ?uri) (GROUP_CONCAT(DISTINCT STR(?em); separator=" ") AS ?emails)
(GROUP_CONCAT(DISTINCT STR(?tel); separator=" ") AS ?phones) (GROUP_CONCAT(DISTINCT STR(?hp); separator=" ") AS ?homepages)
(SAMPLE(STR(?st)) AS ?street) (SAMPLE(STR(?pc)) AS ?postcode) (SAMPLE(STR(?loc)) AS ?locality) (SAMPLE(STR(?cc)) AS ?country) WHERE {
?org org:subOrganizationOf+ cb:EURUN .
{ ?org euvoc:contactPoint ?cp . OPTIONAL { ?cp vcard:hasEmail ?em } OPTIONAL { ?cp vcard:hasTelephone/vcard:hasValue ?tel }
  OPTIONAL { ?cp foaf:homepage ?hp } OPTIONAL { ?cp vcard:street-address ?st } OPTIONAL { ?cp vcard:postal-code ?pc }
  OPTIONAL { ?cp vcard:locality ?loc } OPTIONAL { ?cp euvoc:countryCode ?cc } }
UNION { ?org foaf:homepage ?hp } UNION { ?org vcard:hasEmail ?em } UNION { ?org vcard:hasTelephone/vcard:hasValue ?tel }
} GROUP BY ?org"""
POST_CONTACTS_QUERY = PREFIXES + """SELECT (SAMPLE(STR(?MS)) AS ?ms) (GROUP_CONCAT(DISTINCT STR(?em); separator=" ") AS ?emails)
(GROUP_CONCAT(DISTINCT STR(?tel); separator=" ") AS ?phones) (GROUP_CONCAT(DISTINCT STR(?hp); separator=" ") AS ?homepages)
(SAMPLE(STR(?site)) AS ?site) (SAMPLE(STR(?office)) AS ?office) (SAMPLE(STR(?st)) AS ?street) (SAMPLE(STR(?pc)) AS ?postcode)
(SAMPLE(STR(?loc)) AS ?locality) (SAMPLE(STR(?cc)) AS ?country) WHERE {
?org org:subOrganizationOf+ cb:EURUN . ?MS org:organization ?org . ?MS euvoc:contactPoint ?cp .
OPTIONAL { ?cp vcard:hasEmail ?em } OPTIONAL { ?cp vcard:hasTelephone/vcard:hasValue ?tel } OPTIONAL { ?cp foaf:homepage ?hp }
OPTIONAL { ?cp vcard:hasAddress ?a . OPTIONAL { ?a org:hasSite ?site } OPTIONAL { ?a euvoc:officeAddress ?office }
  OPTIONAL { ?a vcard:street-address ?st } OPTIONAL { ?a vcard:postal-code ?pc } OPTIONAL { ?a vcard:locality ?loc }
  OPTIONAL { ?a euvoc:countryCode ?cc } }
} GROUP BY ?MS"""
SITES_QUERY = PREFIXES + """SELECT (SAMPLE(STR(?s)) AS ?site) (SAMPLE(STR(?l)) AS ?label) (SAMPLE(STR(?st)) AS ?street)
(SAMPLE(STR(?pc)) AS ?postcode) (SAMPLE(STR(?loc)) AS ?locality) (SAMPLE(STR(?cc)) AS ?country) WHERE {
?s a euvoc:Site . OPTIONAL { ?s skos:prefLabel ?l } OPTIONAL { ?s euvoc:countryCode ?cc }
OPTIONAL { ?s vcard:hasAddress ?a . OPTIONAL { ?a vcard:street-address ?st } OPTIONAL { ?a vcard:postal-code ?pc }
  OPTIONAL { ?a vcard:locality ?loc } }
} GROUP BY ?s"""
LABELS_QUERY = PREFIXES + """SELECT DISTINCT (STR(?c) AS ?code) (STR(?l) AS ?label) WHERE {
{ ?org org:subOrganizationOf+ cb:EURUN . ?org org:classification ?c }
UNION { ?org org:subOrganizationOf+ cb:EURUN . ?MS org:organization ?org . ?MS euvoc:roleQualification ?c }
UNION { ?org org:subOrganizationOf+ cb:EURUN . ?MS org:organization ?org . ?MS euvoc:positionStatus ?c }
?c skos:prefLabel ?l FILTER(LANGMATCHES(LANG(?l),"en")) }"""

# Each answer must be at least this large, or the run stops: a short answer read as complete would
# mark thousands of units and posts as gone, or blank their contacts. About 80% of 15 Dec's counts.
MIN_ROWS = {"units": 8000, "names": 8000, "posts": 13000, "unit_contacts": 7000, "post_contacts": 6000,
            "sites": 300, "labels": 20}

_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; BrubruBot/1.0)",
            "Accept": "application/sparql-results+json"}


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:120]


def _v(b: dict, k: str) -> Optional[str]:
    val = (b.get(k) or {}).get("value")
    return val.strip() if isinstance(val, str) and val.strip() else None


FETCH_ATTEMPTS = 3
FETCH_PAUSE_SECONDS = 20


def fetch_rows(timeout: int = 180, pause: float = FETCH_PAUSE_SECONDS, query: Optional[str] = None) -> list:
    """The directory's rows. The endpoint answers 502 for a moment several times an hour (2 of 7
    small queries on 4 Dec 2026) and the whole query sometimes passes 180 s: one such answer
    used to be the night's run. Asked up to FETCH_ATTEMPTS times; a timeout is asked again once
    only, so the job stays inside the cron's 900 s. The last error is raised, the last refusal
    returns []."""
    import time

    import httpx
    timeouts = 0
    with httpx.Client(timeout=timeout, headers=_HEADERS, follow_redirects=True) as c:
        for attempt in range(1, FETCH_ATTEMPTS + 1):
            try:
                r = c.get(SPARQL_ENDPOINT, params={"query": query or QUERY, "format": "application/sparql-results+json"})
            except httpx.TimeoutException:
                timeouts += 1
                logger.warning("[who-is-who] SPARQL timed out after %ss (attempt %d)", timeout, attempt)
                if timeouts > 1 or attempt == FETCH_ATTEMPTS:
                    raise
                continue
            if r.status_code == 200:
                return r.json().get("results", {}).get("bindings", [])
            logger.warning("[who-is-who] SPARQL HTTP %s (attempt %d)", r.status_code, attempt)
            if attempt < FETCH_ATTEMPTS:
                time.sleep(pause)
    return []


# The directory gives the honorific as an authority URI (.../honorific/MR). Stored raw
# until 22 Sep 2026, it opened 15,611 of 15,732 official bodies with a URL.
_HONORIFICS = {"MR": "Mr", "MS": "Ms", "MRS": "Mrs", "DR": "Dr", "PROF": "Prof."}


def _honorific(value):
    if not value:
        return value
    code = str(value).rstrip("/").rsplit("/", 1)[-1].upper()
    return _HONORIFICS.get(code, code.title())


def _tail(uri: Optional[str]) -> Optional[str]:
    return uri.rstrip("/").rsplit("/", 1)[-1] if uri else None


def _list(value: Optional[str], prefix: str = "") -> list:
    """A GROUP_CONCAT answer as a sorted list, the scheme (mailto:, tel:) taken off."""
    out = []
    for x in (value or "").split():
        x = x.strip()
        if prefix and x.lower().startswith(prefix):
            x = x[len(prefix):]
        if x and x not in out:
            out.append(x)
    return out


def _address(b: dict, sites: dict) -> Optional[str]:
    """One line: office, building, street, postcode and town, country code. A post's address often names
    only its building (a site), whose street address is the site's."""
    site = sites.get(_v(b, "site") or "") or {}
    street = _v(b, "street") or site.get("street")
    town = " ".join(x for x in ((_v(b, "postcode") or site.get("postcode")), (_v(b, "locality") or site.get("locality"))) if x)
    country = _tail(_v(b, "country") or site.get("country"))
    parts = [_v(b, "office"), site.get("label"), street, town or None, country]
    line = ", ".join(p for p in parts if p)
    return line or None


def _contact(b: Optional[dict], sites: dict) -> Optional[dict]:
    """{emails, phones, address, homepages}, empty parts left out; None when there is nothing."""
    if not b:
        return None
    c = {"emails": _list(_v(b, "emails"), "mailto:"), "phones": _list(_v(b, "phones"), "tel:"),
         "address": _address(b, sites), "homepages": _list(_v(b, "homepages"))}
    c = {k: v for k, v in c.items() if v}
    return c or None


def _names(labels: Optional[str]) -> dict:
    out = {}
    for line in (labels or "").split("\n"):
        lang, sep, label = line.partition("|")
        if sep and label.strip():
            out.setdefault(lang.strip().lower()[:2] or "und", label.strip())
    return dict(sorted(out.items()))


def _name_of(names: dict) -> Optional[str]:
    """The unit's name: English, else French, else German, else any. 49 people sat only in units with
    no English name and were left out (15 Dec 2026)."""
    for lang in ("en", "fr", "de"):
        if names.get(lang):
            return names[lang]
    return next(iter(names.values()), None)


def _parent(parents: Optional[str], units: set) -> Optional[str]:
    """One parent. 147 units name two, mostly an EU delegation under both the authority entry of the
    delegations and a directory copy of it: an EU unit first, the authority entry before a copy."""
    cands = [p for p in (parents or "").split() if p]
    inside = [p for p in cands if p in units] or cands
    inside.sort(key=lambda p: ("/authority/" not in p, p))
    return inside[0] if inside else None


def legacy_key(mnemonic: Optional[str], name: Optional[str]) -> str:
    """How a unit was keyed before 15 Dec 2026: its code, else its English name made a slug."""
    return mnemonic or _slug(name or "")


def new_key(uri: str) -> str:
    """The key of a unit that owns no row of the old scheme: its URI's path after the scheme's root."""
    for root in ("/directory/organization/", "/authority/corporate-body/"):
        if root in uri:
            return "uri:" + uri.split(root, 1)[1]
    return "uri:" + uri


def assign_keys(units: dict, existing: list) -> dict:
    """{unit uri: dept_key}. `existing` = (dept_key, org_uri, name) of the stored rows. A row already
    holding a unit's URI keeps it. A row of the old scheme (no URI yet) is claimed by ONE unit whose old
    key it is: the one with its name, else the one with most posts, else the first URI; every other unit
    gets a key of its own from its URI. Existing ids are so kept wherever a unit owns its row."""
    keys = {}
    by_uri = {u: k for k, u, _ in existing if u}
    for uri in units:
        if uri in by_uri:
            keys[uri] = by_uri[uri]
    unclaimed = {k: n for k, u, n in existing if not u}
    wanting: dict = {}
    for uri, d in units.items():
        if uri not in keys:
            lk = legacy_key(d.get("mnemonic"), d.get("names", {}).get("en"))
            if lk in unclaimed:
                wanting.setdefault(lk, []).append(uri)
    for lk, uris in wanting.items():
        name = unclaimed[lk]
        uris.sort(key=lambda u: (units[u]["name"] != name, -units[u].get("posts", 0), u))
        keys[uris[0]] = lk
    taken = set(keys.values())
    for uri in units:
        if uri not in keys:
            k = new_key(uri)
            keys[uri] = k if k not in taken else f"{k}#{hashlib.md5(uri.encode()).hexdigest()[:8]}"
            taken.add(keys[uri])
    return keys


def official_key(person: Optional[str], name: str, dept_key: str, position: Optional[str]) -> str:
    """Unchanged since migration 113 (an official's id must not move): person + unit + position."""
    return hashlib.md5(f"{person or name}|{dept_key}|{position or ''}".encode()).hexdigest()


def fetch_all(pause: float = 3.0) -> dict:
    """Every answer, asked one after the other with a pause between (the endpoint stops answering a quick
    burst, 14 Dec 2026). Raises when an answer is shorter than MIN_ROWS: never build from a partial one."""
    import time
    out = {}
    for name, q in (("units", UNITS_QUERY), ("names", NAMES_QUERY), ("posts", QUERY),
                    ("unit_contacts", UNIT_CONTACTS_QUERY), ("post_contacts", POST_CONTACTS_QUERY),
                    ("sites", SITES_QUERY), ("labels", LABELS_QUERY)):
        rows = fetch_rows(query=q)
        logger.info("[who-is-who] %s: %d rows", name, len(rows))
        if len(rows) < MIN_ROWS[name]:
            raise RuntimeError(f"the directory answered {len(rows)} {name} (fewer than {MIN_ROWS[name]}): "
                               f"a partial answer, nothing written")
        out[name] = rows
        time.sleep(pause)
    return out


def build(existing: Optional[list] = None, answers: Optional[dict] = None) -> tuple:
    """Return (departments[], officials[]) ready to upsert. `existing` = (dept_key, org_uri, name) of the
    stored departments, so that a unit keeps the row (and id) it owns."""
    a = answers or fetch_all()
    labels = {_v(b, "code"): _v(b, "label") for b in a["labels"]}
    sites = {_v(b, "site"): {k: _v(b, k) for k in ("label", "street", "postcode", "locality", "country")}
             for b in a["sites"]}
    names = {_v(b, "uri"): _names(_v(b, "labels")) for b in a["names"]}
    unit_contacts = {_v(b, "uri"): b for b in a["unit_contacts"]}
    post_contacts = {_v(b, "ms"): b for b in a["post_contacts"]}

    units: dict = {}
    for b in a["units"]:
        uri = _v(b, "uri")
        if not uri:
            continue
        n = names.get(uri) or {}
        types = sorted(_list(_v(b, "types")))
        units[uri] = {"org_uri": uri, "mnemonic": _v(b, "mnem"), "institution_uri": _v(b, "inst"), "names": n,
                      "name": _name_of(n), "unit_type_code": _tail(types[0]) if types else None,
                      "unit_type": labels.get(types[0]) if types else None, "_parents": _v(b, "parents"),
                      "_site": _v(b, "site"), "posts": 0}
    for uri, d in units.items():
        d["parent_uri"] = _parent(d.pop("_parents"), set(units))
        site = d.pop("_site")
        c = _contact(unit_contacts.get(uri), sites) or {}
        if site and "address" not in c:
            addr = _address({"site": {"value": site}}, sites)
            if addr:
                c["address"] = addr
        d["contact"] = c or None

    posts = []
    for b in a["posts"]:
        given, family = _v(b, "given"), _v(b, "family")
        name = " ".join(x for x in (given, family) if x)
        # The directory holds one unnamed post as a person, given name "." and family name "..." (ECHA,
        # UNDEFINED_NRE529256, 2 Nov 2026). It is nobody, and it stood first on the default page (O142).
        if not name or not re.search(r"[^\W\d_]", name):
            continue
        org = _v(b, "org")
        if org not in units or not units[org]["name"]:
            continue
        units[org]["posts"] += 1
        posts.append((b, name, org))

    keys = assign_keys(units, existing or [])
    dept_rows = []
    for uri, d in units.items():
        d["dept_key"] = keys[uri]
        mnem = d["mnemonic"]
        d["public_url"] = ORG_PAGE.format(code=mnem.split(".", 1)[0]) if mnem else DIRECTORY_URL

    officials, off_keys, collided = [], set(), 0
    for b, name, org in posts:
        u = units[org]
        person, position = _v(b, "person"), _v(b, "position")
        okey = official_key(person, name, u["dept_key"], position)
        if okey in off_keys:
            collided += 1
            continue
        off_keys.add(okey)
        start = _v(b, "start")
        try:
            start_date = _date.fromisoformat(start[:10]) if start and not start.startswith("9999") else None
        except ValueError:
            start_date = None
        officials.append({
            "official_key": okey, "name": name, "honorific": _honorific(_v(b, "hon")), "position": position,
            "department": u["name"], "mnemonic": u["mnemonic"], "institution_uri": u["institution_uri"],
            "person_uri": person, "public_url": _person_page(person, u["mnemonic"], u["institution_uri"]),
            "membership_uri": _v(b, "ms"), "org_uri": org,
            "start_date": start_date,
            "description": _v(b, "description"), "role": labels.get(_v(b, "role")),
            "position_status": labels.get(_v(b, "pstatus")),
            "contact": _contact(post_contacts.get(_v(b, "ms")), sites),
        })
    if collided:
        logger.info("[who-is-who] %d posts share person + unit + position with another and are one record", collided)

    count = {}
    for o in officials:
        count[o["org_uri"]] = count.get(o["org_uri"], 0) + 1
    by_uri = {d["org_uri"]: d for d in units.values()}
    for d in units.values():
        d["official_count"] = count.get(d["org_uri"], 0)
        d.pop("posts", None)
        parent = by_uri.get(d["parent_uri"]) if d["parent_uri"] else None
        d["_parent_name"] = parent["name"] if parent else None
        d["body_txt"], d["body_html"] = _dept_body(d)
        d.pop("_parent_name")
        if d["name"]:
            dept_rows.append(d)
    for o in officials:
        o["body_txt"], o["body_html"] = _official_body(o)

    logger.info("[who-is-who] %d departments + %d officials", len(dept_rows), len(officials))
    return dept_rows, officials


def _contact_lines(c: Optional[dict]) -> list:
    if not c:
        return []
    out = []
    for key, label in (("emails", "Email"), ("phones", "Phone"), ("address", "Address"), ("homepages", "Web")):
        v = c.get(key)
        if v:
            out.append((label, ", ".join(v) if isinstance(v, list) else v))
    return out


def _dept_body(d: dict) -> tuple:
    meta = [("Code", d.get("mnemonic")), ("Type", d.get("unit_type")), ("Part of", d.get("_parent_name")),
            ("Officials listed", str(d["official_count"]))] + _contact_lines(d.get("contact"))
    meta = [(k, v) for k, v in meta if v]
    txt = "\n".join([d["name"]] + [f"{k}: {v}" for k, v in meta]
                    + ["Part of the EU interinstitutional directory (Who is Who)."])
    li = "".join(f"<li><strong>{k}:</strong> {_html.escape(str(v))}</li>" for k, v in meta)
    html = (f"<article><h2>{_html.escape(d['name'])}</h2><ul>{li}</ul>"
            + f'<p><a href="{_html.escape(d["public_url"])}">View on EU Who is Who</a></p></article>')
    return txt, html


def _official_body(o: dict) -> tuple:
    disp = f"{o['honorific']} {o['name']}".strip() if o.get("honorific") else o["name"]
    meta = [("Position", o.get("position")), ("Department", o.get("department")), ("Code", o.get("mnemonic")),
            ("Role", o.get("role")), ("Status", o.get("position_status")), ("Since", o.get("start_date")),
            ("Responsibilities", o.get("description"))] + _contact_lines(o.get("contact"))
    meta = [(k, v) for k, v in meta if v]
    txt = "\n".join([disp] + [f"{k}: {v}" for k, v in meta]
                    + ["Source: EU interinstitutional directory (Who is Who)."])
    li = "".join(f"<li><strong>{k}:</strong> {_html.escape(str(v))}</li>" for k, v in meta)
    # An official with no page has public_url None; escaping None raised and failed the
    # whole daily sync on 2 Oct 2026. No page, no link.
    link = (f'<p><a href="{_html.escape(o["public_url"])}">View on EU Who is Who</a></p>'
            if o.get("public_url") else "")
    html = f"<article><h2>{_html.escape(disp)}</h2><ul>{li}</ul>{link}</article>"
    return txt, html
