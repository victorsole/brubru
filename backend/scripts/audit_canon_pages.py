"""Gate for EU Canon pages before they ship (22 Oct 2026).

What this catches, each found live on 22 Oct 2026:
  - a translation step's placeholder left in the page ("__MASK0__", "OJ_MASK1__CODE"): the
    Italian detergents page carried six, one inside its footer;
  - blocks still in English in a translation: 9 of 290 translations had 60 to 263 of them;
  - the wrong publisher: 20 pages in 6 languages said "Beresol SL, Brussels". The publisher is
    Beresol BV, registered in Apeldoorn (NL);
  - no credit to the EU source in the footer (Decision 2011/833/EU, Terms 6.3).

Added 16 Nov 2026 (head and switcher), each found live that day:
  - 219 of 290 translations declared the ENGLISH page as canonical, and 221 the English og:url:
    the harmonise template matched rel-before-href only, BeautifulSoup writes href first, and
    its own gate tested `target in page`, which an hreflang tag always satisfies;
  - 68 language switchers had two options selected or none; one Dutch switcher listed
    Nederlands twice and English not at all;
  - 20 English pages declared /<slug>/index.html, the other 39 /<slug>/ (the sitemap's form);
  - the six Tirrenia pages had no x-default alternate; five pages had no og:locale;
  - 78 em-dashes written as HTML entities (&mdash;, &#8212;) on 11 pages, which every check for the
    literal character missed;
  - a translation whose blocks did not align with the English skipped the English-left check
    in silence: the French China EV duties page had lost its header and passed.

Added 29 Dec 2026: Search Console showed the canon found by law number and hardly ever by name, and
91 translated titles had no number at all. Title, description and H1 must all carry the number.

Usage (repo root):
    python3.12 backend/scripts/audit_canon_pages.py --slug 2026-405_detergents
    python3.12 backend/scripts/audit_canon_pages.py --all          # report every page
Exit 1 when a checked page fails.
"""
from __future__ import annotations

import argparse
import difflib
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
EUCANON = _REPO_ROOT / "frontend" / "public" / "eucanon"
LANGS = ("ca", "es", "fr", "it", "nl")

PLACEHOLDER = re.compile(r"__MASK|_MASK\d|MASK\d+__")
# A block that still shares more than half its word sequence (and 5+ words) with the English
# one, among blocks of 40+ characters that are not URLs, identifiers or dates.
UNTRANSLATED_RATIO = 0.5
MAX_UNTRANSLATED = 4
MIN_SHARED_WORDS = 5
WORDS = re.compile(r"[^\W\d_]{3,}")
WRONG_SEAT = re.compile(r"Beresol (?:SL|BV)</p>\s*<p>[^<]*(?:Brussel|Bruxelles|Bruselas)", re.S)
EU_CREDIT = ("2011/833", "/terms#data-licence")
VERBATIM_SKIP = re.compile(r"^(https?://|ELI:|CELEX|OJ |[\w.-]+\.(eu|com|org)/|[\d/().,\s-]+$)")
BASE_URL = "https://brubru.beresol.eu/eucanon/"
LOCALE = {"en": "en_GB", "es": "es_ES", "fr": "fr_FR", "it": "it_IT", "nl": "nl_NL", "ca": "ca_ES"}
LANG_FILES = {"index.html", "es.html", "fr.html", "it.html", "nl.html", "ca.html"}
_TAG = {
    "canonical": re.compile(r'<link\b[^>]*\brel="canonical"[^>]*>'),
    "og:url": re.compile(r'<meta\b[^>]*\bproperty="og:url"[^>]*>'),
    "og:locale": re.compile(r'<meta\b[^>]*\bproperty="og:locale"[^>]*>'),
    "hreflang_en": re.compile(r'<link\b[^>]*\bhreflang="(?:en|x-default)"[^>]*>'),
    "alternate": re.compile(r'<link\b[^>]*\bhreflang="([a-z-]+)"[^>]*>'),
    "html": re.compile(r"<html\b[^>]*>"),
    "option": re.compile(r"<option\b([^>]*)>"),
    "button": re.compile(r'<a\b([^>]*\bclass="lang-btn(?: active)?"[^>]*)>'),
}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip -= 1

    def handle_data(self, data):
        text = " ".join(data.split())
        if not self._skip and text:
            self.out.append(text)


