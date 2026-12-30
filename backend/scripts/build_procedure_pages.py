#!/usr/bin/env python3
"""One public page per EU legislative procedure: /procedures/2026-0068-cod/.

People search a law by its bare name or its number. The page answers with what the procedure is, whether it is
law, who decides, what has happened and what comes next. Facts come from the European Parliament's Legislative
Observatory (OEIL), read when the page is built; the plain-language part comes from data/procedure_pages/notes.json.
A value OEIL does not give is left out, never guessed.

    python3.12 scripts/build_procedure_pages.py --out DIR --refs "2026/0068(COD)" ...   [--cache DIR]
"""
import argparse
import datetime as dt
import html
import json
import pathlib
import re
import sys
import time

import httpx
from bs4 import BeautifulSoup

BACKEND = pathlib.Path(__file__).resolve().parents[1]
NOTES = BACKEND / "data" / "procedure_pages" / "notes.json"
SITE = "https://brubru.beresol.eu"
OEIL = "https://oeil.europarl.europa.eu"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Brubru-OEIL-scraper/1.0"
E = html.escape

GROUPS = {"EPP": "European People's Party", "S&D": "Socialists and Democrats", "PfE": "Patriots for Europe",
          "ECR": "European Conservatives and Reformists", "Renew": "Renew Europe", "Greens/EFA": "Greens / European Free Alliance",
          "The Left": "The Left", "ESN": "Europe of Sovereign Nations", "NI": "Non-attached members"}
# The Observatory's event names, in words a reader without Brussels jargon understands. Unknown names are shown as they are.
PLAIN = {
    "Legislative proposal published": "The Commission published the proposal",
    "Committee referral announced in Parliament, 1st reading": "Parliament sent the file to its committees",
    "Vote in committee, 1st reading": "The committee voted",
    "Committee report tabled for plenary, 1st reading": "The committee's report was tabled for plenary",
    "Committee decision to open interinstitutional negotiations with report adopted in committee": "The committee decided to negotiate with the Council",
    "Committee decision to enter into interinstitutional negotiations announced in plenary (Rule 72)": "The decision to negotiate was announced in plenary",
    "Committee decision to enter into interinstitutional negotiations confirmed by plenary (Rule 72 - vote)": "Plenary voted in favour of negotiating with the Council",
    "Committee decision to enter into interinstitutional negotiations rejected by plenary (Rule 72); file to be put on the agenda of the following part-session": "Plenary rejected the committee's mandate to negotiate",
    "Results of vote in Parliament": "Parliament published the results of the vote",
    "Decision by Parliament, 1st reading": "Parliament voted in plenary, first reading",
    "Matter referred back to the committee responsible for interinstitutional negotiations": "The file went back to the committee for negotiations with the Council",
    "Approval in committee of the text agreed at 1st reading interinstitutional negotiations": "The committee approved the text agreed with the Council",
    "Act adopted by Council after Parliament's 1st reading": "The Council adopted the act",
    "Final act signed": "The act was signed",
    "Final act published in Official Journal": "The act was published in the Official Journal",
    "Initial legislative proposal published": "The Commission published its first proposal",
    "Modified legislative proposal published": "The Commission published a changed proposal",
    "Debate in Parliament": "Parliament debated the file in plenary",
    "Debate in Council": "Ministers debated the file in the Council",
    "Decision by Parliament": "Parliament took a decision in plenary",
    "Referral to associated committees announced in Parliament": "Parliament brought in associated committees",
    "Referral to joint committee announced in Parliament": "Parliament gave the file to joint committees",
    "Interinstitutional negotiation to reach an agreement (trilogue)": "Parliament, the Council and the Commission negotiated (trilogue)",
    "Committee decision to enter into interinstitutional negotiations confirmed by plenary (Rule 72)": "Plenary confirmed the mandate to negotiate with the Council",
    "Committee decision to enter into interinstitutional negotiations announced in plenary (Rule 73)": "The decision to negotiate was announced in plenary",
    "Committee decision to open interinstitutional negotiations after 1st reading in Parliament": "The committee decided to negotiate with the Council after the first reading",
    "Approval in committee of the text agreed at early 2nd reading interinstitutional negotiations": "The committee approved the text agreed with the Council",
    "Council position published": "The Council published its position",
    "Resolution/conclusions adopted by Council": "The Council adopted conclusions",
    "Committee referral announced in Parliament, 2nd reading": "Parliament sent the Council's position to its committee, second reading",
    "Vote in committee, 2nd reading": "The committee voted, second reading",
    "Committee recommendation tabled for plenary, 2nd reading": "The committee's recommendation was tabled for plenary, second reading",
    "Decision by Parliament, 2nd reading": "Parliament voted in plenary, second reading",
    "Act approved by Council, 2nd reading": "The Council approved the act, second reading",
    "Resumption of business from the previous parliamentary term": "The newly elected Parliament took the file up again",
    "Urgent procedure requested by a political group": "A political group asked for the urgent procedure",
    "End of procedure in Parliament": "Parliament's work on the file ended",
    "Deadline for tabling amendments in committee": "Deadline for members to table amendments in committee",
}
STEPS = ["Proposal", "Committee vote", "Parliament's negotiating position", "Agreement with the Council", "Law published"]
# Consultation (CNS): the Council decides alone, Parliament only gives an opinion.
STEPS_CNS = ["Proposal", "Committee vote", "Parliament's opinion", "Council decision", "Law published"]


