/**
 * The "essentials" of a law page: name, number, is it in force, where the official text is. In six languages.
 *
 * People type the bare name of a law, its acronym or its number, and an assistant quotes the page that answers in one
 * line. The facts come from law_facts.json (backend/scripts/build_law_facts.py, from our own tables); the page's text
 * stays as its author wrote it. seo_heads.mjs calls this for every canon page and deep-dive.
 */
import { existsSync, readFileSync } from 'fs';
import { resolve } from 'path';
import { FRONTEND, escapeAttr, title as titleOf } from './seo_lib.mjs';

const FACTS = JSON.parse(readFileSync(new URL('./law_facts.json', import.meta.url), 'utf8'));
const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
export const lawPages = Object.keys(FACTS.pages);
export const lawOf = (path) => FACTS.pages[path.replace(/(?<=\/)(?:en|es|ca|fr|it|nl)(?:\.html|\/)$/, '')];

const T = {
  en: { force: 'is it in force?', law: 'is it already law?', number: 'what is its official number?', num: 'Number', also: 'Also known as', proc: 'Procedure', since: 'Entered into force', adopted: 'Adopted', text: 'Official text', oj: 'Official Journal', celex: 'CELEX number', checked: 'Checked on', oJ: 'OJ',
    yes: (n, d) => `Yes. ${n} entered into force on ${d}.`, later: 'Some of its rules may apply from other dates.', applies: (d) => `As adopted, it applies in general from ${d}; some rules may have other dates.`, national: (d) => `As adopted, the Member States apply their national measures from ${d}.`, directive: 'As a directive, it works through the national laws of the Member States.', replaced: (r, d) => `${r} replaces it from ${d}.`,
    committee: (d, c) => `Not yet. On ${d} the committees of the European Parliament were still working on the proposal, ${c}.`, parliament: (d, c) => `Not yet. On ${d} the European Parliament had not yet adopted its position on the proposal, ${c}.`,
    council: (d, c) => `Not yet. On ${d} the European Parliament had adopted its position on the proposal, ${c}, and the Council had still to adopt its own.`, unpublished: (d, c) => `It is adopted, but on ${d} it was still awaiting publication in the Official Journal, so it was not yet in force. The proposal was ${c}.`,
    proposal: (c, p) => `The proposal is ${c} and the procedure is ${p}. The law gets its own number when it is published.` },
  es: { force: '¿está en vigor?', law: '¿ya es ley?', number: '¿cuál es su número oficial?', num: 'Número', also: 'También llamado', proc: 'Procedimiento', since: 'Entrada en vigor', adopted: 'Adopción', text: 'Texto oficial', oj: 'Diario Oficial', celex: 'Número CELEX', checked: 'Comprobado el', oJ: 'DO',
    yes: (n, d, g) => `Sí. ${g ? 'La' : 'El'} ${n} entró en vigor el ${d}.`, later: 'Algunas de sus normas pueden aplicarse desde otras fechas.', applies: (d) => `Según el texto adoptado, se aplica en general a partir del ${d}; algunas normas pueden tener otras fechas.`, national: (d) => `Según el texto adoptado, los Estados miembros aplican sus medidas nacionales a partir del ${d}.`, directive: 'Como directiva, se aplica a través de las leyes nacionales de los Estados miembros.', replaced: (r, d, g, rg) => `${rg ? 'La' : 'El'} ${r} ${g ? 'la' : 'lo'} sustituye a partir del ${d}.`,
    committee: (d, c) => `Todavía no. El ${d}, las comisiones del Parlamento Europeo seguían trabajando en la propuesta, ${c}.`, parliament: (d, c) => `Todavía no. El ${d}, el Parlamento Europeo aún no había aprobado su posición sobre la propuesta, ${c}.`,
    council: (d, c) => `Todavía no. El ${d}, el Parlamento Europeo ya había aprobado su posición sobre la propuesta, ${c}, y el Consejo aún tenía que aprobar la suya.`, unpublished: (d, c) => `Está aprobada, pero el ${d} aún esperaba su publicación en el Diario Oficial, por lo que todavía no estaba en vigor. La propuesta era ${c}.`,
    proposal: (c, p) => `La propuesta es ${c} y el procedimiento es ${p}. La ley recibe su propio número cuando se publica.` },
  fr: { force: 'est-ce en vigueur ?', law: 'est-ce déjà une loi ?', number: 'quel est le numéro officiel ?', num: 'Numéro', also: 'Autres noms', proc: 'Procédure', since: 'Entrée en vigueur', adopted: 'Adoption', text: 'Texte officiel', oj: 'Journal officiel', celex: 'Numéro CELEX', checked: 'Vérifié le', oJ: 'JO',
    yes: (n, d, g) => `Oui. ${g ? 'La' : 'Le'} ${n} est ${g ? 'entrée' : 'entré'} en vigueur le ${d}.`, later: "Certaines de ses règles peuvent s'appliquer à d'autres dates.", applies: (d) => `Selon le texte adopté, il s'applique en général à partir du ${d} ; certaines règles peuvent avoir d'autres dates.`, national: (d) => `Selon le texte adopté, les États membres appliquent leurs mesures nationales à partir du ${d}.`, directive: "En tant que directive, elle s'applique au moyen des lois nationales des États membres.", replaced: (r, d, g, rg) => `${rg ? 'La' : 'Le'} ${r} ${g ? 'la' : 'le'} remplace à partir du ${d}.`,
    committee: (d, c) => `Pas encore. Le ${d}, les commissions du Parlement européen travaillaient encore sur la proposition, ${c}.`, parliament: (d, c) => `Pas encore. Le ${d}, le Parlement européen n'avait pas encore adopté sa position sur la proposition, ${c}.`,
    council: (d, c) => `Pas encore. Le ${d}, le Parlement européen avait adopté sa position sur la proposition, ${c}, et le Conseil devait encore adopter la sienne.`, unpublished: (d, c) => `Le texte est adopté, mais le ${d} il attendait encore sa publication au Journal officiel : il n'était donc pas encore en vigueur. La proposition était ${c}.`,
    proposal: (c, p) => `La proposition est ${c} et la procédure est ${p}. La loi reçoit son propre numéro lors de sa publication.` },
  it: { force: 'è in vigore?', law: 'è già legge?', number: 'qual è il numero ufficiale?', num: 'Numero', also: 'Altri nomi', proc: 'Procedura', since: 'Entrata in vigore', adopted: 'Adozione', text: 'Testo ufficiale', oj: 'Gazzetta ufficiale', celex: 'Numero CELEX', checked: 'Data della verifica:', oJ: 'GU',
    yes: (n, d, g) => `Sì. ${g ? 'La' : 'Il'} ${n} è ${g ? 'entrata' : 'entrato'} in vigore ${ilgiorno(d)}.`, later: 'Alcune delle sue norme possono applicarsi da altre date.', applies: (d) => `Secondo il testo adottato, si applica in generale a partire ${dal(d)}; alcune norme possono avere altre date.`, national: (d) => `Secondo il testo adottato, gli Stati membri applicano le loro misure nazionali a partire ${dal(d)}.`, directive: 'In quanto direttiva, si applica attraverso le leggi nazionali degli Stati membri.', replaced: (r, d, g, rg) => `${rg ? 'La' : 'Il'} ${r} ${g ? 'la' : 'lo'} sostituisce a partire ${dal(d)}.`,
    committee: (d, c) => `Non ancora. In data ${d} le commissioni del Parlamento europeo stavano ancora lavorando alla proposta, ${c}.`, parliament: (d, c) => `Non ancora. In data ${d} il Parlamento europeo non aveva ancora adottato la sua posizione sulla proposta, ${c}.`,
    council: (d, c) => `Non ancora. In data ${d} il Parlamento europeo aveva adottato la sua posizione sulla proposta, ${c}, e il Consiglio doveva ancora adottare la propria.`, unpublished: (d, c) => `Il testo è adottato, ma in data ${d} attendeva ancora la pubblicazione nella Gazzetta ufficiale: non era quindi ancora in vigore. La proposta era ${c}.`,
    proposal: (c, p) => `La proposta è ${c} e la procedura è ${p}. La legge riceve il proprio numero quando viene pubblicata.` },
  nl: { force: 'is dit van kracht?', law: 'is dit al wet?', number: 'wat is het officiële nummer?', num: 'Nummer', also: 'Ook bekend als', proc: 'Procedure', since: 'In werking getreden', adopted: 'Vastgesteld', text: 'Officiële tekst', oj: 'Publicatieblad', celex: 'CELEX-nummer', checked: 'Gecontroleerd op', oJ: 'PB',
    yes: (n, d) => `Ja. ${n} is op ${d} in werking getreden.`, later: 'Sommige regels kunnen vanaf een andere datum gelden.', applies: (d) => `Volgens de aangenomen tekst geldt zij in het algemeen vanaf ${d}; voor sommige regels kunnen andere data gelden.`, national: (d) => `Volgens de aangenomen tekst passen de lidstaten hun nationale maatregelen toe vanaf ${d}.`, directive: 'Als richtlijn werkt deze via de nationale wetten van de lidstaten.', replaced: (r, d) => `Vanaf ${d} komt ${r} ervoor in de plaats.`,
    committee: (d, c) => `Nog niet. Op ${d} werkten de commissies van het Europees Parlement nog aan het voorstel, ${c}.`, parliament: (d, c) => `Nog niet. Op ${d} had het Europees Parlement zijn standpunt over het voorstel, ${c}, nog niet vastgesteld.`,
    council: (d, c) => `Nog niet. Op ${d} had het Europees Parlement zijn standpunt over het voorstel, ${c}, vastgesteld en moest de Raad het zijne nog vaststellen.`, unpublished: (d, c) => `De tekst is aangenomen, maar wachtte op ${d} nog op bekendmaking in het Publicatieblad en was dus nog niet van kracht. Het voorstel was ${c}.`,
    proposal: (c, p) => `Het voorstel is ${c} en de procedure is ${p}. De wet krijgt een eigen nummer bij de bekendmaking.` },
  ca: { force: 'és en vigor?', law: 'ja és llei?', number: 'quin és el número oficial?', num: 'Número', also: 'Altres noms', proc: 'Procediment', since: 'Entrada en vigor', adopted: 'Adopció', text: 'Text oficial', oj: 'Diari Oficial', celex: 'Número CELEX', checked: 'Data de la comprovació:', oJ: 'DO',
    yes: (n, d, g) => `Sí. ${g ? 'La' : 'El'} ${n} va entrar en vigor ${eldia(d)}.`, later: "Algunes de les seves normes es poden aplicar des d'altres dates.", applies: (d) => `Segons el text adoptat, s'aplica en general a partir ${dedia(d)}; algunes normes poden tenir altres dates.`, national: (d) => `Segons el text adoptat, els estats membres apliquen les seves mesures nacionals a partir ${dedia(d)}.`, directive: "Com a directiva, s'aplica a través de les lleis nacionals dels estats membres.", replaced: (r, d, g, rg) => `${rg ? 'La' : 'El'} ${r} ${g ? 'la' : 'el'} substitueix a partir ${dedia(d)}.`,
    committee: (d, c) => `Encara no. ${cap(eldia(d))}, les comissions del Parlament Europeu encara treballaven en la proposta, ${c}.`, parliament: (d, c) => `Encara no. ${cap(eldia(d))}, el Parlament Europeu encara no havia aprovat la seva posició sobre la proposta, ${c}.`,
    council: (d, c) => `Encara no. ${cap(eldia(d))}, el Parlament Europeu ja havia aprovat la seva posició sobre la proposta, ${c}, i el Consell encara havia d'aprovar la seva.`, unpublished: (d, c) => `El text està aprovat, però ${eldia(d)} encara esperava la publicació al Diari Oficial i, per tant, encara no era en vigor. La proposta era ${c}.`,
    proposal: (c, p) => `La proposta és ${c} i el procediment és ${p}. La llei rep el seu propi número quan es publica.` },
};
const cap = (s) => s[0].toUpperCase() + s.slice(1);
const eldia = (d) => (/^(1|11) /.test(d) ? `l'${d}` : `el ${d}`);
const dedia = (d) => (/^(1|11) /.test(d) ? `de l'${d}` : `del ${d}`);
const dal = (d) => (/^(8|11) /.test(d) ? `dall'${d}` : `dal ${d}`);
const ilgiorno = (d) => (/^(8|11) /.test(d) ? `l'${d}` : `il ${d}`);

