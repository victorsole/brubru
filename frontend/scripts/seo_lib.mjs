/** What the SEO build steps share: which pages are public, and the one address each is served at. */
import { readdirSync, readFileSync } from 'fs';
import { join, relative, resolve, dirname } from 'path';
import { fileURLToPath } from 'url';

export const FRONTEND = resolve(dirname(fileURLToPath(import.meta.url)), '..');
export const DIST = resolve(FRONTEND, 'dist');
export const SITE = 'https://brubru.beresol.eu';
export const LANGS = ['en', 'es', 'ca', 'fr', 'it', 'nl'];

// Pages written for one client or one application: reachable by link, not for search.
// "-softcatala" is the engine test that produced a second copy of one act.
const UNLISTED = /^\/(efpia|terraqui|innoviris|clients)\/|-softcatala\/$/;
const SHELLS = new Set(['/app.html', '/404.html']);

/** Every .html file of dist/, without build leftovers and macOS duplicates ("foo 2.html"). */
export function htmlFiles(dir = DIST, out = []) {
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    if (/^[._]| /.test(e.name) || e.name === 'assets' || e.name === 'New-Yorker-Font') continue;
    const full = join(dir, e.name);
    if (e.isDirectory()) htmlFiles(full, out);
    else if (e.name.endsWith('.html')) out.push(full);
  }
  return out;
}

/** The address a file is served at: folders end in a slash, API docs pages have no .html (register O284). */
export function pathOf(file) {
  const p = '/' + relative(DIST, file).split('\\').join('/');
  if (p.endsWith('/index.html')) return p.slice(0, -'index.html'.length);
  return p.startsWith('/api/docs/') ? p.replace(/\.html$/, '') : p;
}

export const isUnlisted = (path) => SHELLS.has(path) || UNLISTED.test(path);

export const read = (f) => readFileSync(f, 'utf8');
export const headOf = (html) => html.slice(0, Math.max(0, html.search(/<\/head>/i)));
export const decode = (s) => s.replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(+n)).replace(/&#x([0-9a-f]+);/gi, (_, n) => String.fromCodePoint(parseInt(n, 16)))
  .replace(/&([a-z])(acute|grave|circ|uml|tilde|cedil);/gi, (_, l, m) => (l + { acute: '\u0301', grave: '\u0300', circ: '\u0302', uml: '\u0308', tilde: '\u0303', cedil: '\u0327' }[m.toLowerCase()]).normalize('NFC'))
  .replace(/&(rsquo|lsquo|rdquo|ldquo|hellip|mdash|rarr);/g, (_, n) => ({ rsquo: '\u2019', lsquo: '\u2018', rdquo: '\u201d', ldquo: '\u201c', hellip: '\u2026', mdash: '\u2014', rarr: '\u2192' })[n])
  .replace(/&(quot|apos|lt|gt|nbsp|middot|ndash|eacute|amp);/g, (_, n) => ({ quot: '"', apos: "'", lt: '<', gt: '>', nbsp: ' ', middot: '·', ndash: '–', eacute: 'é', amp: '&' })[n]);
export const escapeAttr = (s) => s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
const tidy = (s) => decode(s).replace(/\s+/g, ' ').trim();

export function meta(html, key) {
  const tag = headOf(html).match(new RegExp(`<meta[^>]*(?:name|property)=["']${key}["'][^>]*>`, 'i'));
  const val = tag && tag[0].match(/content=(?:"([^"]*)"|'([^']*)')/i);
  return val ? tidy(val[1] ?? val[2]) : '';
}
export const title = (html) => tidy((headOf(html).match(/<title[^>]*>([\s\S]*?)<\/title>/i) || [])[1] || '');
export const canonicals = (html) => [...headOf(html).matchAll(/<link[^>]*rel=["']canonical["'][^>]*>/gi)].map((m) => (m[0].match(/href=["']([^"']*)/i) || [])[1]);
export const lang = (html) => ((html.match(/<html[^>]*\blang=["']([a-z]{2})/i) || [])[1] || 'en').toLowerCase();
export const isNoindex = (html) => /noindex/i.test(meta(html, 'robots'));
