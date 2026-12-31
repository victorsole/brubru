/**
 * Plain links on every law page (Canon and deep-dives): its other languages, and laws on the same subject.
 * Until 31 Dec 2026 288 of 414 Canon pages were linked from two pages only: the languages were a dropdown,
 * which search engines do not follow, and 61 of 69 laws named no other law. Google read them and left them out.
 * A new law page needs a place in THEMES: check_seo.mjs says so. Names come from law_names.txt.
 */
import { lawPages, listOf } from './law_facts.mjs';
import { escapeAttr } from './seo_lib.mjs';

const c = (s) => s.trim().split(/\s+/).map((x) => (x.startsWith('/') ? x : `/eucanon/${x}/`));
/** Laws a reader of one also needs, nearest subjects next to each other: a short theme borrows from its neighbours. */
export const THEMES = [
  c('2024-1689_aiact 2026-1744_aiomnibus 2024-2853_pld 2023-1230_machinery /cloud-ai-act/ /chips-act-2/'),
  c('2022-2065_dsa 2022-1925_dma 2016-679_gdpr 2023-2854_dataact 2014-910_eidas 2018-1972_eecc /kids-act/ /csam-regulation/ /digital-networks-act/'),
  c('2022-2555_nis2 2024-2847_cra 2019-881_csa 2025-38_cybersolidarity 2022-2554_dora'),
  c('2013-575_crr 2014-65_mifid2 2023-1114_mica 2009-138_solvency2 2019-2175_esas_review'),
  c('2016-633_nimes_airport 2018-859_amazon_state_aid 2023-1683_la_rochelle_airport 2025-1963_cineca 2017-1283_apple_state_aid 2020-1412_tirrenia 2004-139_eumr'),
  c('2020-776_china_egypt_glass_fibre 2021-2011_optical_fibre_cables 2022-433_india_indonesia_stainless_steel 2024-2754_china_bev_duties 2025-500_morocco_aluminium_wheels'),
  c('2023-956_cbam 2023-1115_eudr 2022-2464_csrd 2024-1760_csddd 2024-1252_crma /industrial-accelerator-act/'),
  c('2016-429_animal_health_law 2017-625_official_controls'),
  c('2024-1781_espr digital-product-passport 2023-1542_batteries 2024-3110_cpr 2025-2509_toys 2026-1736_dpp_standards 2026-1778_dpp_registry 2026-296_unsold_ban 2026-2_unsold_disclosure 2026-405_detergents 2025-1892_wfd_textiles 2011-1007_textile_labelling 2025-40_ppwr 2026-1738_elv'),
  c('2023-988_gpsr 2019-882_eaa 2004-261_airpassengers /passenger-mobility-package-2026/ 2023-970_paytransparency /affordable-housing-act/'),
  c('/eu-inc/ /european-innovation-act/ /late-payments/ /public-procurement-act/'),
  c('/biotech-act/ /critical-medicines-act/ /pharma-laws/ 2017-745_mdr 2025-327_ehds'),
  c('2001-83_community_code 2004-726_ema 2000-141_orphan 2006-1901_paediatric 2007-1394_atmp 2014-536_ctr 2004-24_herbal 2010-84_pharmacovigilance 2011-62_falsified_medicines 2012-26_pv_amend'),
];
const RING = THEMES.flat();
/** A page about a group of laws: not one law, so not in law_names.txt. */
const HUBS = { '/eucanon/digital-product-passport/': { en: 'Digital Product Passport', es: 'Pasaporte Digital de Producto', ca: 'Passaport digital de producte', fr: 'Passeport numérique des produits', it: 'Passaporto digitale dei prodotti', nl: 'Digitaal productpaspoort' } };
export const hasLinks = (page) => RING.includes(page);
export const withoutTheme = () => [...lawPages.filter((p) => !RING.includes(p)).map((p) => `${p} has no theme in law_links.mjs`), ...RING.filter((p) => !lawPages.includes(p) && !HUBS[p]).map((p) => `${p} is in law_links.mjs but is not a law page`)];

const LANGUAGE = { en: 'English', es: 'Español', ca: 'Català', fr: 'Français', it: 'Italiano', nl: 'Nederlands' };
const SAY = {
  en: ['This page in other languages', 'Related EU laws'], es: ['Esta página en otros idiomas', 'Leyes de la UE relacionadas'], ca: ['Aquesta pàgina en altres idiomes', 'Lleis de la UE relacionades'],
  fr: ['Cette page dans d’autres langues', "Lois de l'UE liées"], it: ['Questa pagina in altre lingue', 'Leggi UE correlate'], nl: ['Deze pagina in andere talen', 'Verwante EU-wetten'],
};

/** Six laws after this one in its theme, going round; a short theme borrows from its neighbours, each page from another place, so links are shared out. */
export function related(page, n = 6) {
  const k = THEMES.findIndex((t) => t.includes(page));
  if (k < 0) return [];
  const i = THEMES[k].indexOf(page);
  const from = (list, s) => [...list.slice(s % list.length), ...list.slice(0, s % list.length)];
  const near = THEMES[(k + 1) % THEMES.length], before = THEMES[(k + THEMES.length - 1) % THEMES.length];
  const lend = from(near, 2 * i).flatMap((p, x) => [p, from(before, 2 * i)[x]]).filter(Boolean);
  return [...from(THEMES[k], i + 1).slice(0, -1), ...lend].slice(0, n);
}

const names = {};
/** page: the English address; vs: the language versions that exist; versionsOf: the same for any other page. */
export function linksOf(page, l, vs, versionsOf) {
  if (!SAY[l]) return '';
  names[l] ||= Object.fromEntries([...listOf(l, true), ...listOf(l, false)].map((x) => [x.path, x.name]).concat(Object.entries(HUBS).map(([p, x]) => [p, x[l]])));
  const a = (href, text, extra = '') => `<a href="${href}"${extra} style="color:#0563a8;display:inline-block;margin:0 .6rem">${escapeAttr(text)}</a>`;
  const row = (label, links) => (links.length ? `<p style="margin:0 auto;max-width:1100px"><strong>${label}:</strong> ${links.join('')}</p>` : '');
  const others = Object.entries(vs).filter(([k]) => k !== l).map(([k, p]) => a(p, LANGUAGE[k], ` hreflang="${k}" lang="${k}"`));
  const laws = related(page).map((p) => { const v = versionsOf(p); return [v[l] || v.en || p, names[l][p]]; }).filter(([, t]) => t).map(([h, t]) => a(h, t));
  return `<nav data-law-links aria-label="${escapeAttr(SAY[l][1])}" style="padding:1.5rem 1.25rem 0;text-align:center;line-height:2;background:#fff;color:#111827">${row(SAY[l][1], laws)}${row(SAY[l][0], others)}</nav>\n`;
}
