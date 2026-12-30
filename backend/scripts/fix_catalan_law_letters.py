#!/usr/bin/env python3.12
"""Give 9,656 Catalan law pages their right CELEX letter (bug B181, 29 Dec 2026).

The batches of March to July 2026 took their numbers from a queue file in which every act was an "R". Decisions,
directives and recommendations were published as regulations: 32008R0398 is really 32008D0398. The list of old and new
addresses was proven against the official table (number AND date) and is read from a CSV; nothing is derived here.

Steps, each safe to repeat:
  stage   write the corrected pages to <work>/new, leaving the corpus alone
  swap    move the old folders to <work>/old (the backup) and the new ones into the corpus; correct the queue and
          the subject file of the landing page
  db      correct catalan_translations and catalan_law_eurovoc in one transaction (rolled back without --apply)
  texts   the same for proprietary_report_bodies, the page texts the API serves with ?body=html

Usage: python3.12 backend/scripts/fix_catalan_law_letters.py <step> --list addresses_old_new.csv --corpus <dir> --work <dir> [--apply]
"""
import argparse
import csv
import json
import pathlib
import re
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
CELEX = re.compile(r"^3\d{4}[A-Z]\d{4}$")
DOC_TYPE = {"D": "decision", "L": "directive", "H": "recommendation"}


def read_list(path: str) -> dict:
    with open(path, encoding="utf-8-sig", newline="") as f:
        pairs = {r["old address"]: r["new address"] for r in csv.DictReader(f) if r["action"].startswith("rename")}
    bad = [p for p in pairs.items() if not (CELEX.match(p[0]) and CELEX.match(p[1]) and p[0][:5] + p[0][6:] == p[1][:5] + p[1][6:])]
    if bad or len(set(pairs.values())) != len(pairs) or set(pairs) & set(pairs.values()):
        sys.exit(f"[ERROR] the list is not a clean one-to-one change of letter: {bad[:3]}")
    return pairs


def correct_page(html: str, old: str, new: str) -> str:
    """The number is printed twice, in the EUR-Lex link and as the label. Anything else is not touched.
    Pages that show the Official Journal reference instead print no CELEX: they only move."""
    if old not in html:
        return html
    link, label = f"uri=CELEX:{old}\"", f"CELEX: {old} |"
    if html.count(old) != 2 or html.count(link) != 1 or html.count(label) != 1:
        raise ValueError(f"{old}: the number is not printed in the two known places")
    return html.replace(link, f"uri=CELEX:{new}\"").replace(label, f"CELEX: {new} |")


def stage(pairs, corpus, work):
    odd = []
    for old, new in pairs.items():
        src = corpus / old / "index.html"
        if not src.exists():
            odd.append(f"{old}: no page")
            continue
        try:
            page = correct_page(src.read_text(encoding="utf-8"), old, new)
        except ValueError as e:
            odd.append(str(e))
            continue
        out = work / "new" / new / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(page, encoding="utf-8")
    print(f"[OK] {len(pairs) - len(odd)} pages written, {len(odd)} left out: {odd[:5]}")


def swap(pairs, corpus, work):
    done = 0
    for old, new in pairs.items():
        ready = work / "new" / new / "index.html"
        if not ready.exists() or not (corpus / old).exists():
            continue
        if (corpus / new).exists():
            sys.exit(f"[ERROR] {new} already exists in the corpus")
        (work / "old").mkdir(exist_ok=True)
        shutil.copytree(work / "new" / new, corpus / new)
        shutil.move(str(corpus / old), str(work / "old" / old))
        done += 1
    print(f"[OK] {done} folders changed; the old ones are in {work / 'old'}")
    for name in ("eurovoc-acts.json", "translation_queue_full.txt", "translation_queue.txt"):
        f = corpus / name
        if not f.exists():
            continue
        text = f.read_text(encoding="utf-8")
        fixed = re.sub(r"\b3\d{4}[A-Z]\d{4}\b", lambda m: pairs.get(m[0], m[0]), text)
        if name.endswith(".json"):
            before, after = json.loads(text), json.loads(fixed)
            if len(before["a"]) != len(after["a"]):
                sys.exit(f"[ERROR] {name}: two acts would share one number")
        if fixed != text:
            if not (work / name).exists():
                shutil.copy2(f, work / name)
            f.write_text(fixed, encoding="utf-8")
            print(f"[OK] {name} corrected")


