/**
 * Tells Bing (and so Copilot), Yandex, Seznam and Naver which pages changed: https://www.indexnow.org
 * Google does not take part; it reads the sitemap.
 *
 *   node scripts/indexnow.mjs --days 7          list the pages whose sitemap date is within 7 days
 *   node scripts/indexnow.mjs --days 7 --send   submit them (after the upload: the key file must be live)
 *
 * Reads dist/sitemap-pages.xml only. The 41,000 Catalan acts are never sent in bulk.
 */
import { readFileSync } from 'fs';
import { resolve } from 'path';
import { DIST, SITE } from './seo_lib.mjs';

const KEY = 'a781a6437e6abb4236a9809fa539515a';
const args = process.argv.slice(2);
const days = Number(args[args.indexOf('--days') + 1]);
if (!args.includes('--days') || !(days > 0)) { console.error('usage: node scripts/indexnow.mjs --days N [--send]'); process.exit(2); }
const since = new Date(Date.now() - days * 864e5).toISOString().slice(0, 10);
const xml = readFileSync(resolve(DIST, 'sitemap-pages.xml'), 'utf8');
const urlList = [...xml.matchAll(/<loc>(.*?)<\/loc>\s*<lastmod>(.*?)<\/lastmod>/g)].filter((m) => m[2] >= since).map((m) => m[1]);
console.log(urlList.join('\n') + `\n[indexnow] ${urlList.length} pages changed since ${since}`);
if (args.includes('--send') && urlList.length) {
  const keyLocation = `${SITE}/${KEY}.txt`;
  const live = await fetch(keyLocation).then((r) => r.text()).catch(() => '');
  if (live.trim() !== KEY) { console.error(`[indexnow] ${keyLocation} does not hold the key: upload it first`); process.exit(1); }
  const res = await fetch('https://api.indexnow.org/indexnow', { method: 'POST', headers: { 'Content-Type': 'application/json; charset=utf-8' },
    body: JSON.stringify({ host: new URL(SITE).host, key: KEY, keyLocation, urlList }) });
  console.log(`[indexnow] answer ${res.status}`);
  if (!res.ok) { console.error(await res.text()); process.exit(1); }
}
