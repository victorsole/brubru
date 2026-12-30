/**
 * sitemap generator
 *
 * Walks dist/ for every directory with an index.html and every standalone
 * .html file, and walks data/legislacio-ue-catala/ for the Catalan acquis
 * (uploaded directly to SiteGround, not part of the Vite build).
 *
 * Emits THREE files in dist/:
 *   - sitemap.xml             sitemap index pointing at the two children below
 *   - sitemap-pages.xml       high-value pages (~60 URLs): deep-dives, guides,
 *                             marketing, app routes, Catalan landing, etc.
 *   - sitemap-legislacio.xml  Catalan act pages under /legislacio-ue-catala/<celex>/
 *
 * Splitting keeps the high-value pages fast to crawl + observable in GSC, while
 * the bulk Catalan corpus stays in its own sitemap (so we can detach or filter
 * it later without disturbing the main index).
 *
 * Replaces the hand-edited frontend/public/sitemap.xml. Runs as the last step
 * of `npm run build:prerender`, after pre-rendering and Vite build.
 *
 * Usage:  node scripts/generate_sitemap.mjs
 */

import { existsSync, readdirSync, readFileSync, statSync, writeFileSync } from 'fs';
import { execFileSync } from 'child_process';
import { join, relative, dirname, resolve } from 'path';
import { fileURLToPath } from 'url';
import { htmlFiles, pathOf, isUnlisted, read, canonicals, isNoindex } from './seo_lib.mjs';

const __dirname = dirname(fileURLToPath(import.meta.url));
const DIST = resolve(__dirname, '..', 'dist');
// Gitignored, so a git worktree does not have it: point CATALAN_DIR at the main checkout's copy.
const DATA_CATALAN = process.env.CATALAN_DIR || resolve(__dirname, '..', '..', 'data', 'legislacio-ue-catala');
const SITE = 'https://brubru.beresol.eu';