def slug(ref: str) -> str:
    m = re.fullmatch(r"(\d{4})/(\d{4}[A-Z]?)\((\w+)\)", ref)
    return f"{m[1]}-{m[2]}-{m[3]}".lower()


def day(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return f"{d.day} {d:%B %Y}"


def iso(d: str):
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", d.strip())
    return f"{m[3]}-{m[2]}-{m[1]}" if m else None


def natural(name: str) -> str:
    """"CAVAZZINI Anna" -> "Anna CAVAZZINI", the form Parliament itself uses."""
    words = name.split()
    n = 0
    while n < len(words) and words[n] == words[n].upper():
        n += 1
    return " ".join(words[n:] + words[:n])


def the(name: str, start: bool = False) -> str:
    if name.startswith(("EU Inc", "Omnibus", "Chips Act")):
        return name
    return ("The " if start else "the ") + name


def person(a) -> dict:
    m = re.fullmatch(r"(.+?)\s*\(([^()]+)\)", a.get_text(" ", strip=True))
    return {"name": natural(m[1] if m else a.get_text(" ", strip=True)), "group": m[2] if m else "", "url": a["href"]}


class Incomplete(ValueError):
    """The Observatory sent half a page: worth asking again."""


def celex_of(typ: str, num: str) -> str:
    """"No 726/2004" and "2309/93" are number/year. Without "No" the Observatory writes the year first, for old laws too: "2006/1901"."""
    a, b = num.removeprefix("No ").split("/")
    first_is_year = typ == "Directive" or (not num.startswith("No ") and len(a) == 4 and 1950 <= int(a) <= 2035)
    year, n = (a, b) if first_is_year else (b, a)
    year = year if len(year) == 4 else f"19{year}"
    return f'3{year}{ {"Regulation": "R", "Directive": "L", "Decision": "D"}[typ] }{int(n):04d}'


def read(ref: str, page: str) -> dict:
    """The facts of one Observatory page. Raises when the page is not this procedure."""
    s = BeautifulSoup(page, "html.parser")
    if ref not in (s.title.get_text() if s.title else ""):
        raise ValueError(f"{ref}: the page read is not this procedure")
    out = {"ref": ref, "committees": [], "shadows": [], "events": [], "forecasts": [], "acts": [], "docs": [], "parliaments": []}
    out["title"] = next(h.get_text(" ", strip=True) for h in s.find_all(["h1", "h2"]) if h.get_text(strip=True) and "Legislative Observatory" not in h.get_text())
    basic = re.sub(r"\s*\n\s*", "\n", s.find(id="section1").get_text("\n", strip=True))
    out["status"] = basic.split("\nStatus\n")[1].split("\n")[0].strip()
    out["instrument"] = next((x for x in basic.split("\n") if x in ("Regulation", "Directive", "Decision")), "")
    out["subjects"] = [m for m in re.findall(r"^\d[\d.]*\s+(.+)$", basic, re.M)]
    out["acts"] = [(a, b, c) for a, b, c in re.findall(r"^(Amending|Repealing)\s+(Regulation|Directive|Decision)\s+(?:\((?:EU|EC|EEC|Euratom)(?:, Euratom)?\) )?((?:No )?\d+/\d+)(?:/\w+)?(?:, .+)?$", basic, re.M)]
    # Laws of the EU only: the Observatory also lists Treaties, protocols and agreements here, which we name nowhere.
    listed = len(re.findall(r"^(?:Amending|Repealing)\s+(?:Council |Framework )?(?:Regulation|Directive|Decision)\b", basic, re.M))
    if listed != len(out["acts"]):
        raise ValueError(f"{ref}: the Observatory lists {listed} laws, {len(out['acts'])} were read")
    key = s.find(id="section2")
    for table in key.find_all("table"):
        head = table.find("th").get_text(" ", strip=True)
        if head.startswith("Former"):      # the committees of an earlier parliamentary term
            continue
        role = "lead" if "responsible" in head else "opinion" if "opinion" in head else "budget" if "budgetary" in head else None
        if not role:
            if "Commission DG" in head:
                cells = [c.get_text(" ", strip=True) for c in table.find("tbody").find("tr").find_all(["th", "td"])]
                out["dg"], out["commissioner"] = cells[0], cells[1] if len(cells) > 1 else ""
            continue
        for tr in table.find("tbody").find_all("tr", recursive=False):
            badge = tr.find(class_="es_badge-committee")
            shadow = tr.find(id=re.compile("^collapseShadow"))
            if shadow:
                out["shadows"] += [person(a) for a in shadow.find_all("a", class_="rapporteur")]
            if not badge:
                continue
            tds = tr.find_all("td")
            text = tr.get_text(" ", strip=True)
            out["committees"].append({"role": role, "code": badge.get_text(strip=True),
                "name": tr.find("th").get_text(" ", strip=True).replace(badge.get_text(strip=True), "", 1).strip(),
                "people": [person(a) for a in tr.find_all("a", class_="rapporteur") if not a.find_parent(id=re.compile("^collapseShadow"))],
                "since": [iso(x) for x in re.findall(r"\d{2}/\d{2}/\d{4}", tds[-1].get_text(" ") if tds else "")],
                "joint": "Joint" in head, "declined": "decided not to give an opinion" in text})
    for sec, name in (("section3", "events"), ("section4", "forecasts")):
        box = s.find(id=sec)
        if not box or (name == "forecasts" and "Forecasts" not in box.get_text()):
            continue
        for tr in box.find_all("tr"):
            cells = tr.find_all(["td", "th"])
            d = iso(cells[0].get_text(strip=True)) if len(cells) > 1 else None
            if d:
                links = [(a.get_text(" ", strip=True), a["href"]) for a in tr.find_all("a", href=True) if re.search(r"\d{4}", a.get_text()) and "PE" not in a.get_text()]
                out[name].append({"date": d, "what": cells[1].get_text(" ", strip=True), "links": links})
    gate = next((x for x in (s.find(id=f"section{i}") for i in (6, 5, 4)) if x and "Documentation gateway" in x.get_text()), None)
    for tr in gate.find_all("tr") if gate else []:
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        if cells and cells[0] in ("Contribution", "Reasoned opinion"):
            out["parliaments"].append((cells[0], cells[1]))
            continue
        link = next((a for a in tr.find_all("a", href=True) if re.match(r"(PE|COM|A\d|T\d|SWD|SEC)", a.get_text(strip=True))), None)
        d = next((iso(c) for c in cells if iso(c)), None)
        if link and d:
            committee = next((c for c in cells[1:] if re.fullmatch(r"[A-Z]{4}", c)), "")
            out["docs"].append({"kind": cells[0], "committee": committee, "ref": link.get_text(strip=True), "url": link["href"], "date": d})
    # On 29 Dec 2026 a struggling Observatory sent pages with whole sections missing. An empty section is no fact.
    if not out["events"] or not out["docs"] or not any(c["role"] == "lead" for c in out["committees"]):
        raise Incomplete(f"{ref}: incomplete page (no events, documents or committee)")
    return out


def step_of(p: dict) -> int:
    """How many of the five steps are done, from the events alone."""
    seen = [e["what"] for e in p["events"]]
    has = lambda t: any(t in x for x in seen)
    if has("Final act published"):
        return 5
    if has("Act adopted by Council") or has("Act approved by Council") or has("Final act signed") or has("Approval in committee of the text agreed"):
        return 4
    if has("confirmed by plenary") or has("Decision by Parliament, 1st reading") or (has("negotiations announced in plenary") and not has("rejected by plenary")):
        return 3
    return 2 if has("Vote in committee, 1st reading") else 1 if has("Legislative proposal published") else 0


def when(p: dict, text: str):
    return next((e["date"] for e in reversed(p["events"]) if text in e["what"]), None)


def published(p: dict, note: dict):
    """The day of the Official Journal itself; the Observatory's own date can be weeks off for older laws."""
    return note.get("law", {}).get("published") or when(p, "Final act published")


def names(people) -> str:
    n = [f'{x["name"]} ({x["group"]})' if x["group"] else x["name"] for x in people]
    return n[0] if len(n) == 1 else ", ".join(n[:-1]) + " and " + n[-1] if n else ""


def answer(p: dict, note: dict, step: int) -> str:
    """Is it law? One or two sentences, always with the date of the reading."""
    lead = [c for c in p["committees"] if c["role"] == "lead"]
    codes = "; ".join(c["name"] for c in lead)
    if step == 5:
        law = note.get("law")
        first = f'Yes. It is law: {law["name"]}, ' if law else "Yes. It is law, "
        s = f'{first}published in the Official Journal on {day(published(p, note))}'
        return s + (f' and in force since {day(law["in_force"])}.' if law and law.get("in_force") else ".")
    if p["status"].startswith("Procedure lapsed"):
        return "No. The procedure lapsed or the proposal was withdrawn."
    signed, adopted = when(p, "Final act signed"), when(p, "Act adopted by Council") or when(p, "Act approved by Council")
    if signed:
        return f"Not yet in force. Parliament and the Council have adopted it and it was signed on {day(signed)}; it still has to be published in the Official Journal."
    if adopted:
        return f"Not yet. Parliament and the Council have adopted it (the Council on {day(adopted)}); it still has to be signed and published."
    if step == 4:
        return "Not yet. Parliament and the Council have agreed on the text; it still has to be adopted, signed and published."
    if step == 3:
        d = when(p, "confirmed by plenary") or when(p, "Decision by Parliament, 1st reading") or when(p, "announced in plenary")
        return f"No. It is still a proposal. The European Parliament has had its negotiating position since {day(d)}; the final text has to be agreed with the Council."
    if step == 2:
        return f'No. It is still a proposal. The committee voted on {day(when(p, "Vote in committee"))}; plenary comes next.'
    who = f'the Parliament committee{"s" if len(lead) > 1 else ""} in charge ({codes}) {"have" if len(lead) > 1 else "has"} not voted yet' if lead else "Parliament has not yet named the committee in charge"
    return f"No. It is a proposal of the European Commission, and {who}."


NEXT = {
    1: "The committee votes on its report. Plenary then confirms, or changes, Parliament's position. Only after that can Parliament and the Council negotiate a common text, which both must approve before it becomes law.",
    2: "Plenary decides on Parliament's position. Then Parliament and the Council negotiate a common text, which both must approve before it becomes law.",
    3: "Parliament, the Council and the Commission negotiate a common text (the meetings are called trilogues), once the Council also has its position. Both Parliament and the Council must then approve it before it becomes law.",
    4: "Parliament and the Council formally adopt the agreed text. It is then signed and published in the Official Journal.",
}


def next_text(p: dict, step: int) -> str:
    """What comes next, in the words of the stage the file is really at."""
    if when(p, "Final act signed"):
        return "The act is published in the Official Journal. Only then can it enter into force."
    if when(p, "Act adopted by Council") or when(p, "Act approved by Council"):
        return "The act is signed and published in the Official Journal."
    if step == 3 and p["status"].startswith("Awaiting Council"):
        return "The Council agrees its own position. Parliament and the Council must approve the same text before it becomes law."
    return NEXT[max(step, 1)]


def build(p: dict, note: dict, laws: dict, today: str, others: list) -> str:
    ref, step = p["ref"], step_of(p)
    cns = ref.endswith("(CNS)")
    who_decides = ("The Council of the EU decided, after the European Parliament had given its opinion." if cns
                   else f"The European Parliament and the Council of the EU {'decided' if step == 5 else 'decide'} together.")
    if cns and step < 5:
        raise ValueError(f"{ref}: the texts for a consultation that is still open are not written yet")
    name = note.get("name") or p["title"]
    long = note.get("long") or name
    url = f"{SITE}/procedures/{slug(ref)}/"
    yes = answer(p, note, step)
    lead = [c for c in p["committees"] if c["role"] == "lead"]
    rapps = [x for c in lead for x in c["people"]]
    com = next((d for d in p["docs"] if d["kind"] == "Legislative proposal"), None)
    com_no = re.sub(r"\((\d{4})\)0*(\d+)", r"(\1) \2", com["ref"]) if com else ""
    kind = p["instrument"].lower()
    codes = "; ".join(c["name"] for c in lead)
    title = f"{name}, {ref}: status and timeline"
    if len(title) > 62:
        title = f"{name}, {ref}: status"
    if len(title) > 65:
        title = f"{name}, {ref}"
    short = {5: "now law", 4: "text agreed", 3: "Parliament's negotiating position adopted", 2: "voted in committee", 1: "in committee"}.get(step, "proposal")
    tail = "" if step == 5 else " what comes next,"
    options = [f"{n}, procedure {ref}: {short}. {t}" for n in dict.fromkeys((long, name)) for t in (f"Who decides, every step so far,{tail} and the official documents.", f"Who decides, every step so far,{tail} the documents.")]
    desc = next((d for d in options if len(d) <= 160), options[-1])

    def act(a):
        verb, typ, num = a
        celex = celex_of(typ, num)
        law = laws.get(celex)
        if not law:      # not found in our law table: name it, do not link it
            year, n = celex[1:5], int(celex[6:])
            return verb, f"{typ} {'No ' + str(n) + '/' + year if typ != 'Directive' and int(year) < 2015 else num.removeprefix('No ')}", "", ""
        return verb, law["label"], f"https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{celex}", law.get("page", "")

    acts = [act(a) for a in dict.fromkeys(p["acts"])]
    done = lambda i: "done" if i < step else "now" if i == step else "todo"
    steps = "".join(f'<li class="step step--{done(i)}"><span class="step__dot" aria-hidden="true"></span><span class="step__name">{E(s)}</span><span class="step__state">{ {"done": "Done", "now": "Now", "todo": "Later"}[done(i)] }</span></li>' for i, s in enumerate(STEPS_CNS if cns else STEPS))

    def committee_rows(role):
        rows = ""
        for c in [c for c in p["committees"] if c["role"] == role]:
            who = "<br>".join(f'<a href="{E(x["url"])}" rel="noopener">{E(x["name"])}</a> <span class="group" title="{E(GROUPS.get(x["group"], x["group"]))}">{E(x["group"])}</span>' for x in c["people"])
            who = who or ("Decided not to give an opinion" if c["declined"] else "Not named yet")
            rows += f'<tr><th scope="row">{E(c["name"])} <span class="code">{E(c["code"])}</span></th><td>{who}</td><td>{"<br>".join(day(d) for d in c["since"] if d) or "&ndash;"}</td></tr>'
        return rows

    def table(caption, rows, last="Since"):
        return f'<div class="scroll"><table><caption>{caption}</caption><thead><tr><th scope="col">Committee</th><th scope="col">Rapporteur</th><th scope="col">{last}</th></tr></thead><tbody>{rows}</tbody></table></div>' if rows else ""

    events = ""
    merged = []      # "Ministers debated the file" ten times in a row is one line
    for e in p["events"]:
        last = merged[-1] if merged else None
        if last and last["what"] == e["what"] and not e["links"] and not last["links"]:
            last["until"], last["times"] = e["date"], last.get("times", 1) + 1
        else:
            merged.append(dict(e))
    for e in merged:
        plain = PLAIN.get(e["what"], e["what"])
        if e.get("times"):
            plain += f' ({e["times"]} times, until {day(e["until"])})'
        if e["what"] == "Final act published in Official Journal":
            e["date"] = published(p, note)
        links = " ".join(f'<a href="{E(u if u.startswith("http") else OEIL + u)}" rel="noopener">{E(re.sub(r"^COM[(]([0-9]{4})[)]0*", r"COM(\1) ", t))}</a>' for t, u in e["links"])
        events += f'<li><time datetime="{e["date"]}">{day(e["date"])}</time><div>{E(plain)}{" " + links if links else ""}</div></li>'
    ahead = "".join(f'<li class="ahead"><time datetime="{f["date"]}">{day(f["date"])}</time><div>{E(PLAIN.get(f["what"], f["what"]))} <span class="tag">planned</span></div></li>' for f in p["forecasts"] if f["date"] >= today)
    reasoned = [w for k, w in p["parliaments"] if k == "Reasoned opinion"]
    np = ""
    if p["parliaments"]:
        chambers = len({w for _, w in p["parliaments"]})
        np = f'<p>{chambers} national parliament chamber{"s" if chambers > 1 else ""} sent {"their" if chambers > 1 else "its"} views on the proposal. '
        np += f'<strong>{len(reasoned)} reasoned opinion{"s object" if len(reasoned) != 1 else " objects"}</strong> that the EU would act where Member States should (the principle of subsidiarity).</p>' if reasoned else "None is a reasoned opinion, the formal objection that the EU would act where Member States should.</p>"
    keep = {"Legislative proposal": "Commission proposal", "Committee draft report": "Draft report", "Committee opinion": "Committee opinion", "Specific opinion": "Committee opinion",
            "Committee report tabled for plenary, 1st reading/single reading": "Committee report", "Text adopted by Parliament, partial vote at 1st reading/single reading": "Text adopted by Parliament",
            "Text adopted by Parliament, 1st reading/single reading": "Text adopted by Parliament"}
    docs = "".join(f'<li><a href="{E(d["url"])}" rel="noopener">{E(re.sub(r"^COM[(]([0-9]{4})[)]0*", r"COM(\1) ", d["ref"]))}</a> {keep[d["kind"]]}{" (" + d["committee"] + ")" if d["committee"] else ""}, {day(d["date"])}</li>' for d in sorted(p["docs"], key=lambda d: d["kind"] != "Legislative proposal") if d["kind"] in keep)
    n_am = sum(d["kind"] == "Amendments tabled in committee" for d in p["docs"])
    if n_am:
        docs += f'<li>{n_am} document{"s" if n_am > 1 else ""} with members\' amendments, listed in the <a href="{OEIL}/oeil/en/procedure-file?reference={ref}" rel="noopener">official file</a></li>'
    law = note.get("law")
    if law:
        docs = f'<li><a href="https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{law["celex"]}" rel="noopener">{E(law["name"])}</a> The law as published</li>' + docs
    changed = ""
    for verb in ("Repealing", "Amending"):
        rows = "".join(f'<li>{f"""<a href="{u}" rel="noopener">{E(l)}</a>""" if u else E(l)}{f""" (<a href="{pg}">explained by Brubru</a>)""" if pg else ""}</li>' for v, l, u, pg in acts if v == verb)
        if rows:
            tense = ("Laws it repealed" if verb == "Repealing" else "Laws it amended") if step == 5 else ("Laws it would repeal" if verb == "Repealing" else "Laws it would amend")
            changed += f"<h3>{tense}</h3><ul class=\"plain\">{rows}</ul>"
    aka = f' It is also known as {E(" or ".join(note["also"]))}.' if note.get("also") else ""
    intro = f'<p class="lead">The <strong>{E(long)}</strong> is {"an" if step == 5 else "a proposed"} EU {kind}{"" if step == 5 else ", not a law"}. Its procedure number is <strong>{ref}</strong>{f" and the Commission proposal is <strong>{E(com_no)}</strong>, of {day(com["date"])}" if com else ""}.{aka}</p>'
    if the(name) == name:
        intro = intro.replace("The <strong>", "<strong>", 1)
    what = "".join(f"<li>{E(x)}</li>" for x in note.get("what", []))
    deep = f'<p><a class="button" href="{note["page"]}">Read our full explanation</a></p>' if note.get("page") else ""
    faq = [(f"Is {the(name)} law?", yes),
           (f"Who is the rapporteur for {ref}?", (f'{names(rapps)}, for the European Parliament committee{"s" if len(lead) > 1 else ""} on {codes}.' if rapps else "The European Parliament has not named one yet.")),
           (f"What is {ref}?", f'It is the number of the EU legislative procedure for {the(long)}. The number stays the same from the proposal to the final law. ' + ("CNS stands for the consultation procedure, in which the Council decides after the European Parliament has given its opinion." if cns else "COD stands for the ordinary legislative procedure, in which the European Parliament and the Council decide together."))]
    if step < 5:
        faq.append(("What happens next?", next_text(p, step)))
    if note.get("not_this"):
        faq.append(("Is there another file with a similar name?", note["not_this"]))
    faq_html = "".join(f"<details open><summary>{E(q)}</summary><p>{E(a)}</p></details>" for q, a in faq)
    related = "".join(f'<li><a href="/procedures/{slug(r)}/">{E(n)}</a> <span class="code">{r}</span></li>' for r, n in others if r != ref)
    data = {"@context": "https://schema.org", "@graph": [
        {"@type": "WebPage", "@id": url, "url": url, "name": title, "description": desc, "inLanguage": "en", "dateModified": today, "isAccessibleForFree": True, "about": {"@id": url + "#law"},
         "isBasedOn": f"{OEIL}/oeil/en/procedure-file?reference={ref}",
         "author": {"@type": "Organization", "@id": "https://beresol.eu/#organization", "name": "Beresol BV", "url": "https://beresol.eu"},
         "publisher": {"@type": "Organization", "@id": "https://beresol.eu/#organization", "name": "Beresol BV", "url": "https://beresol.eu"}},
        {"@type": "Legislation", "@id": url + "#law", "name": long, "alternateName": [ref, com_no, *note.get("also", [])], "legislationIdentifier": law["celex"] if law else ref,
         "legislationType": p["instrument"], "legislationJurisdiction": "European Union", "legislationLegalForce": "https://schema.org/InForce" if law else "https://schema.org/NotInForce",
         **({"legislationDate": com["date"]} if com else {}), **({"datePublished": published(p, note)} if step == 5 else {}),
         "sameAs": [f"{OEIL}/oeil/en/procedure-file?reference={ref}"]},
        {"@type": "BreadcrumbList", "itemListElement": [{"@type": "ListItem", "position": 1, "name": "Brubru", "item": SITE + "/"}, {"@type": "ListItem", "position": 2, "name": "EU legislative procedures", "item": SITE + "/procedures/"}, {"@type": "ListItem", "position": 3, "name": f"{name}, {ref}", "item": url}]}]}
    body = f"""
<nav class="crumbs" aria-label="Breadcrumb"><a href="/">Brubru</a> <span>/</span> <a href="/procedures/">EU legislative procedures</a> <span>/</span> {ref}</nav>
<section class="hero"><p class="over">EU legislative procedure {ref}</p><h1>{E(name)}</h1>{intro}</section>
<section class="card status" aria-label="Status"><h2>Is it law?</h2><p class="answer">{E(yes)}</p><ol class="steps">{steps}</ol>{f'<p>{E(note["latest"])}</p>' if note.get("latest") else ""}
<p class="small">Official status: {E(p["status"])}. Read in the European Parliament's Legislative Observatory on {day(today)}.</p></section>
{f'<section><h2>What it {"changed" if step == 5 else "would change"}</h2><ul class="what">{what}</ul>{deep}</section>' if what else ""}
<section><h2>What has happened{", and what comes next" if step < 5 else ""}</h2><ol class="timeline">{events}{ahead}</ol>{f"<p>{next_text(p, step)}</p>" if step < 5 else ""}{np}</section>
<section><h2>{"Who decided" if step == 5 else "Who decides"}</h2><p>{who_decides}{f' The proposal came from the Commission department {E(p["dg"])}; the Observatory names {E(natural(p["commissioner"]))} as the commissioner.' if p.get("commissioner") else ""}</p>
{table("Joint committees in charge" if len(lead) > 1 else "Committee in charge", committee_rows("lead"))}
{f'<p class="small"><strong>Shadow rapporteurs</strong> (who follow the file for the other groups): {E("; ".join(x["name"] + " (" + x["group"] + ")" for x in p["shadows"]))}.</p>' if p["shadows"] else ""}
{table("Committees that give an opinion", committee_rows("opinion") + committee_rows("budget"))}</section>
<section class="two"><div><h2>Official documents</h2><ul class="plain">{docs}<li><a href="{OEIL}/oeil/en/procedure-file?reference={ref}" rel="noopener">{ref}</a> Procedure file, Legislative Observatory</li></ul></div>
<div><h2>Laws it touches</h2>{changed or "<p>It amends or repeals no other law, according to the Observatory.</p>"}</div></section>
<section id="faq"><h2>Questions and answers</h2>{faq_html}</section>
<section class="cta"><h2>Follow {E(the(name))} with Brubru</h2><p>Ask about any article, get an alert when the file moves, or draft your amendments.</p><a class="button button--light" href="/">Ask Brubru</a></section>
{f'<section><h2>Other files</h2><ul class="plain cols">{related}</ul></section>' if related else ""}"""
    return shell(title, desc, url, today, data, body)


STYLE = """
@font-face{font-family:'Adobe Caslon Pro';src:url('/New-Yorker-Font/ACaslonPro-Regular.otf') format('opentype');font-weight:400;font-display:swap}
@font-face{font-family:'Adobe Caslon Pro';src:url('/New-Yorker-Font/ACaslonPro-Bold.otf') format('opentype');font-weight:700;font-display:swap}
:root{--blue:#0693e3;--link:#0369a1;--purple:#7e3bbf;--green:#047857;--text:#111827;--soft:#4b5563;--line:#e5e7eb;--alt:#f8fafc}
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:'Adobe Caslon Pro',Georgia,serif;color:var(--text);background:#fff;line-height:1.65;font-size:1.08rem}
a{color:var(--link)}img{max-width:100%}
.header{display:flex;align-items:center;gap:1rem;padding:.9rem 2rem;border-bottom:1px solid var(--line);background:#fff}
.header img{height:40px;width:auto}.header a.logo{margin-right:auto;display:flex;align-items:center;gap:.6rem;color:var(--text);text-decoration:none;font-weight:700;font-size:1.25rem}
.button{display:inline-block;background:linear-gradient(90deg,#0369a1,#7e3bbf);color:#fff;text-decoration:none;font-weight:700;padding:.6rem 1.2rem;border-radius:8px}
.button--light{background:#fff;color:#111827}
main{max-width:980px;margin:0 auto;padding:1.5rem 2rem 3rem}
.crumbs{font-size:.92rem;color:var(--soft)}.crumbs span{margin:0 .3rem}
.hero{padding:2rem 0 1.25rem}.over{color:var(--purple);font-weight:700;font-size:1rem}
h1{font-size:2.9rem;line-height:1.12;margin:.2rem 0 .8rem}h2{font-size:1.55rem;line-height:1.25;margin-bottom:.7rem}h3{font-size:1.1rem;margin:.9rem 0 .3rem}
.lead{font-size:1.2rem;max-width:46rem}section{margin:0 0 2.6rem}section>p{margin:.7rem 0;max-width:46rem}
.card{border:1px solid var(--line);border-radius:12px;padding:1.6rem;background:var(--alt)}.answer{font-size:1.2rem;font-weight:700}
.small{font-size:.95rem;color:var(--soft)}
.steps{list-style:none;display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:.5rem;margin:1.5rem 0 1rem}
.step{position:relative;padding-top:1.5rem;border-top:4px solid var(--line);font-size:.98rem;line-height:1.3;display:flex;flex-direction:column;gap:.2rem}
.step__dot{position:absolute;top:-11px;left:0;width:18px;height:18px;border-radius:50%;background:#fff;border:4px solid #9ca3af}
.step--done{border-color:var(--green)}.step--done .step__dot{background:var(--green);border-color:var(--green)}
.step--now{border-color:var(--blue)}.step--now .step__dot{border-color:var(--blue)}.step--now .step__name{font-weight:700}
.step__state{font-size:.88rem;color:var(--soft)}
.what{padding-left:1.2rem;max-width:46rem}.what li{margin:.4rem 0}.what+p{margin-top:1.1rem}
.timeline{list-style:none;border-left:3px solid var(--line);padding-left:1.2rem;margin-bottom:1rem}.timeline li{display:grid;grid-template-columns:11rem minmax(0,1fr);gap:1rem;padding:.4rem 0}
.timeline time{font-weight:700}.ahead{color:var(--soft)}.tag{font-size:.85rem;border:1px solid #9ca3af;border-radius:10px;padding:0 .5rem}
.scroll{overflow-x:auto;margin:1rem 0}table{width:100%;border-collapse:collapse}caption{text-align:left;font-weight:700;padding-bottom:.4rem}
th,td{text-align:left;vertical-align:top;padding:.55rem .7rem .55rem 0;border-bottom:1px solid var(--line);font-weight:400}thead th{color:var(--soft);font-size:.92rem}
.code{color:var(--soft);font-size:.92rem;white-space:nowrap}.group{color:var(--soft);font-size:.95rem}
.two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:2.2rem}.plain{list-style:none}.plain li{padding:.3rem 0;overflow-wrap:anywhere}.cols{columns:2;column-gap:2.2rem}.cols li{break-inside:avoid}
details{border-bottom:1px solid var(--line);padding:.8rem 0}summary{font-weight:700;cursor:pointer}details p{margin-top:.4rem;max-width:46rem}
.cta{background:linear-gradient(120deg,#0369a1,#7e3bbf);color:#fff;border-radius:12px;padding:1.8rem}.cta p{margin-bottom:1.1rem}
.footer{border-top:1px solid var(--line);background:#faf8f3;padding:1.6rem 2rem;font-size:.95rem;color:var(--soft)}.footer div{max-width:980px;margin:0 auto;display:flex;gap:1.5rem;align-items:center}.footer img{height:44px;width:auto}
@media(max-width:767px){.scroll:not(.list) table{font-size:.92rem}.scroll:not(.list) :is(th,td){padding-right:.45rem}.list thead{display:none}.list tr{display:grid;grid-template-columns:auto 1fr;column-gap:1rem;padding:.7rem 0;border-bottom:1px solid #e5e7eb}.list th,.list td{padding:0;border:0}.list th{grid-column:1/-1}main{padding:1.1rem 1.25rem 2.5rem}.header{padding:.8rem 1.25rem}.header .button{display:none}h1{font-size:1.9rem;overflow-wrap:anywhere}.lead,.answer{font-size:1.1rem}
.steps{grid-template-columns:1fr;gap:0;border-left:4px solid var(--line);margin-left:.4rem}.step{border-top:0;padding:.35rem 0 .35rem 1.3rem;flex-direction:row;justify-content:space-between;gap:1rem}.step__dot{left:-11px;top:.6rem}
.timeline li{grid-template-columns:1fr;gap:0}.two{grid-template-columns:1fr;gap:1.5rem}.cols{columns:1}.footer{padding:1.4rem 1.25rem}.footer div{flex-direction:column;align-items:flex-start}}
"""


def shell(title, desc, url, today, data, body) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="brubru:last-reviewed" content="{today}">
<title>{E(title)}</title>
<meta name="description" content="{E(desc)}">
<link rel="canonical" href="{url}">
<link rel="icon" type="image/png" href="/favicon.png">
<style>{STYLE}</style>
<script type="application/ld+json">{json.dumps(data, ensure_ascii=False).replace("</", "<" + chr(92) + "/")}</script>
<script src="/analytics.js" defer></script>
</head>
<body>
<header class="header"><a class="logo" href="/"><img src="/assets/brubru_mainlogo.png" alt="Brubru" width="40" height="40"><span>Brubru</span></a><a class="button" href="/">Ask Brubru</a></header>
<main>{body}
</main>
<footer class="footer"><div><a href="https://beresol.eu"><img src="/assets/beresol-logo.png" alt="Beresol BV" width="120" height="44"></a><p>Produced by Brubru, the EU policy assistant of <a href="https://beresol.eu">Beresol BV</a>. An independent page, not an official EU document. Contains content of the EU institutions, © European Union, reused under their reuse terms. <a href="/terms#data-licence">Data licence</a>. Contact: <a href="mailto:hello@beresol.eu">hello@beresol.eu</a></p></div></footer>
</body>
</html>
"""


def index(pages: list, today: str) -> str:
    rows = "".join(f'<tr><th scope="row"><a href="/procedures/{slug(r)}/">{E(n)}</a></th><td>{r}</td><td>{E(st)}</td></tr>' for r, n, st in sorted(pages, reverse=True))
    title, desc, url = "EU legislative procedures: status and timeline", "EU laws and proposals, by name and procedure number: whether each is law, who decides, every step so far, what comes next and the official documents.", f"{SITE}/procedures/"
    data = {"@context": "https://schema.org", "@type": "CollectionPage", "url": url, "name": title, "description": desc, "inLanguage": "en", "dateModified": today}
    body = f"""<nav class="crumbs" aria-label="Breadcrumb"><a href="/">Brubru</a> <span>/</span> EU legislative procedures</nav><section class="hero"><h1>EU legislative procedures</h1><p class="lead">{desc}</p></section>
<section><div class="scroll list"><table><thead><tr><th scope="col">Law or proposal</th><th scope="col">Procedure</th><th scope="col">Where it stands</th></tr></thead><tbody>{rows}</tbody></table></div></section>"""
    return shell(title, desc, url, today, data, body)


def law_labels() -> dict:
    """CELEX -> how to name the law. Only laws found in eu_laws are linked."""
    return json.loads((BACKEND / "data" / "procedure_pages" / "laws.json").read_text(encoding="utf-8"))


def fetch(ref: str, cache) -> str:
    f = pathlib.Path(cache) / f"{slug(ref)}.html" if cache else None
    if f and f.exists():
        return f.read_text(encoding="utf-8")
    problem = None
    for wait in (0, 20, 60):      # the Observatory is slow and fails under load: one page at a time, with patience
        time.sleep(wait)
        try:
            r = httpx.get(f"{OEIL}/oeil/en/procedure-file", params={"reference": ref}, headers={"User-Agent": UA}, timeout=60, follow_redirects=True)
            r.raise_for_status()
            read(ref, r.text)
            break
        except (httpx.HTTPError, Incomplete, AttributeError) as e:
            problem = e
    else:
        raise RuntimeError(f"{ref}: {problem}")
    if f:
        f.write_text(r.text, encoding="utf-8")
    return r.text


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--refs", nargs="+", required=True)
    ap.add_argument("--cache")
    a = ap.parse_args()
    notes, laws, today = json.loads(NOTES.read_text(encoding="utf-8")), law_labels(), dt.date.today().isoformat()
    if a.cache:
        pathlib.Path(a.cache).mkdir(parents=True, exist_ok=True)
    read_all = [read(r, fetch(r, a.cache)) for r in a.refs]
    others = [(p["ref"], notes.get(p["ref"], {}).get("name") or p["title"]) for p in read_all]
    out = pathlib.Path(a.out)
    for p in read_all:
        d = out / slug(p["ref"])
        d.mkdir(parents=True, exist_ok=True)
        copy = pathlib.Path(a.cache) / f"{slug(p['ref'])}.html" if a.cache else None
        seen = dt.date.fromtimestamp(copy.stat().st_mtime).isoformat() if copy else today      # the day the Observatory was read
        (d / "index.html").write_text(build(p, notes.get(p["ref"], {}), laws, seen, others), encoding="utf-8")
    state = lambda p: "Law" if step_of(p) == 5 else {1: "In committee", 2: "Voted in committee", 3: "Parliament ready to negotiate", 4: "Text agreed"}.get(step_of(p), "Proposal")
    (out / "index.html").write_text(index([(p["ref"], n, state(p)) for p, (_, n) in zip(read_all, others)], today), encoding="utf-8")
    print(f"[OK] {len(read_all)} pages in {out}")


if __name__ == "__main__":
    sys.exit(main())
