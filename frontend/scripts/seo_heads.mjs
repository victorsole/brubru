/**
 * Completes the <head> of every public page in dist/, so no page depends on its author remembering:
 * a canonical equal to the address in the sitemap, reciprocal hreflang between language versions,
 * Open Graph tags, and Article + breadcrumb data where a page has no structured data of its own.
 * Also writes /explainers/, the page (in six languages) that links the deep-dives: until
 * 28 Dec 2026 no page of the site linked to them.
 *
 * Adds only what is missing; the one thing it corrects is a canonical that is not the page's address.
 * Runs in build:prerender after snapshot_deep_dives.mjs and before generate_sitemap.mjs.
 */
import { existsSync, mkdirSync, readdirSync, writeFileSync } from 'fs';
import { resolve } from 'path';
import { DIST, SITE, LANGS, htmlFiles, pathOf, isUnlisted, read, headOf, escapeAttr, meta, title, canonicals, lang, isNoindex } from './seo_lib.mjs';

const OG_IMAGE = `${SITE}/assets/brubru_og_image.png`;
const NOT_EXPLAINERS = new Set(['api', 'eucanon', 'guides', 'legislacio-ue-catala', 'explainers']);

/** The language versions of a page: {en: '/x/', ca: '/x/ca.html'} or {en: '/x/en/', ca: '/x/ca/'}. */
function versions(path) {
  const byFile = path.match(/^(.*\/)(?:(?:es|ca|fr|it|nl)(?:\.html)?)?$/);
  const byFolder = path.match(/^(\/[^/]+\/)[a-z]{2}\/$/);
  if (byFolder && LANGS.some((l) => path.endsWith(`/${l}/`))) {
    return Object.fromEntries(LANGS.map((l) => [l, `${byFolder[1]}${l}/`]).filter(([, p]) => existsSync(resolve(DIST, '.' + p, 'index.html'))));
  }
  if (!byFile) return {};
  const base = byFile[1];
  const ext = base === '/api/docs/' ? '' : '.html';
  const found = LANGS.slice(1).filter((l) => existsSync(resolve(DIST, '.' + base, `${l}.html`)));
  return found.length ? Object.fromEntries([['en', base], ...found.map((l) => [l, `${base}${l}${ext}`])]) : {};
}