def text_blocks(html: str) -> list[str]:
    parser = _Text()
    parser.feed(html)
    return parser.out


def untranslated_blocks(english: list[str], translated: list[str]) -> list[str]:
    """Blocks of the translation that are still mostly the English, aligned by position.
    Returns None-like empty list when the two pages do not align (structure differs)."""
    if abs(len(english) - len(translated)) > len(english) * 0.1:
        return []
    found = []
    for en, xx in zip(english, translated):
        if len(en) < 40 or re.match(r"^(https?://|CELEX|OJ |[\d/().,\s-]+$)", en):
            continue
        # lower-case words only (3+ letters): names, acronyms, numbers and punctuation are the same in
        # every language. Counting capitalised words failed 10 correct glass-fibre and stainless-steel
        # translations whose sentences repeat company names ("Jushi Egypt", "Jindal Group") (16 Nov 2026).
        e = [w for w in WORDS.findall(en) if w.islower()]
        x = [w for w in WORDS.findall(xx) if w.islower()]
        m = difflib.SequenceMatcher(None, e, x)
        shared = sum(block.size for block in m.get_matching_blocks())
        if shared >= MIN_SHARED_WORDS and m.ratio() > UNTRANSLATED_RATIO:
            found.append(xx)
    return found


def missing_number(slug: str, html: str) -> list[str]:
    """Which of title, description and H1 lack the law number the slug names (YYYY-N or N/YYYY)."""
    m = re.match(r"(\d{4})-(\d+)_", slug)
    if not m:
        return []
    number = re.compile(rf"(?<!\d)(?:{m[1]}/{m[2]}|{m[2]}/{m[1]})(?!\d)")
    parts = {
        "title": re.search(r"<title>(.*?)</title>", html, re.S),
        "description": re.search(r'<meta\b(?=[^>]*\bname="description")[^>]*>', html),
        "h1": re.search(r"<h1\b.*?</h1>", html, re.S),
    }
    return [name for name, hit in parts.items() if not hit or not number.search(hit.group(0))]


def problems(path: Path, english_blocks: list[str] | None) -> list[str]:
    html = path.read_text(encoding="utf-8")
    found = []
    if PLACEHOLDER.search(html):
        found.append(f"placeholder left: {PLACEHOLDER.search(html).group(0)}")
    lacking = missing_number(path.parent.name, html)
    if lacking:
        found.append(f"law number missing from: {', '.join(lacking)}")
    if "Beresol SL" in html:
        found.append("publisher written as Beresol SL (it is Beresol BV)")
    if WRONG_SEAT.search(html):
        found.append("publisher address is Brussels (Beresol BV is in Apeldoorn, NL)")
    dash = re.search(r"—|&mdash;|&#8212;|&#x2014;", html, re.I)
    if dash:
        found.append(f"em-dash in the page ({dash.group(0)}): house rule, write -- or a comma")
    if not any(c in html for c in EU_CREDIT):
        found.append("no EU source credit in the footer (Decision 2011/833/EU)")
    if english_blocks is not None:
        translated = text_blocks(html)
        left = untranslated_blocks(english_blocks, translated)
        # Position-free as well: one dropped block shifts the zip above and every later pair compares
        # unrelated blocks, so French and Italian CRR passed with 54 and 69 verbatim English blocks (16 Nov 2026).
        english_set = set(english_blocks)
        verbatim = [x for x in translated if x in english_set and len(x) >= 40 and " " in x
                    and not VERBATIM_SKIP.match(x)
                    and len([w for w in WORDS.findall(x) if w.islower()]) >= MIN_SHARED_WORDS]
        left = left + [x for x in verbatim if x not in left]
        if len(left) > MAX_UNTRANSLATED:
            found.append(f"{len(left)} blocks still in English, e.g. {left[0][:70]!r}")
    return found


def _attr(tag: str, name: str) -> str | None:
    m = re.search(rf'\b{name}="([^"]*)"', tag)
    return m.group(1) if m else None