def db(pairs, work, apply):
    from dotenv import dotenv_values
    from sqlalchemy import create_engine, text
    staged = {o: n for o, n in pairs.items() if (work / "new" / n / "index.html").exists()}
    engine = create_engine(dotenv_values(ROOT / ".env")["DATABASE_URL"])
    with engine.connect() as c:
        c.execute(text("SET LOCAL statement_timeout = '300s'"))
        c.execute(text("CREATE TEMP TABLE letter_fix (old text PRIMARY KEY, new text UNIQUE, doc_type text) ON COMMIT DROP"))
        c.execute(text("INSERT INTO letter_fix SELECT * FROM unnest(CAST(:o AS text[]), CAST(:n AS text[]), CAST(:d AS text[]))"),
                  {"o": list(staged), "n": list(staged.values()), "d": [DOC_TYPE[n[5]] for n in staged.values()]})
        for table, sql in {
            "catalan_translations": "SELECT t.* FROM catalan_translations t WHERE t.celex IN (SELECT old FROM letter_fix) OR t.parent_celex IN (SELECT old FROM letter_fix)",
            "catalan_law_eurovoc": "SELECT e.* FROM catalan_law_eurovoc e JOIN letter_fix f ON f.old = e.celex",
        }.items():
            rows = c.execute(text(sql))
            with open(work / f"backup_{table}.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(rows.keys())
                n = 0
                for r in rows:
                    w.writerow(r)
                    n += 1
            print(f"[OK] backup of {n} rows of {table}")
        clash = c.execute(text("SELECT count(*) FROM catalan_translations t JOIN letter_fix f ON f.new = t.celex")).scalar()
        clash += c.execute(text("SELECT count(*) FROM catalan_law_eurovoc t JOIN letter_fix f ON f.new = t.celex")).scalar()
        if clash:
            sys.exit(f"[ERROR] {clash} rows already carry a new number: nothing changed")
        # A parent is corrected only inside the same Official Journal issue: the same old number can be a real regulation.
        parents = c.execute(text("""
            UPDATE catalan_translations c SET parent_celex = f.new, updated_at = now()
              FROM letter_fix f JOIN catalan_translations p ON p.celex = f.old
             WHERE c.parent_celex = f.old AND c.oj_reference IS NOT DISTINCT FROM p.oj_reference""")).rowcount
        acts = c.execute(text("""
            UPDATE catalan_translations t
               SET celex = f.new, doc_type = f.doc_type, updated_at = now(),
                   short_name = CASE WHEN t.short_name = f.old THEN f.new ELSE t.short_name END,
                   siteground_url = replace(t.siteground_url, '/' || f.old || '/', '/' || f.new || '/')
              FROM letter_fix f WHERE t.celex = f.old""")).rowcount
        subjects = c.execute(text("UPDATE catalan_law_eurovoc e SET celex = f.new FROM letter_fix f WHERE e.celex = f.old")).rowcount
        left = c.execute(text("SELECT count(*) FROM catalan_translations t JOIN letter_fix f ON f.old = t.celex")).scalar()
        wrong_url = c.execute(text("SELECT count(*) FROM catalan_translations t JOIN letter_fix f ON f.new = t.celex WHERE t.siteground_url NOT LIKE '%/' || f.new || '/'")).scalar()
        print(f"[INFO] listed {len(staged)}; acts {acts}, parents {parents}, subject rows {subjects}, left {left}, wrong web address {wrong_url}")
        if left or wrong_url or acts > len(staged):
            sys.exit("[ERROR] the result is not what was expected: nothing changed")
        if apply:
            c.commit()
            print("[OK] saved")
        else:
            c.rollback()
            print("[INFO] trial only, nothing saved")


def correct_text(txt: str, old: str, new: str) -> str:
    """The plain text prints the number once, as the label."""
    if old not in txt:
        return txt
    if txt.count(old) != 1 or f"CELEX: {old} |" not in txt:
        raise ValueError(f"{old}: the number is not printed in the known place of the text")
    return txt.replace(f"CELEX: {old} |", f"CELEX: {new} |")


def texts(pairs, work, apply):
    from dotenv import dotenv_values
    from sqlalchemy import create_engine, text
    engine = create_engine(dotenv_values(ROOT / ".env")["DATABASE_URL"])
    with engine.connect() as c:
        c.execute(text("SET LOCAL statement_timeout = '300s'"))
        find = "FROM public.proprietary_report_bodies WHERE source = 'catalan' AND ref = ANY(:refs)"
        rows = c.execute(text(f"SELECT * {find} FOR UPDATE"), {"refs": list(pairs)}).mappings().all()
        if not rows:
            sys.exit("[INFO] no text under an old number: nothing to do")
        if c.execute(text(f"SELECT count(*) {find}"), {"refs": list(pairs.values())}).scalar():
            sys.exit("[ERROR] a text already carries a new number: nothing changed")
        backup = work / "backup_proprietary_report_bodies.csv"
        with open(backup, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, rows[0].keys())
            w.writeheader()
            w.writerows(dict(r) for r in rows)
        print(f"[OK] backup of {len(rows)} texts")
        fixed = [{"old": r["ref"], "new": pairs[r["ref"]], "lang": r["lang"],
                  "html": correct_page(r["body_html"] or "", r["ref"], pairs[r["ref"]]),
                  "txt": correct_text(r["body_txt"] or "", r["ref"], pairs[r["ref"]])} for r in rows]
        done = 0
        for i in range(0, len(fixed), 200):
            done += c.execute(text("""
                UPDATE public.proprietary_report_bodies b SET ref = n.new, body_html = n.html, body_txt = n.txt
                  FROM unnest(CAST(:old AS text[]), CAST(:new AS text[]), CAST(:lang AS text[]), CAST(:html AS text[]), CAST(:txt AS text[]))
                       AS n(old, new, lang, html, txt)
                 WHERE b.source = 'catalan' AND b.ref = n.old AND b.lang = n.lang"""),
                {k: [x[k] for x in fixed[i:i + 200]] for k in ("old", "new", "lang", "html", "txt")}).rowcount
        left = c.execute(text(f"SELECT count(*) {find}"), {"refs": list(pairs)}).scalar()
        print(f"[INFO] texts {len(rows)}, changed {done}, left {left}")
        if left or done != len(rows):
            sys.exit("[ERROR] the result is not what was expected: nothing changed")
        if apply:
            c.commit()
            print("[OK] saved")
        else:
            c.rollback()
            print("[INFO] trial only, nothing saved")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("step", choices=["stage", "swap", "db", "texts"])
    p.add_argument("--list", required=True)
    p.add_argument("--corpus", type=pathlib.Path, default=ROOT / "data" / "legislacio-ue-catala")
    p.add_argument("--work", type=pathlib.Path, required=True)
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    pairs = read_list(a.list)
    a.work.mkdir(parents=True, exist_ok=True)
    if a.step == "stage":
        stage(pairs, a.corpus, a.work)
    elif a.step == "swap":
        swap(pairs, a.corpus, a.work)
    elif a.step == "db":
        db(pairs, a.work, a.apply)
    else:
        texts(pairs, a.work, a.apply)


if __name__ == "__main__":
    main()
