/**
 * Completes the <head> of every public page in dist/, so no page depends on its author remembering:
 * a canonical equal to the address in the sitemap, reciprocal hreflang between language versions,
 * Open Graph tags, and Article + breadcrumb data where a page has no structured data of its own.
 * Also lightens images, repairs links to index.html, marks up FAQs (improve), and writes /explainers/, the page (in six languages) that links the deep-dives: until
 * 28 Dec 2026 no page of the site linked to them.
 *
 * In the head it adds only what is missing, and corrects a canonical that is not the page's address.
 * Runs in build:prerender after snapshot_deep_dives.mjs and before generate_sitemap.mjs.
 */
import { existsSync, mkdirSync, readdirSync, writeFileSync } from 'fs';
import { resolve } from 'path';
import { DIST, SITE, LANGS, htmlFiles, pathOf, isUnlisted, read, headOf, decode, escapeAttr, meta, title, canonicals, lang, isNoindex } from './seo_lib.mjs';
import { WITHOUT_BOX, addBox, betterTitle, legislationOf, lawOf, listOf, questionsOf } from './law_facts.mjs';
import { hasLinks, linksOf } from './law_links.mjs';

const OG_IMAGE = `${SITE}/assets/brubru_og_image.png`;
const NOT_EXPLAINERS = new Set(['api', 'eucanon', 'guides', 'legislacio-ue-catala', 'explainers', 'procedures']);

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

const MORE = {
  en: ['More EU law explained', 'New laws and proposals', 'Laws in force', 'Guide library'], es: ['Más leyes de la UE explicadas', 'Leyes nuevas y propuestas', 'Leyes en vigor', 'Biblioteca de guías'],
  ca: ['Més lleis de la UE explicades', 'Lleis noves i propostes', 'Lleis en vigor', 'Biblioteca de guies'], fr: ["D'autres lois de l'UE expliquées", 'Nouvelles lois et propositions', 'Lois en vigueur', 'Bibliothèque de guides'],
  it: ["Altre leggi dell'UE spiegate", 'Nuove leggi e proposte', 'Leggi in vigore', 'Biblioteca di guide'], nl: ['Meer EU-wetten uitgelegd', 'Nieuwe wetten en voorstellen', 'Geldende wetten', 'Bibliotheek met gidsen'],
};

/** A description Google can show whole: ends at a sentence or a clause, never in the middle of one. */
function shorten(d, max = 160) {
  if (d.length <= max) return d;
  const cut = d.slice(0, max);
  const sentence = Math.max(cut.lastIndexOf('. '), cut.lastIndexOf('? '));
  if (sentence >= 90) return cut.slice(0, sentence + 1);
  let end = Math.max(cut.lastIndexOf(', '), cut.lastIndexOf('; '));
  // Not inside brackets, nor inside a number such as "1, 2".
  while (end > 80 && cut.slice(0, end).split('(').length > cut.slice(0, end).split(')').length) end = Math.max(cut.lastIndexOf(', ', end - 1), cut.lastIndexOf('; ', end - 1));
  if (end > 80) return `${cut.slice(0, end)}.`;
  // No early comma: stop at a colon when enough is said before it, else at a whole word, so the topic stays.
  const colon = cut.lastIndexOf(': ');
  if (colon >= 95) return `${cut.slice(0, colon).trimEnd()}.`;
  return `${cut.slice(0, cut.lastIndexOf(' ', max - 1)).replace(/[\s,;:(]+$/, '')}…`;
}