const ROUTE_META = {
  '/':                              { priority: 1.0, changefreq: 'weekly'  },
  '/about/':                        { priority: 0.8, changefreq: 'monthly' },
  '/api/':                          { priority: 0.9, changefreq: 'weekly'  },
  '/api/try/':                      { priority: 0.8, changefreq: 'weekly'  },
  '/contact/':                      { priority: 0.7, changefreq: 'monthly' },
  '/login/':                        { priority: 0.5, changefreq: 'monthly' },
  '/signup/':                       { priority: 0.6, changefreq: 'monthly' },
  '/privacy/':                      { priority: 0.4, changefreq: 'yearly'  },
  '/terms/':                        { priority: 0.4, changefreq: 'yearly'  },
  '/cookies/':                      { priority: 0.3, changefreq: 'yearly'  },
  '/subprocessors/':                { priority: 0.4, changefreq: 'yearly'  },
  '/procedures/':                   { priority: 0.9, changefreq: 'weekly'  },
  '/guides/':                       { priority: 0.9, changefreq: 'daily'   },
  '/data-architecture/':            { priority: 0.8, changefreq: 'monthly' },
  '/eu-inc/':                       { priority: 0.9, changefreq: 'weekly'  },
  '/industrial-accelerator-act/':   { priority: 0.9, changefreq: 'weekly'  },
  '/digital-networks-act/':         { priority: 0.9, changefreq: 'weekly'  },
  '/biotech-act/':                  { priority: 0.9, changefreq: 'weekly'  },
  '/csam-regulation/':              { priority: 0.9, changefreq: 'weekly'  },
  '/late-payments/':                { priority: 0.9, changefreq: 'weekly'  },
  '/pharma-laws/':                  { priority: 0.8, changefreq: 'weekly'  },
  '/eucanon/':                      { priority: 0.85, changefreq: 'weekly'  },
  '/eucanon/2013-575_crr/':         { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2026-1738_elv/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2024-2754_china_bev_duties/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2020-776_china_egypt_glass_fibre/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2022-433_india_indonesia_stainless_steel/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2019-2175_esas_review/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2016-429_animal_health_law/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2023-1114_mica/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2024-1689_aiact/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2023-1542_batteries/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2024-1781_espr/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2024-1252_crma/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2024-3110_cpr/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2025-2509_toys/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2026-405_detergents/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2026-1778_dpp_registry/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2026-1744_aiomnibus/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2024-2847_cra/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2019-881_csa/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2025-38_cybersolidarity/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2026-1736_dpp_standards/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2026-2_unsold_disclosure/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2026-296_unsold_ban/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2011-1007_textile_labelling/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/digital-product-passport/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2025-500_morocco_aluminium_wheels/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2017-625_official_controls/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2021-2011_optical_fibre_cables/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2004-726_ema/':                   { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2000-141_orphan/':                { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2014-536_ctr/':                   { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2007-1394_atmp/':                 { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2006-1901_paediatric/':           { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2001-83_community_code/':         { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2004-24_herbal/':                 { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2010-84_pharmacovigilance/':      { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2011-62_falsified_medicines/':    { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2012-26_pv_amend/':               { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2018-1972_eecc/':            { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2009-138_solvency2/':        { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2014-65_mifid2/':            { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2018-859_amazon_state_aid/':     { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2017-1283_apple_state_aid/':     { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2023-1683_la_rochelle_airport/': { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2016-633_nimes_airport/':        { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2025-1963_cineca/':              { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2020-1412_tirrenia/':            { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2016-679_gdpr/':                 { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2022-2065_dsa/':                 { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2022-1925_dma/':                 { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2022-2555_nis2/':                { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2023-956_cbam/':                 { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2022-2554_dora/':                { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2025-327_ehds/':                 { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2025-40_ppwr/':                  { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2025-1892_wfd_textiles/':        { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2022-2464_csrd/':                { priority: 0.9, changefreq: 'monthly' },
  '/eucanon/2024-1760_csddd/':               { priority: 0.9, changefreq: 'monthly' },
  '/legislacio-ue-catala/':         { priority: 0.9, changefreq: 'daily'   },
};

const DEEP_DIVE_DIRS = [
  'eu-inc', 'industrial-accelerator-act', 'digital-networks-act',
  'biotech-act', 'csam-regulation', 'late-payments', 'pharma-laws',
];

function metaFor(urlPath) {
  if (ROUTE_META[urlPath]) return ROUTE_META[urlPath];
  if (urlPath.startsWith('/legislacio-ue-catala/')) {
    return { priority: 0.6, changefreq: 'monthly' };
  }
  if (urlPath.startsWith('/eucanon/')) {
    return { priority: 0.8, changefreq: 'monthly' };
  }
  const langMatch = urlPath.match(/^\/([^/]+)\/([a-z]{2})\.html$/);
  if (langMatch && DEEP_DIVE_DIRS.includes(langMatch[1])) {
    return { priority: 0.7, changefreq: 'weekly' };
  }
  if (urlPath.startsWith('/api/docs/')) {
    return { priority: 0.7, changefreq: 'monthly' };
  }
  if (urlPath.startsWith('/analytics/')) {
    return { priority: 0.6, changefreq: 'monthly' };
  }
  return { priority: 0.7, changefreq: 'monthly' };
}

/** Every public page of dist/ that names itself as the original. App routes (/main, ...) are an empty shell: not listed. */
function addPages(urls) {
  for (const file of htmlFiles()) {
    const path = pathOf(file);
    if (isUnlisted(path)) continue;
    const html = read(file);
    if (!isNoindex(html) && canonicals(html)[0] === SITE + path) urls.add(path);
  }
}

/** Date of the last commit that changed each file under frontend/public/. A date that moves on every build teaches crawlers to ignore it. */
function commitDates() {
  const log = execFileSync('git', ['log', '--format=@%cs', '--name-only', '--relative', '--', 'public'], { cwd: resolve(__dirname, '..'), maxBuffer: 1 << 28 }).toString();
  const dates = new Map();
  let day = '';
  for (const line of log.split('\n')) {
    if (line.startsWith('@')) day = line.slice(1);
    else if (line && !dates.has(line)) dates.set(line, day);
  }
  return dates;
}
const DATES = commitDates();
const CATALAN_DATES = new Map();

function lastmod(path) {
  if (CATALAN_DATES.has(path)) return CATALAN_DATES.get(path);
  const base = `public${path}`;
  // A language file made at build time (/x/ca.html) changes with the page it is made from.
  return DATES.get(path.endsWith('/') ? `${base}index.html` : base) || DATES.get(`${base}.html`) || DATES.get(`${dirname(base)}/index.html`);
}

function walkCatalanData(urls) {
  let entries;
  try {
    entries = readdirSync(DATA_CATALAN, { withFileTypes: true });
  } catch (err) {
    console.log(`[sitemap] data/legislacio-ue-catala/ not found, skipping (${err.code || err.message})`);
    return 0;
  }
  let added = 0;
  for (const entry of entries) {
    if (!entry.isDirectory()) continue;
    if (/^[._]| |-softcatala$/.test(entry.name)) continue;
    const indexPath = join(DATA_CATALAN, entry.name, 'index.html');
    try {
      if (statSync(indexPath).isFile()) {
        const path = `/legislacio-ue-catala/${entry.name}/`;
        urls.add(path);
        CATALAN_DATES.set(path, statSync(indexPath).mtime.toISOString().slice(0, 10));
        added++;
      }
    } catch { /* no index */ }
  }
  // The daily Official Journal job publishes acts that are not in this folder. Refresh the list first:
  // python3.12 backend/scripts/export_live_catalan_ids.py
  const list = resolve(DATA_CATALAN, '..', 'catalan_live_ids.tsv');
  if (!existsSync(list)) {
    console.warn('[sitemap] WARNING data/catalan_live_ids.tsv not found: acts published by the daily job are left out');
    return added;
  }
  const ageDays = (Date.now() - statSync(list).mtimeMs) / 86400000;
  if (ageDays > 7) console.warn(`[sitemap] WARNING catalan_live_ids.tsv is ${Math.round(ageDays)} days old: run export_live_catalan_ids.py`);
  for (const line of readFileSync(list, 'utf-8').split('\n').filter(Boolean)) {
    const [act, day] = line.split('\t');
    const path = `/legislacio-ue-catala/${act}/`;
    if (urls.has(path)) continue;
    urls.add(path);
    CATALAN_DATES.set(path, day);
    added++;
  }
  return added;
}

function buildUrlset(urlPaths) {
  const lines = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
  ];
  for (const url of urlPaths) {
    const m = metaFor(url);
    lines.push('  <url>');
    lines.push(`    <loc>${SITE}${url}</loc>`);
    if (lastmod(url)) lines.push(`    <lastmod>${lastmod(url)}</lastmod>`);
    lines.push(`    <changefreq>${m.changefreq}</changefreq>`);
    lines.push(`    <priority>${m.priority.toFixed(1)}</priority>`);
    lines.push('  </url>');
  }
  lines.push('</urlset>');
  return lines.join('\n') + '\n';
}

function buildSitemapIndex(children) {
  const lines = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
  ];
  for (const [name, urls] of children) {
    lines.push('  <sitemap>');
    lines.push(`    <loc>${SITE}/${name}</loc>`);
    const newest = urls.map(lastmod).filter(Boolean).sort().pop();
    if (newest) lines.push(`    <lastmod>${newest}</lastmod>`);
    lines.push('  </sitemap>');
  }
  lines.push('</sitemapindex>');
  return lines.join('\n') + '\n';
}

function isCatalanAct(urlPath) {
  // /legislacio-ue-catala/<celex>/  (NOT the bare landing /legislacio-ue-catala/)
  return /^\/legislacio-ue-catala\/[^/]+\/$/.test(urlPath)
    && urlPath !== '/legislacio-ue-catala/';
}

function main() {
  const urls = new Set();
  addPages(urls);
  urls.add('/legislacio-ue-catala/');
  const catalanAdded = walkCatalanData(urls);

  const sorted = [...urls].sort();
  const pages = sorted.filter((u) => !isCatalanAct(u));
  const acts = sorted.filter((u) => isCatalanAct(u));

  writeFileSync(join(DIST, 'sitemap-pages.xml'), buildUrlset(pages), 'utf-8');
  // Without the corpus this file would list no act, and uploading it would drop 41,000 pages from the sitemap.
  if (!acts.length) {
    console.error('[sitemap] No Catalan act found: set CATALAN_DIR to data/legislacio-ue-catala of the main checkout.');
    process.exit(1);
  }
  writeFileSync(join(DIST, 'sitemap-legislacio.xml'), buildUrlset(acts), 'utf-8');
  writeFileSync(
    join(DIST, 'sitemap.xml'),
    buildSitemapIndex([['sitemap-pages.xml', pages], ['sitemap-legislacio.xml', acts]]),
    'utf-8',
  );

  console.log(`[sitemap] Wrote sitemap.xml (index)`);
  console.log(`[sitemap]   sitemap-pages.xml: ${pages.length} URLs`);
  console.log(`[sitemap]   sitemap-legislacio.xml: ${acts.length} URLs`);
  console.log(`[sitemap]   total: ${sorted.length} URLs (+${catalanAdded} from data/legislacio-ue-catala/)`);
}

main();