def head_problems(html: str, lang: str, own_url: str) -> list[str]:
    """The page names ITSELF: one canonical and the og:url equal own_url, og:locale and
    <html lang> match the language, and the language switcher marks exactly one entry, its own.
    Attributes are read in any order (BeautifulSoup reorders them)."""
    found = []
    own_file = "index.html" if lang == "en" else f"{lang}.html"
    canon = _TAG["canonical"].findall(html)
    if len(canon) != 1 or _attr(canon[0], "href") != own_url:
        found.append(f"canonical is {[_attr(c, 'href') for c in canon]}, not {own_url}")
    if any(_attr(t, "content") != own_url for t in _TAG["og:url"].findall(html)):
        found.append("og:url is not the page itself")
    if any(_attr(t, "content") != LOCALE[lang] for t in _TAG["og:locale"].findall(html)):
        found.append(f"og:locale is not {LOCALE[lang]}")
    if any((_attr(t, "href") or "").endswith("/index.html") for t in _TAG["hreflang_en"].findall(html)):
        found.append("hreflang en/x-default points at index.html (the sitemap URL ends in /)")
    alternates = sorted(_TAG["alternate"].findall(html))
    if alternates != sorted(list(LOCALE) + ["x-default"]):
        found.append(f"hreflang <link> tags are {alternates}: each of the six languages and x-default once")
    tag = _TAG["html"].search(html)
    if not tag or _attr(tag.group(0), "lang") != lang:
        found.append(f"<html lang> is not {lang}")
    options = [a for a in _TAG["option"].findall(html)
               if (_attr(a, "value") or "").split("/")[-1] in LANG_FILES]
    buttons = [a for a in _TAG["button"].findall(html)
               if (_attr(a, "href") or "").split("/")[-1] in LANG_FILES]
    marked = ([(_attr(a, "value") or "").split("/")[-1] for a in options if re.search(r"\bselected\b", a)]
              + [(_attr(a, "href") or "").split("/")[-1] for a in buttons if "lang-btn active" in a])
    if not options and not buttons:
        found.append("no language switcher")
    elif marked != [own_file]:
        found.append(f"language switcher marks {marked}, not [{own_file!r}]")
    return found


def audit(slug_dirs: list[Path]) -> dict[str, list[str]]:
    report = {}
    for d in slug_dirs:
        en_path = d / "index.html"
        if not en_path.exists():
            continue
        english = text_blocks(en_path.read_text(encoding="utf-8"))
        base = f"{BASE_URL}{d.name}/"
        report[str(en_path.relative_to(EUCANON))] = (
            problems(en_path, None) + head_problems(en_path.read_text(encoding="utf-8"), "en", base))
        for lang in LANGS:
            p = d / f"{lang}.html"
            if p.exists():
                html = p.read_text(encoding="utf-8")
                found = problems(p, english) + head_problems(html, lang, f"{base}{lang}.html")
                blocks = len(text_blocks(html))
                if abs(len(english) - blocks) > len(english) * 0.1:
                    found.append(f"{blocks} text blocks against {len(english)} in English: the page does not "
                                 "follow the English, so the English-left check could not run")
                report[str(p.relative_to(EUCANON))] = found
    return report


def audit_library() -> dict[str, list[str]]:
    """The library index /eucanon/ and its five translations: the same head rules."""
    report = {}
    for lang in ("en",) + LANGS:
        p = EUCANON / ("index.html" if lang == "en" else f"{lang}.html")
        if p.exists():
            url = BASE_URL if lang == "en" else f"{BASE_URL}{lang}.html"
            report[p.name] = head_problems(p.read_text(encoding="utf-8"), lang, url)
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--slug", action="append", help="canon folder, e.g. 2026-405_detergents (repeatable)")
    group.add_argument("--all", action="store_true", help="every folder under frontend/public/eucanon")
    args = ap.parse_args()
    dirs = sorted(p for p in EUCANON.iterdir() if p.is_dir()) if args.all else [EUCANON / s for s in args.slug]
    missing = [d.name for d in dirs if not (d / "index.html").exists()]
    if args.slug and missing:
        print(f"[ERROR] no such canon page: {', '.join(missing)}")
        return 2
    report = audit(dirs)
    if args.all:
        report.update(audit_library())
    failing = {page: found for page, found in report.items() if found}
    for page, found in sorted(failing.items()):
        for f in found:
            print(f"[FAIL] {page}: {f}")
    print(f"[{'OK' if not failing else 'ERROR'}] {len(report) - len(failing)} of {len(report)} pages pass")
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