const ACT = {   // [Regulation, Directive, Decision]; [implementing] and [delegated] versions; "of the Commission"
  en: { R: 'Regulation', L: 'Directive', D: 'Decision', implementing: (t) => `Implementing ${t}`, delegated: (t) => `Delegated ${t}`, no: 'No', eu: { EU: 'EU', EC: 'EC' }, by: (x) => `Commission ${x}` },
  es: { R: 'Reglamento', L: 'Directiva', D: 'Decisión', implementing: (t) => `${t} de Ejecución`, delegated: (t) => `${t} Delegado`, no: 'n.º', eu: { EU: 'UE', EC: 'CE' }, by: (x) => `${x} de la Comisión` },
  fr: { R: 'règlement', L: 'directive', D: 'décision', implementing: (t) => `${t} d'exécution`, delegated: (t) => `${t} délégué`, no: 'n°', eu: { EU: 'UE', EC: 'CE' }, by: (x) => `${x} de la Commission` },
  it: { R: 'regolamento', L: 'direttiva', D: 'decisione', implementing: (t) => `${t} di esecuzione`, delegated: (t) => `${t} delegato`, no: 'n.', eu: { EU: 'UE', EC: 'CE' }, by: (x) => `${x} della Commissione` },
  nl: { R: 'Verordening', L: 'Richtlijn', D: 'Besluit', implementing: (t) => `Uitvoerings${t.toLowerCase()}`, delegated: (t) => `Gedelegeerde ${t}`, no: 'nr.', eu: { EU: 'EU', EC: 'EG' }, by: (x) => `${x} van de Commissie` },
  ca: { R: 'Reglament', L: 'Directiva', D: 'Decisió', implementing: (t) => `${t} d'execució`, delegated: (t) => `${t} delegat`, no: 'núm.', eu: { EU: 'UE', EC: 'CE' }, by: (x) => `${x} de la Comissió` },
};
/** "Regulation (EU) 2016/679", "Reglamento (CE) n.º 141/2000", "Richtlijn 2001/83/EG". */
export function numberOf(celex, l, short = false) {
  const a = FACTS.acts[celex];
  const w = ACT[l];
  const type = (w[a.kind] || ((t) => t))(w[a.type]);
  const year = +celex.slice(1, 5);
  const x = a.type === 'L' && year < 2015 ? `${type} ${a.num}/${w.eu[a.eu]}` : `${type} (${w.eu[a.eu]}) ${year < 2015 ? `${w.no} ` : ''}${a.num}`;
  return a.kind === 'basic' || short ? x : w.by(x);
}
const feminine = (celex) => FACTS.acts[celex].type !== 'R';
export function dateOf(iso, l) {
  const d = new Intl.DateTimeFormat({ en: 'en-GB', ca: 'ca-ES' }[l] || l, { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' }).format(new Date(`${iso}T00:00:00Z`));
  return l === 'fr' ? d.replace(/^1 /, '1er ') : d;
}
const ACRONYM = { es: { GDPR: 'RGPD', CBAM: 'MAFC', EHDS: 'EEDS' }, fr: { GDPR: 'RGPD', CBAM: 'MACF', EHDS: 'EEDS' }, it: { GDPR: 'GDPR' }, nl: { GDPR: 'AVG' }, ca: { GDPR: 'RGPD', EHDS: 'EEDS' }, en: {} };
const acronym = (p, l) => { const a = p.also[0]; return /^[A-Z][A-Za-z]{1,4}[A-Z0-9]2?$/.test(a) && !p.names[l].includes(a) ? ACRONYM[l]?.[a] || a : ''; };
const called = (p, l) => { const a = acronym(p, l); return a ? `${p.names[l]} (${a})` : p.names[l]; };

/** The two questions a searcher asks first, answered from the data. */
export function questionsOf(path, l) {
  const p = lawOf(path);
  const t = T[l];
  const name = called(p, l);
  const sep = l === 'fr' ? ' : ' : ': ';
  if (p.proposals) {
    return [[name + sep + t.law, p.proposals.map((x) => t[x.status](dateOf(x.read, l), x.com)).join(' ')], [name + sep + t.number, p.proposals.map((x) => t.proposal(x.com, x.procedure)).join(' ')]];
  }
  const out = [];
  const basics = p.acts.filter((c) => FACTS.acts[c].inForce && !FACTS.acts[c].trade);
  if (basics.length) {
    const a = FACTS.acts[basics[0]];
    const s = basics.map((c, i) => { const y = t.yes(numberOf(c, l), dateOf(FACTS.acts[c].inForce, l), feminine(c)); return i ? y.replace(/^\S+ /, '') : y; });
    if (basics.length === 1 && a.type === 'L') s.push(t.directive);
    s.push(...(a.applies ? [(a.type === 'L' ? t.national : t.applies)(dateOf(a.applies, l))] : a.type === 'L' ? [] : [t.later]));
    if (a.replacedBy) s.push(t.replaced(numberOf(a.replacedBy, l), dateOf(a.replacedOn, l), feminine(basics[0]), feminine(a.replacedBy)));
    out.push([name + sep + t.force, s.join(' ')]);
  }
  const colon = l === 'fr' ? ' : ' : ': ';
  out.push([name + sep + t.number, p.acts.map((c) => {
    const a = FACTS.acts[c];
    return `${cap(numberOf(c, l))}. ${t.celex}${colon}${c}. ${t.oj}${colon}${journal(a.oj, l)}.${a.procedure ? ` ${t.proc}${colon}${a.procedure}.` : ''}`;
  }).join(' ')]);
  return out;
}
const journal = (oj, l) => oj.replace(/^OJ/, T[l].oJ).replace(/\bp\. /, l === 'nl' ? 'blz. ' : 'p. ');

const link = (href, text) => `<a href="${escapeAttr(href)}" rel="noopener">${esc(text)}</a>`;
const EURLEX = (celex, l) => `https://eur-lex.europa.eu/legal-content/${l === 'ca' ? 'ES' : l.toUpperCase()}/TXT/?uri=CELEX:${celex}`;
const OEIL = (ref) => `https://oeil.europarl.europa.eu/oeil/en/procedure-file?reference=${ref}`;
const comCelex = (com) => com.replace(/COM\((\d{4})\) (\d+)/, (_, y, n) => `5${y}PC${n.padStart(4, '0')}`);

// A short animated replay, with no place for a box: it gets the title and the data about the proposals only.
export const WITHOUT_BOX = new Set(['/passenger-mobility-package-2026/']);
/** "COM(2026) 231, 233, 232" for proposals of one year. */
const comsOf = (p) => p.proposals.map((x, i) => (i ? x.com.replace(/^COM\(\d{4}\) /, '') : x.com)).join(', ');

/** Our own page on the procedure when there is one (it links the Observatory), else the Observatory. */
const procedureLink = (ref, l) => {
  const slug = ref.replace(/^(\d{4})\/(\w+)\((\w+)\)$/, '$1-$2-$3').toLowerCase();
  return existsSync(resolve(FRONTEND, 'public/procedures', slug, 'index.html')) ? `<a href="/procedures/${slug}/"${l === 'en' ? '' : ' hreflang="en"'}>${ref}</a>` : link(OEIL(ref), ref);
};

const STYLE = `<style>
[data-law-facts]{box-sizing:border-box;max-width:68rem;margin:2rem auto;padding:1.5rem 1.75rem;background:#fff;color:#111827;border:1px solid #d1d5db;border-left:5px solid #0693e3;border-radius:10px;line-height:1.6;text-align:left;font-size:1rem}
[data-law-facts] h2{margin:0 0 1rem;font-size:1.4rem;line-height:1.25;color:#111827;text-align:left;border:0;padding:0}
[data-law-facts] dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(15rem,100%),1fr));gap:.9rem 1.5rem;margin:0 0 1rem}
[data-law-facts] dt{margin:0;font-size:.85rem;color:#4b5563}
[data-law-facts] dd{margin:0;overflow-wrap:anywhere}
[data-law-facts] a{color:#0563a8;text-decoration:underline}
[data-law-facts] details{border-top:1px solid #e5e7eb;padding:.7rem 0}
[data-law-facts] summary{cursor:pointer;font-weight:700}
[data-law-facts] details p,[data-law-facts] .law-checked{margin:.5rem 0 0;max-width:none}
[data-law-facts] .law-checked{font-size:.85rem;color:#4b5563}
@media (max-width:1100px){[data-law-facts]{margin:1.5rem 1.25rem}}
@media (max-width:767px){[data-law-facts]{padding:1.25rem}}
</style>`;

function box(path, l) {
  const p = lawOf(path);
  const t = T[l];
  const rows = [];
  const name = called(p, l);
  if (p.proposals) {
    for (const x of p.proposals) rows.push([t.num, link(EURLEX(comCelex(x.com), l), x.com)], [t.proc, procedureLink(x.procedure, l)]);
  } else {
    for (const c of p.acts) {
      const a = FACTS.acts[c];
      rows.push([t.num, esc(cap(numberOf(c, l)))]);
      if (a.inForce) rows.push([t.since, esc(dateOf(a.inForce, l))]);
      else rows.push([t.adopted, esc(dateOf(a.adopted, l))]);
      rows.push([t.text, link(EURLEX(c, l), `EUR-Lex, ${c}`)]);
      if (a.procedure) rows.push([t.proc, procedureLink(a.procedure, l)]);
    }
  }
  const also = [...new Set([...(l === 'en' ? [] : [p.names.en]), ...p.also])].filter((x) => !name.toLowerCase().includes(x.toLowerCase()));
  if (also.length) rows.push([t.also, esc(also.join(', '))]);
  // A div, not a section: some pages hide every section until the reader scrolls to it.
  return `<div data-law-facts role="region" aria-label="${escapeAttr(name)}">
<h2>${esc(name)}</h2>
<dl>${rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${v}</dd></div>`).join('')}</dl>
${questionsOf(path, l).map(([q, a], i) => `<details${i ? '' : ' open'}><summary>${esc(q)}</summary><p>${esc(a)}</p></details>`).join('\n')}
<p class="law-checked">${esc(t.checked)} ${esc(dateOf(FACTS.checked, l))}.</p>
</div>\n`;
}

/** Where an element that starts at `from` ends. */
function endOf(html, from) {
  const tag = html.slice(from).match(/^<([a-z0-9]+)/i)[1];
  const re = new RegExp(`<(/?)${tag}\\b[^>]*>`, 'gi');
  re.lastIndex = from;
  let depth = 0;
  for (let m; (m = re.exec(html));) {
    depth += m[1] ? -1 : 1;
    if (!depth) return re.lastIndex;
  }
  return -1;
}

/** Puts the box under the page's opening: after the hero, and after the row of figures that overlaps it. */
export function addBox(html, path, l) {
  if (!lawOf(path) || html.includes('data-law-facts')) return html;
  const hero = html.search(/<(?:section|div|header)[^>]*class="(?:[^"]*\s)?hero(?:\s[^"]*)?"/i);
  let at = hero < 0 ? -1 : endOf(html, hero);
  if (at < 0) throw new Error(`${path}: no opening section to put the essentials under`);
  for (let next; (next = html.slice(at).match(/^(?:\s|<!--[\s\S]*?-->)*(?=<(?:div|section|nav)[^>]*class="(?:fig(?:s|ures)|secnav)\b)/));) at = endOf(html, at + next[0].length);
  return (html.slice(0, at) + '\n' + box(path, l) + html.slice(at)).replace(/<\/head>/i, () => `${STYLE}\n</head>`);
}

/** Title for a search result: keeps the author's unless it lacks the law's number or is too long to be shown. */
export function betterTitle(html, path, l) {
  const p = lawOf(path);
  if (!p) return '';
  const now = titleOf(html).replace(/\s+[|·]\s+.*$/, '');
  const fits = (s) => s.length <= 65;
  const colon = l === 'fr' ? ' : ' : ': ';
  if (p.proposals) return fits(now) && !WITHOUT_BOX.has(path.replace(/[a-z]{2}\/$/, '')) ? '' : [`${called(p, l)}${colon}${comsOf(p)}`, `${p.names[l]}${colon}${comsOf(p)}`].find(fits) || '';
  if (p.acts.length > 1 || (fits(now) && now.includes(FACTS.acts[p.acts[0]].num))) return '';
  const n = cap(numberOf(p.acts[0], l, true));
  const { num } = FACTS.acts[p.acts[0]];
  return [`${called(p, l)}${colon}${n}`, ...(acronym(p, l) ? [`${called(p, l)}, ${num}`] : []), `${p.names[l]}${colon}${n}`, `${p.names[l]}, ${num}`].find(fits) || '';
}

/** The law itself, for pages without data of their own about it. */
export function legislationOf(path, l, url) {
  const p = lawOf(path);
  const one = (id, extra) => ({ '@context': 'https://schema.org', '@type': 'Legislation', name: p.names[l], alternateName: [...new Set([p.names.en, ...p.also])].filter((x) => x !== p.names[l]), legislationIdentifier: id, legislationJurisdiction: { '@type': 'AdministrativeArea', name: 'European Union' }, mainEntityOfPage: url, ...extra });
  if (p.proposals) return p.proposals.map((x) => one(x.com, { legislationType: 'Proposal', legislationLegalForce: 'https://schema.org/NotInForce', sameAs: [EURLEX(comCelex(x.com), 'en'), OEIL(x.procedure)] }));
  return p.acts.map((c) => one(c, { legislationType: ACT.en[FACTS.acts[c].type], legislationDate: FACTS.acts[c].adopted, ...(FACTS.acts[c].inForce && !FACTS.acts[c].trade && { legislationLegalForce: 'https://schema.org/InForce' }), sameAs: EURLEX(c, 'en') }));
}

/** Name, number and address of every law page, for the page that lists them. */
export const listOf = (l, canon) => lawPages.filter((x) => x.startsWith('/eucanon/') === canon).map((path) => {
  const p = lawOf(path);
  return { path, name: called(p, l), number: p.proposals ? comsOf(p) : p.acts.map((c) => cap(numberOf(c, l, true))).join(' · ') };
}).sort((a, b) => a.name.localeCompare(b.name, l));
