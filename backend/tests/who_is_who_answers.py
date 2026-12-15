"""A small directory in the shape of the seven answers of who_is_who_ingest.fetch_all (15 Dec 2026)."""
CB = "http://publications.europa.eu/resource/authority/corporate-body/"
ORG = "http://publications.europa.eu/resource/directory/organization/"
PERSON = "http://publications.europa.eu/resource/directory/person/"
MS = "http://publications.europa.eu/resource/directory/membership/"
TYPE = "http://publications.europa.eu/resource/authority/organization-type/"
ROLE = "http://publications.europa.eu/resource/authority/role-qualifier/"
SITE = "http://publications.europa.eu/resource/authority/site/"


def v(x):
    return {"value": x}


def unit(uri, parents="", mnem=None, inst=CB + "COM", types="", site=None):
    b = {"uri": v(uri), "parents": v(parents), "inst": v(inst), "types": v(types)}
    if mnem:
        b["mnem"] = v(mnem)
    if site:
        b["site"] = v(site)
    return b


def names(uri, **langs):
    return {"uri": v(uri), "labels": v("\n".join(f"{k}|{x}" for k, x in langs.items()))}


def post(ms, person, org, given, family, position=None, start="2023-02-16", role=None, description=None):
    b = {"ms": v(ms), "person": v(person), "org": v(org), "given": v(given), "family": v(family), "start": v(start),
         "hon": v("http://publications.europa.eu/resource/authority/honorific/MS")}
    if position:
        b["position"] = v(position)
    if role:
        b["role"] = v(role)
    if description:
        b["description"] = v(description)
    return b


def answers():
    """A DG with two units that share a name and no code (the old scheme merged them), one unit with no
    English name, one empty unit, and posts with and without contacts."""
    dg, u1, u2, u3, empty = CB + "COMP", ORG + "COMP/A1", ORG + "COMP/A2", ORG + "COMP/B", ORG + "COMP/C"
    return {
        "units": [unit(dg, CB + "COM", "COMP", types=TYPE + "DIR_GEN", site=SITE + "MADO"),
                  unit(u1, dg, types=TYPE + "UNIT"), unit(u2, dg + " " + ORG + "COPY/COMP", types=TYPE + "29"),
                  unit(u3, dg), unit(empty, dg, "COMP.C")],
        "names": [names(dg, en="Directorate-General for Competition", fr="DG Concurrence"),
                  names(u1, en="Finance"), names(u2, en="Finance"), names(u3, fr="Unité B", de="Referat B"),
                  names(empty, en="Unit C")],
        "posts": [post(MS + "1", PERSON + "COM_1", u1, "Ana", "ROSSI", "Head of Unit", role=ROLE + "LEAD",
                       description="Leads the unit"),
                  post(MS + "2", PERSON + "COM_2", u2, "Ben", "SMIT", "Head of Unit"),
                  post(MS + "3", PERSON + "COM_3", u3, "Chloé", "DUPONT"),
                  post(MS + "4", PERSON + "UNDEFINED_NRE529256", u3, ".", "..."),
                  post(MS + "5", PERSON + "COM_4", dg, "Dora", "NAGY", "Director-General", start="9999-12-31")],
        "unit_contacts": [{"uri": v(dg), "emails": v("mailto:comp-greffe@ec.europa.eu"), "phones": v("tel:+32-2-2991111"),
                           "homepages": v("https://competition-policy.ec.europa.eu")}],
        "post_contacts": [{"ms": v(MS + "1"), "emails": v("mailto:ana.rossi@ec.europa.eu"), "phones": v("tel:+32-229-12345"),
                           "site": v(SITE + "MADO"), "office": v("MADO 12/034")}],
        "sites": [{"site": v(SITE + "MADO"), "label": v("Madou"), "street": v("Place Madou 1"), "postcode": v("1210"),
                   "locality": v("Brussels"), "country": v("http://publications.europa.eu/resource/authority/country/BEL")}],
        "labels": [{"code": v(TYPE + "DIR_GEN"), "label": v("Directorate-General")},
                   {"code": v(TYPE + "UNIT"), "label": v("Unit")},
                   {"code": v(ROLE + "LEAD"), "label": v("Official (head of entity)")}],
    }