/** Questions and answers a page shows under its FAQ heading, in either of the two forms our pages use. */
function faqOf(html) {
  const text = (x) => decode(x.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').replace(/ ([.,;:!?)])/g, '$1').trim();
  const start = html.search(/<section[^>]*id=["']faq["']/i);
  if (start < 0) return [];
  const block = html.slice(start, start + html.slice(start).search(/<\/section>/i));
  const found = [...block.matchAll(/<div class="card__title">([\s\S]*?)<\/div>\s*((?:<(p|ul)[^>]*>[\s\S]*?<\/\3>\s*)+)/g), ...block.matchAll(/<summary[^>]*>([\s\S]*?)<\/summary>([\s\S]*?)<\/details>/g)];
  return found.map((m) => [text(m[1]), text(m[2])]).filter(([q, a]) => q.endsWith('?') && a.length > 20);
}

/** What makes a page lighter, better linked and easier to quote. The source files stay as their authors wrote them. */
function improve(html, path) {
  // The logos were 1.2 to 1.3 MB files shown 40 pixels high, on every page.
  html = html.replace(/(\ssrc=["'][^"']*\/assets\/(?:carousel\/(?=brubru_mainlogo))?)(brubru_mainlogo|beresol-logo|brubru_icon)\.png/g, '$1$2.webp')
    .replace(/(\ssrc=["'][^"']*\/assets\/)brubru-logo\.png/g, '$1brubru_mainlogo.webp')
    .replace(/<link[^>]*rel=["'][^"']*icon["'][^>]*>/g, (tag) => tag.replace(/(brubru_icon|brubru_mainlogo)\.png/, 'brubru_icon_96.png'));
  // One address per page: Google counted /x/ and /x/index.html as two.
  html = html.replace(/(<a\b[^>]*\shref=["'])((?:https:\/\/brubru\.beresol\.eu)?[^"':]*?)index\.html(?=[#"'])/g, (_, a, base) => a + (base || './'))
    .replace(/(<option\b[^>]*\svalue=["'])((?:https:\/\/brubru\.beresol\.eu)?[^"':]*?)index\.html(?=["'])/g, (_, a, base) => a + (base || './'));
  if (isUnlisted(path)) return html;
  // The homepage's first picture is the still of its video: ask for it first.
  if (path === '/' && !html.includes('rel="preload"')) html = html.replace(/<\/title>/i, '</title>\n    <link rel="preload" as="image" href="/assets/jubelpark_poster.webp" fetchpriority="high">');
  // Google shows about 60 characters, and the site's name on its own line: a long title does not need it at the end.
  html = html.replace(/<title>([\s\S]*?)<\/title>/i, (tag, t) => (decode(t).trim().length > 65 ? `<title>${t.trim().replace(/\s+[|\-·]\s+Brubru[^|·]*$/, '')}</title>` : tag));
  const d = meta(html, 'description');
  const short = shorten(d);
  if (short !== d) html = html.replace(/<meta[^>]*name=["']description["'][^>]*>/i, () => `<meta name="description" content="${escapeAttr(short)}">`);
  // A law page opens with what people ask first: its name, its number, whether it is in force (law_facts.mjs).
  const law = lawOf(path) && !html.includes('data-law-facts');
  const l = lang(html);
  const boxed = law && ![...WITHOUT_BOX].some((x) => path.startsWith(x));
  if (boxed) html = addBox(html, path, l);
  const asked = boxed ? questionsOf(path, l) : [];
  const asData = (list) => list.map(([q, a]) => ({ '@type': 'Question', name: q, acceptedAnswer: { '@type': 'Answer', text: a } }));
  const put = (data) => `<script type="application/ld+json">${JSON.stringify(data).replace(/</g, '\\u003c')}</script>`;
  let own = false;
  // One list of questions per page: ours join the page's own.
  html = html.replace(/<script[^>]*application\/ld\+json[^>]*>([\s\S]*?)<\/script>/gi, (tag, json) => {
    if (own || !/"FAQPage"/.test(json)) return tag;
    const data = JSON.parse(json);
    const faqPage = [data, ...(data['@graph'] || []), ...(Array.isArray(data) ? data : [])].find((x) => x['@type'] === 'FAQPage');
    if (!faqPage) throw new Error(`${path}: a FAQPage in a form this script does not know`);
    own = true;
    if (!asked.length) return tag;
    faqPage.mainEntity = [...asData(asked), ...[].concat(faqPage.mainEntity)];
    return put(data);
  });
  const faq = own ? [] : [...asked, ...faqOf(html)];
  if (!own && faq.length > (asked.length ? 0 : 1)) html = html.replace(/<\/head>/i, () => `  ${put({ '@context': 'https://schema.org', '@type': 'FAQPage', inLanguage: l, mainEntity: asData(faq) })}\n</head>`);
  if (law) {
    if (!/"@type"\s*:\s*"Legislation"/.test(html)) html = html.replace(/<\/head>/i, () => `  ${legislationOf(path, l, SITE + path).map(put).join('\n  ')}\n</head>`);
    const better = betterTitle(html, path, l);
    if (better) {
      html = html.replace(/<title>[\s\S]*?<\/title>/i, () => `<title>${escapeAttr(better)}</title>`)
        .replace(/(<meta[^>]*(?:property|name)=["'](?:og|twitter):title["'][^>]*content=)(?:"[^"]*"|'[^']*')/gi, (_, a) => `${a}"${escapeAttr(better)}"`);
    }
  }
  const page = path.replace(/(?<=\/)(?:en|es|ca|fr|it|nl)(?:\.html|\/)$/, '');
  if (hasLinks(page) && !html.includes('data-law-links')) {
    const home = (p) => { const v = versions(p); return Object.keys(v).length ? v : versions(`${p}en/`); };
    const at = html.lastIndexOf('<footer');
    if (at > 0) html = html.slice(0, at) + linksOf(page, l, versions(path), home) + html.slice(at);
  }
  const reads = isExplainer(path) || /^\/eucanon\/[^/]+\//.test(path);
  if (reads && MORE[l] && !html.includes('data-more-law')) {
    const [name, a, b, c] = MORE[l];
    const file = l === 'en' ? '' : `${l}.html`;
    const nav = `<nav data-more-law aria-label="${escapeAttr(name)}" style="padding:1.5rem 1.25rem;text-align:center;line-height:2;background:#fff;color:#111827"><strong>${name}:</strong> `
      + [[`/explainers/${file}`, a], [`/eucanon/${file}`, b], ['/guides/', c]].map(([h, t]) => `<a href="${h}" style="color:#0563a8;margin:0 .5rem;display:inline-block">${t}</a>`).join('') + '</nav>\n';
    const at = html.lastIndexOf('<footer');
    if (at > 0) html = html.slice(0, at) + nav + html.slice(at);
  }
  return html;
}

function complete(file) {
  const path = pathOf(file);
  const url = SITE + path;
  const before = read(file);
  let html = improve(before, path);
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
  // A law page describes the law (its publisher is the EU), so it also needs to say who wrote the page itself.
  const data = [...html.matchAll(/<script[^>]*application\/ld\+json[^>]*>([\s\S]*?)<\/script>/gi)].map((m) => m[1]).join('\n');
  if (!data || (path.startsWith('/eucanon/') && !/beresol\.eu\/#organization|"(Article|WebPage)"/.test(data))) {
    const org = { '@type': 'Organization', '@id': 'https://beresol.eu/#organization', name: 'Beresol BV', url: 'https://beresol.eu' };
    const reviewed = meta(html, 'brubru:last-reviewed') || (data.match(/"dateModified"\s*:\s*"(\d{4}-\d\d-\d\d)/) || [])[1];
    const parent = path.startsWith('/api/') ? ['Brubru API', '/api/'] : /^\/eucanon\/./.test(path) ? ['EU Canon', '/eucanon/'] : isExplainer(path) ? ['Explainers', '/explainers/'] : null;
    const crumbs = [['Brubru', '/'], parent, [t.replace(/ [|·] Brubru.*$/, ''), path]].filter(Boolean);
    const graph = { '@context': 'https://schema.org', '@graph': [
      { '@type': 'Article', headline: t.replace(/ [|·] Brubru.*$/, ''), ...(d && { description: d }), inLanguage: lang(html), url, mainEntityOfPage: url,
        image: meta(html, 'og:image') || OG_IMAGE, ...(reviewed && { dateModified: reviewed }), isAccessibleForFree: true, author: org, publisher: org },
      { '@type': 'BreadcrumbList', itemListElement: crumbs.map(([name, p], i) => ({ '@type': 'ListItem', position: i + 1, name, item: SITE + p })) },
    ] };
    add.push(`<script type="application/ld+json">${JSON.stringify(graph).replace(/</g, '\\u003c')}</script>`);
  }
  if (add.length) html = html.replace(/<\/head>/i, () => `  ${add.join('\n  ')}\n</head>`);
  if (html !== before) writeFileSync(file, html);
  return html !== before;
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
const PROCEDURES = {"en": "EU legislative procedures: status and timeline", "es": "Procedimientos legislativos de la UE: estado y calendario (en inglés)", "ca": "Procediments legislatius de la UE: estat i calendari (en anglès)", "fr": "Procédures législatives de l'UE : état et calendrier (en anglais)", "it": "Procedure legislative dell'UE: stato e calendario (in inglese)", "nl": "EU-wetgevingsprocedures: stand van zaken en tijdlijn (in het Engels)"};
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
    .canon-title { font-size: 1.6rem; margin: 2.5rem 0 1rem; }
    .laws { columns: 2; column-gap: 2rem; padding: 0; margin: 0; list-style: none; }
    .laws li { break-inside: avoid; padding: .3rem 0; }
    .laws span { color: #4b5563; font-size: .9rem; display: block; }
    footer { border-top: 1px solid #e5e7eb; margin-top: 2.5rem; }
    footer img { height: 32px; }
    @media (max-width: 1024px) { .list { grid-template-columns: repeat(2, 1fr); } }
    @media (max-width: 767px) { .laws { columns: 1; } .list { grid-template-columns: 1fr; } h1 { font-size: 1.9rem; } header, main, footer { padding: 1.25rem; } }
  </style>
</head>
<body>
  <header>
    <a href="/"><img src="/assets/brubru_mainlogo.webp" width="44" height="44" alt="Brubru"></a>
    <nav>${LANGS.map((x) => `<a href="/explainers/${x === 'en' ? '' : `${x}.html`}" hreflang="${x}" lang="${x}"${x === l ? ' aria-current="page"' : ''}>${NAMES[x]}</a>`).join('')}</nav>
  </header>
  <main>
    <h1>${text(h1)}</h1>
    <p class="intro">${text(intro)}</p>
    <ul class="list">
${items.map((i) => `      <li><h2><a href="${i.href}">${text(i.t)}</a></h2><p>${text(i.d)}</p></li>`).join('\n')}
    </ul>
    <h2 class="canon-title"><a href="${canonHref}">${text(canon)}</a></h2>
    <ul class="laws">
${listOf(l, true).map((x) => `      <li><a href="${x.path}${l === 'en' ? '' : `${l}.html`}">${text(x.name)}</a> <span>${text(x.number)}</span></li>`).join('\n')}
    </ul>
  </main>
  <footer>
    <h2>${text(more)}</h2>
    <p><a href="${canonHref}">${text(canon)}</a> · <a href="/procedures/">${text(PROCEDURES[l])}</a> · <a href="/guides/">${text(guides)}</a> · <a href="/legislacio-ue-catala/">${text(catalan)}</a></p>
    <a href="https://beresol.eu"><img src="/assets/beresol-logo.webp" width="32" height="32" alt="Beresol"></a>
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