function complete(file) {
  let html = read(file);
  const path = pathOf(file);
  const url = SITE + path;
  if (isUnlisted(path)) {
    html = html.replace(/\s*<link[^>]*rel=["']canonical["'][^>]*>/gi, '');
    if (!isNoindex(html)) html = html.replace(/<\/head>/i, '  <meta name="robots" content="noindex">\n</head>');
    writeFileSync(file, html);
    return false;
  }
  const add = [];
  const canon = canonicals(html);
  // A page that names ANOTHER page as the original (a copy) keeps saying so.
  const samePage = canon.length === 1 && canon[0].replace(/(index\.html|\/)$/, '') === url.replace(/\/$/, '');
  if (canon.length !== 1 || samePage) {
    html = html.replace(/\s*<link[^>]*rel=["']canonical["'][^>]*>/gi, '');
    add.push(`<link rel="canonical" href="${url}">`);
  }
  const vs = versions(path);
  if (Object.keys(vs).length > 1 && !/hreflang=/i.test(headOf(html))) {
    for (const [l, p] of Object.entries(vs)) add.push(`<link rel="alternate" hreflang="${l}" href="${SITE}${p}">`);
    add.push(`<link rel="alternate" hreflang="x-default" href="${SITE}${vs.en || Object.values(vs)[0]}">`);
  }
  const t = title(html);
  const d = meta(html, 'description');
  const og = { 'og:title': t, 'og:description': d, 'og:url': url, 'og:type': 'article', 'og:site_name': 'Brubru', 'og:image': OG_IMAGE };
  for (const [k, v] of Object.entries(og)) if (v && !meta(html, k)) add.push(`<meta property="${k}" content="${escapeAttr(v)}">`);
  if (!meta(html, 'twitter:card')) add.push('<meta name="twitter:card" content="summary_large_image">');
  if (!/application\/ld\+json/i.test(html)) {
    const org = { '@type': 'Organization', '@id': 'https://beresol.eu/#organization', name: 'Beresol BV', url: 'https://beresol.eu' };
    const reviewed = meta(html, 'brubru:last-reviewed');
    const parent = path.startsWith('/api/') ? ['Brubru API', '/api/'] : isExplainer(path) ? ['Explainers', '/explainers/'] : null;
    const crumbs = [['Brubru', '/'], parent, [t.replace(/ [|·] Brubru.*$/, ''), path]].filter(Boolean);
    const data = { '@context': 'https://schema.org', '@graph': [
      { '@type': 'Article', headline: t.replace(/ [|·] Brubru.*$/, ''), ...(d && { description: d }), inLanguage: lang(html), url, mainEntityOfPage: url,
        image: meta(html, 'og:image') || OG_IMAGE, ...(reviewed && { dateModified: reviewed }), isAccessibleForFree: true, author: org, publisher: org },
      { '@type': 'BreadcrumbList', itemListElement: crumbs.map(([name, p], i) => ({ '@type': 'ListItem', position: i + 1, name, item: SITE + p })) },
    ] };
    add.push(`<script type="application/ld+json">${JSON.stringify(data).replace(/</g, '\\u003c')}</script>`);
  }
  if (add.length) writeFileSync(file, html.replace(/<\/head>/i, () => `  ${add.join('\n  ')}\n</head>`));
  return add.length > 0;
}

const isExplainer = (path) => explainers.some((e) => path.startsWith(`/${e}/`));
/** A deep-dive is a top-level folder with a page in several languages, that is not one of the site's other sections. */
const explainers = readdirSync(DIST, { withFileTypes: true })
  .filter((e) => e.isDirectory() && !NOT_EXPLAINERS.has(e.name) && !isUnlisted(`/${e.name}/`))
  .map((e) => e.name)
  .filter((n) => n === 'rare-diseases' || existsSync(resolve(DIST, n, 'ca.html')) || existsSync(resolve(DIST, n, 'ca', 'index.html')));

const HUB = {
  en: ['New EU laws and proposals, explained', 'Free explainers of new and proposed EU laws: what each text says, who decides, and what changes for you. In six languages.', 'More from Brubru', 'EU Canon: laws in force, explained', 'Knowledge guide library', 'EU legislation in Catalan'],
  es: ['Nuevas leyes y propuestas de la UE, explicadas', 'Explicaciones gratuitas de las leyes nuevas y propuestas de la UE: qué dice cada texto, quién decide y qué cambia para usted. En seis idiomas.', 'Más de Brubru', 'EU Canon: leyes en vigor, explicadas', 'Biblioteca de guías', 'Legislación de la UE en catalán'],
  ca: ['Noves lleis i propostes de la UE, explicades', 'Explicacions gratuïtes de les lleis noves i proposades de la UE: què diu cada text, qui decideix i què canvia per a vosaltres. En sis llengües.', 'Més de Brubru', 'EU Canon: lleis en vigor, explicades', 'Biblioteca de guies', 'Legislació de la UE en català'],
  fr: ["Nouvelles lois et propositions de l'UE, expliquées", "Des explications gratuites des lois nouvelles et proposées de l'UE : ce que dit chaque texte, qui décide et ce qui change pour vous. En six langues.", 'Aussi sur Brubru', 'EU Canon : les lois en vigueur, expliquées', 'Bibliothèque de guides', "Législation de l'UE en catalan"],
  it: ["Nuove leggi e proposte dell'UE, spiegate", "Spiegazioni gratuite delle leggi nuove e proposte dell'UE: che cosa dice ogni testo, chi decide e che cosa cambia per voi. In sei lingue.", 'Altro su Brubru', 'EU Canon: le leggi in vigore, spiegate', 'Biblioteca di guide', "Legislazione dell'UE in catalano"],
  nl: ['Nieuwe EU-wetten en voorstellen, uitgelegd', 'Gratis uitleg bij nieuwe en voorgestelde EU-wetten: wat elke tekst zegt, wie beslist en wat er voor u verandert. In zes talen.', 'Meer van Brubru', 'EU Canon: geldende wetten, uitgelegd', 'Bibliotheek met gidsen', 'EU-wetgeving in het Catalaans'],
};
const NAMES = { en: 'English', es: 'Español', ca: 'Català', fr: 'Français', it: 'Italiano', nl: 'Nederlands' };

function writeHub() {
  const text = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');
  mkdirSync(resolve(DIST, 'explainers'), { recursive: true });
  for (const l of LANGS) {
    const [h1, intro, more, canon, guides, catalan] = HUB[l];
    const items = explainers.map((slug) => {
      const vs = versions(`/${slug}/ca/`)[l] || versions(`/${slug}/`)[l] || versions(`/${slug}/ca/`).en || `/${slug}/`;
      const page = read(resolve(DIST, '.' + vs, vs.endsWith('/') ? 'index.html' : ''));
      return { href: vs, t: title(page).replace(/ [|·] Brubru.*$/, ''), d: meta(page, 'description') };
    }).sort((a, b) => a.t.localeCompare(b.t, l));
    const canonHref = l === 'en' ? '/eucanon/' : `/eucanon/${l}.html`;
    writeFileSync(resolve(DIST, 'explainers', l === 'en' ? 'index.html' : `${l}.html`), `<!doctype html>
<html lang="${l}">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>${text(h1)} | Brubru</title>
  <meta name="description" content="${escapeAttr(intro)}">
  <link rel="icon" type="image/x-icon" href="/assets/favicon.ico">
  <script src="/analytics.js" defer></script>
  <style>
    @font-face { font-family: 'Adobe Caslon Pro'; src: url('/New-Yorker-Font/ACaslonPro-Regular.otf') format('opentype'); font-display: swap; }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: 'Adobe Caslon Pro', Georgia, serif; color: #111827; background: #fff; line-height: 1.6; }
    header, main, footer { max-width: 72rem; margin: 0 auto; padding: 1.5rem 2rem; }
    header { display: flex; flex-wrap: wrap; gap: 1rem 1.5rem; align-items: center; justify-content: space-between; }
    header img { height: 44px; display: block; }
    nav a { display: inline-block; padding: .3rem .4rem; }
    nav a[aria-current] { color: #111827; font-weight: 700; text-decoration: none; }
    h1 { font-size: 2.6rem; line-height: 1.15; margin: 1rem 0 .75rem; }
    h2 { font-size: 1.25rem; line-height: 1.3; margin: 0 0 .5rem; }
    .intro { font-size: 1.15rem; max-width: 46rem; margin: 0 0 2rem; }
    .list { display: grid; grid-template-columns: repeat(3, 1fr); gap: 1.25rem; padding: 0; margin: 0; list-style: none; }
    .list li { border: 1px solid #d1d5db; border-radius: 8px; padding: 1.25rem; }
    .list p { margin: 0; color: #4b5563; }
    a { color: #0563a8; }
    footer { border-top: 1px solid #e5e7eb; margin-top: 2.5rem; }
    footer img { height: 32px; }
    @media (max-width: 1024px) { .list { grid-template-columns: repeat(2, 1fr); } }
    @media (max-width: 767px) { .list { grid-template-columns: 1fr; } h1 { font-size: 1.9rem; } header, main, footer { padding: 1.25rem; } }
  </style>
</head>
<body>
  <header>
    <a href="/"><img src="/assets/brubru_mainlogo.png" alt="Brubru"></a>
    <nav>${LANGS.map((x) => `<a href="/explainers/${x === 'en' ? '' : `${x}.html`}" hreflang="${x}" lang="${x}"${x === l ? ' aria-current="page"' : ''}>${NAMES[x]}</a>`).join('')}</nav>
  </header>
  <main>
    <h1>${text(h1)}</h1>
    <p class="intro">${text(intro)}</p>
    <ul class="list">
${items.map((i) => `      <li><h2><a href="${i.href}">${text(i.t)}</a></h2><p>${text(i.d)}</p></li>`).join('\n')}
    </ul>
  </main>
  <footer>
    <h2>${text(more)}</h2>
    <p><a href="${canonHref}">${text(canon)}</a> · <a href="/guides/">${text(guides)}</a> · <a href="/legislacio-ue-catala/">${text(catalan)}</a></p>
    <a href="https://beresol.eu"><img src="/assets/beresol-logo.png" alt="Beresol"></a>
  </footer>
</body>
</html>
`);
  }
}

writeHub();
const files = htmlFiles();
const changed = files.filter(complete).length;
console.log(`[seo] ${files.length} pages checked, ${changed} completed; /explainers/ links ${explainers.length} deep-dives in ${LANGS.length} languages`);
