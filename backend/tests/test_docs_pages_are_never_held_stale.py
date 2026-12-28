"""O284 (15 Dec 2026): a reader must never be held on an old copy of a docs page or a fixed-name data file.

SiteGround's nginx serves any address ending in .html or .json itself ("NGINX Direct Delivery"), with a 180-day browser
cache, before .htaccess is read. Measured: /api/docs/endpoints.html -> max-age=15552000, while /api/docs/ (folder
address, answered by Apache) -> no-cache. So the docs pages are linked without ".html", .htaccess maps that address to
the page through Apache, each page moves a reader who arrives on a .html address to the bare one, and the app fetches
its fixed-name files with cache 'no-cache' (a 304 when unchanged).

The rule itself was checked on a local Apache 2.4 with the site's .htaccess, and on SiteGround after the upload.
"""
import pathlib
import re

FRONTEND = pathlib.Path(__file__).resolve().parents[2] / "frontend"
DOCS = FRONTEND / "public" / "api" / "docs"
PAGES = sorted(DOCS.glob("*.html"))
HTML_LINK = re.compile(r"/api/docs/[a-z0-9_-]+\.html")
# In scripts a file path such as "public/api/docs/index.html" is not a link: only href= and full URLs count there.
HTML_LINK_IN_CODE = re.compile(r"(?:href=\\?[\"']|https://brubru\.beresol\.eu)/api/docs/[a-z0-9_-]+\.html")


def test_there_are_docs_pages_to_check():
    assert len(PAGES) >= 17, [p.name for p in PAGES]


def test_no_page_links_a_docs_page_by_its_html_address():
    files = PAGES + [DOCS / "_assets" / "nav.html", FRONTEND / "public" / "llms.txt"]
    found = {f.name: HTML_LINK.findall(f.read_text(encoding="utf-8")) for f in files}
    assert not any(found.values()), {k: v[:3] for k, v in found.items() if v}


def test_no_generator_or_app_source_writes_a_docs_html_link():
    files = list((FRONTEND / "scripts").glob("*.py")) + list((FRONTEND / "scripts").glob("*.mjs"))
    files += [p for p in (FRONTEND / "src").rglob("*") if p.suffix in (".ts", ".tsx")]
    found = {str(f.relative_to(FRONTEND)): HTML_LINK_IN_CODE.findall(f.read_text(encoding="utf-8")) for f in files}
    assert not any(found.values()), {k: v[:3] for k, v in found.items() if v}


def test_every_docs_page_moves_a_html_address_to_the_bare_one():
    for page in PAGES:
        text = page.read_text(encoding="utf-8")
        head = text[: text.index("<meta charset")]
        assert head.count("location.replace(") == 1, page.name
        assert "location.hostname==='brubru.beresol.eu'" in head, page.name


def test_htaccess_serves_every_docs_page_at_its_bare_address_before_the_app_shell():
    text = (FRONTEND / "public" / ".htaccess").read_text(encoding="utf-8")
    rule = re.search(r"RewriteCond %\{REQUEST_FILENAME\}\.html -f\n\s*RewriteRule \^api/docs/(\S+)\$ api/docs/\$1\.html \[L\]", text)
    assert rule, "the docs rule is missing"
    assert rule.start() < re.search(r"RewriteRule \S+ app\.html \[L\]", text).start(), "the docs rule must come before the app-shell fallback"
    pattern = re.compile(rule.group(1) + "$")
    names = [p.stem for p in PAGES if p.stem != "index"]
    assert all(pattern.fullmatch(n) for n in names), [n for n in names if not pattern.fullmatch(n)]
    assert re.search(r'<FilesMatch "\\\.html\$[^"]*">\s*Header set Cache-Control "no-cache, no-store, must-revalidate"', text)


def test_the_sitemap_lists_docs_pages_at_their_bare_address():
    # Both the sitemap and the canonical tags take a page's address from pathOf().
    text = (FRONTEND / "scripts" / "seo_lib.mjs").read_text(encoding="utf-8")
    assert "p.startsWith('/api/docs/') ? p.replace(/\\.html$/, '') : p" in text
    assert "const path = pathOf(file)" in (FRONTEND / "scripts" / "generate_sitemap.mjs").read_text(encoding="utf-8")


def test_every_fetch_of_a_fixed_site_json_file_asks_the_server_first():
    calls = []
    for f in (FRONTEND / "src").rglob("*"):
        if f.suffix not in (".ts", ".tsx"):
            continue
        for m in re.finditer(r"fetch\(\s*(['\"`])(/[^'\"`]*\.json)\1\s*(,\s*\{[^}]*\})?\s*\)", f.read_text(encoding="utf-8")):
            calls.append((f.name, m.group(2), m.group(3) or ""))
    assert len(calls) >= 2, calls
    assert all("cache: 'no-cache'" in options for _, _, options in calls), [c for c in calls if "no-cache" not in c[2]]
