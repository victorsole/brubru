/**
 * Fails the build when dist/ has a fault that hides a page from search engines or AI crawlers.
 * Every rule is a fault found live on 28 Dec 2026. Last step of build:prerender.
 */
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, statSync } from 'fs';
import { resolve } from 'path';
import { DIST, FRONTEND, SITE, htmlFiles, pathOf, isUnlisted, read, headOf, meta, title, canonicals, isNoindex, lang } from './seo_lib.mjs';
import { WITHOUT_BOX, lawOf } from './law_facts.mjs';
import { hasLinks, withoutTheme } from './law_links.mjs';

const faults = [], warnings = [];
faults.push(...withoutTheme());
const htaccess = readFileSync(resolve(DIST, '.htaccess'), 'utf8');
const list = (htaccess.match(/RewriteRule \^\((about\|[^)]*)\)/) || [])[1]?.split('|') || [];
const routes = [...readFileSync(resolve(FRONTEND, 'src/App.tsx'), 'utf8').matchAll(/path="\/([^"]+)"/g)].map((m) => m[1]);
for (const r of routes) if (!list.includes(r) && !/^(auth|claim)\//.test(r)) faults.push(`/${r} is a route of App.tsx but not in .htaccess: it would answer 404`);
const redirects = [...htaccess.matchAll(/RewriteRule (\S+) \S+ \[R=/g)].map((m) => new RegExp(m[1]));

const sitemap = new Set([...(read(resolve(DIST, 'sitemap-pages.xml'))).matchAll(/<loc>(.*?)<\/loc>/g)].map((m) => m[1].replace(SITE, '')));
const laws = read(resolve(DIST, 'sitemap-legislacio.xml'));
if ((laws.match(/<loc>/g) || []).length > 49000) faults.push('sitemap-legislacio.xml is at the 50,000-address limit: split it');
const NOT_ONE_LAW = new Set(['/eucanon/digital-product-passport/', '/rare-diseases/']);
const linked = new Set(), titles = new Map(), dead = new Map(), heavy = new Map();
// Client logos and a photo are only on the server and on Victor's computer (.gitignore: the repository is public).
const keptOutOfGit = (f) => { try { execFileSync('git', ['check-ignore', '-q', f.replace(DIST, 'public')], { cwd: FRONTEND }); return true; } catch { return false; } };
const isFile = (p) => { try { return statSync(p).isFile(); } catch { return false; } };
function resolves(p) {
  const f = resolve(DIST, '.' + decodeURIComponent(p));
  return isFile(f) || existsSync(resolve(f, 'index.html')) || isFile(`${f}.html`) || list.includes(p.replace(/^\/|\/$/g, '')) || /^\/(auth|claim|legislacio-ue-catala)\//.test(p)
    || redirects.some((r) => r.test(p.slice(1)));
}
for (const file of htmlFiles()) {
  const path = pathOf(file), html = read(file);
  if (/<script[^>]*src="https:\/\/(t\.contentsquare\.net|www\.clarity\.ms)/.test(html)) faults.push(`${path} loads a tracker before consent`);
  const body = html.replace(/<script[\s\S]*?<\/script>/gi, '');
  for (const [, href] of body.matchAll(/<a\b[^>]*\bhref=["']([^"'#]+)/gi)) {
    let u; try { u = new URL(href.replace(/&amp;/g, '&'), SITE + path); } catch { continue; }
    if (u.origin !== SITE) continue;
    linked.add(u.pathname.replace(/index\.html$/, ''));
    if (!resolves(u.pathname)) dead.set(u.pathname, [...(dead.get(u.pathname) || []), path]);
  }
  if (isUnlisted(path) || isNoindex(html)) { if (sitemap.has(path)) faults.push(`${path} is noindex but in the sitemap`); continue; }
  if (/<a\b[^>]*\shref=["'](?:https:\/\/brubru\.beresol\.eu)?[^"':]*index\.html[#"']/i.test(body)) faults.push(`${path} links to an index.html address: Google counts it as a second page`);
  if (/<option\b[^>]*\svalue=["'][^"':]*index\.html["']/i.test(body)) faults.push(`${path} has a language menu that opens an index.html address`);
  if (hasLinks(path.replace(/(?<=\/)(?:en|es|ca|fr|it|nl)(?:\.html|\/)$/, '')) && !html.includes('data-law-links')) faults.push(`${path} has no links to related laws and other languages (law_links.mjs)`);
  for (const [, src] of body.matchAll(/<img\b[^>]*\ssrc=["']([^"':?#]+)(?=["'?#])/gi)) {
    const f = src.startsWith('/') ? resolve(DIST, '.' + src) : resolve(file, '..', src);
    if (!isFile(f)) (keptOutOfGit(f) ? warnings : faults).push(`${path} shows an image that is not in this build: ${src}`);
    else if (statSync(f).size > 600_000) heavy.set(src, (heavy.get(src) || 0) + 1);
  }
  const canon = canonicals(html);
  if (canon.length !== 1) faults.push(`${path} has ${canon.length} canonicals`);
  else if (canon[0] !== SITE + path) { if (sitemap.has(path)) faults.push(`${path} is in the sitemap but names ${canon[0]} as the original`); continue; }
  if (!sitemap.has(path) && !laws.includes(`${SITE}${path}<`)) faults.push(`${path} is public but not in the sitemap`);
  // Every law page says its name, its number and whether it is in force (29 Dec 2026).
  const lawPage = /^\/eucanon\/[^/]+\/$/.test(path) || (/^\/[a-z0-9-]+\/$/.test(path) && /class="hero|deep dive/i.test(html) && existsSync(resolve(file, '../ca.html')) && !/^\/(eucanon|explainers|mcp|api|about|terms|privacy|cookies|contact|subprocessors)\/$/.test(path));
  if (lawPage && !NOT_ONE_LAW.has(path) && !WITHOUT_BOX.has(path) && !html.includes('data-law-facts')) faults.push(lawOf(path) ? `${path} lost its essentials box` : `${path} has no line in scripts/law_names.txt: add one and run backend/scripts/build_law_facts.py`);
  // A procedure moves: a page read at the Observatory long ago may state an old status.
  const readOn = path.startsWith('/procedures/2') && meta(html, 'brubru:last-reviewed');
  if (readOn && Date.now() - Date.parse(readOn) > 14 * 864e5) warnings.push(`${path} was read at the Observatory on ${readOn}: rebuild with backend/scripts/build_procedure_pages.py`);
  const t = title(html);
  if (!t) faults.push(`${path} has no title`);
  const said = `${lang(html)} ${t}`;   // "MiFID II: Directiva 2014/65/UE" is right in Spanish and in Catalan
  titles.set(said, [...(titles.get(said) || []), path]);
  if (!/application\/ld\+json/i.test(html)) faults.push(`${path} has no structured data`);
  for (const k of ['og:image', 'og:title']) if (!meta(html, k)) faults.push(`${path} has no ${k}`);
  if (!meta(html, 'description')) warnings.push(`${path} has no description`);
  if (meta(html, 'description').length > 160) warnings.push(`${path} has a description of ${meta(html, 'description').length} characters (160 at most)`);
  if (!/<h1[\s>]/i.test(html)) warnings.push(`${path} has no h1`);
}
for (const [t, ps] of titles) if (ps.length > 1) faults.push(`same title on ${ps.length} pages: "${t}" ${ps.slice(0, 3).join(' ')}`);
for (const [p, from] of dead) faults.push(`dead link ${p} on ${from.length} page(s), e.g. ${from[0]}`);
for (const p of sitemap) if (!linked.has(p) && !linked.has(p.replace(/\/$/, ''))) warnings.push(`no page links to ${p}`);
for (const [src, n] of heavy) warnings.push(`image over 600 KB on ${n} page(s): ${src}`);
const llms = read(resolve(DIST, 'llms.txt'));
for (const [, p] of llms.matchAll(/https:\/\/brubru\.beresol\.eu(\/[^\s)`;,#]*)/g)) if (!resolves(p.replace(/\.$/, '')) && !p.startsWith('/.well-known/')) faults.push(`llms.txt links to ${p}, which does not exist`);
for (const p of sitemap) if (/^\/[^/]+\/$/.test(p) && !llms.includes(SITE + p.slice(0, -1))) warnings.push(`llms.txt does not mention ${p}`);

for (const w of warnings) console.log(`[WARN] ${w}`);
for (const f of faults) console.error(`[ERROR] ${f}`);
console.log(`[seo] ${sitemap.size} pages in the sitemap, ${faults.length} faults, ${warnings.length} warnings`);
process.exit(faults.length ? 1 : 0);
