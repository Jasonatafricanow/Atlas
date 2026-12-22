import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import vm from 'node:vm';
const require=createRequire(import.meta.url);
const folio=require('../web/js/folio_ledger.js');
test('sealed folio retains historical author metadata and detects altered Unicode originals',()=>{
 const text='虚构园丁：保留原文 🌿';
 assert.equal(folio.sha256(text),createHash('sha256').update(text).digest('hex'));
 const sha=folio.sha256(text);
 const doc={genesis:'GENESIS',trust:{aiMayWrite:{original:false}},entries:[{id:'fiction',status:'live',versions:[{role:'original',origin:'verbatim',author:'fictional historical author',text,sha256:sha}],chain_prev:'GENESIS',chain:folio.chainLink('GENESIS',sha,'fiction'),annotations:[]}]};
 assert.deepEqual(folio.verify(doc),[]);
 doc.entries[0].versions[0].text+=' altered';
 assert.ok(folio.verify(doc).some(x=>x.includes('sha mismatch')));
});

test('original.js escapes single quotes and all dynamic archive/portrait/graph interpolations', async () => {
 const src = readFileSync(new URL('../web/js/original.js', import.meta.url), 'utf8');
 const attack = `<img src=x onerror=alert('xss')>`;
 const nodes = new Map();
 const makeEl = id => ({
  id, innerHTML: '', textContent: '', value: '', checked: false, style: {}, dataset: {},
  classList: {toggle(){}, add(){}, remove(){}},
  setAttribute(){}, removeAttribute(){}, replaceChildren(){}, focus(){},
  querySelector(){return null;}, querySelectorAll(){return [];},
  getBoundingClientRect(){return {left:0,top:0,width:800,height:600};},
  getContext(){return {scale(){},fillRect(){},beginPath(){},moveTo(){},lineTo(){},stroke(){},arc(){},fill(){},setLineDash(){},measureText(){return {width:20};},fillText(){}};},
  clientWidth: 800, clientHeight: 600, scrollTop: 0,
 });
 for (const id of ['nav','filters','cnt','privL','priv','main','foot','tip','drawer','dbody','close-original','q','fchat','fyear','gpanel','gc','ginfo','gall','gclr','gfit','river','verify','tamper','rhi']) {
  nodes.set(id, makeEl(id));
 }
 const quotes = [
  {id:0, q:`quote ${attack}`, date:`2024-01-01${attack}`, tm:`10:00${attack}`, chat:`chat${attack}`, dim:`dim${attack}`, h:`hash${attack}`, s:false, e:0, c:[attack], hs:[`c:${attack}`], kw:{[`c:${attack}`]:[attack]}, hw:[], m:[attack], iv:5, st:true, de:true, t:true},
  {id:1, q:`quote2 ${attack}`, date:`2024-01-01`, tm:`10:30${attack}`, chat:`chat${attack}`, dim:`dim${attack}`, h:`hash2${attack}`, s:false, e:0, c:[attack], hs:[`c:${attack}`], kw:{[`c:${attack}`]:[attack]}, hw:[], m:[attack], iv:5, st:true, de:true, t:true},
 ];
 const archiveData = {
  meta: {built:'2024-01-01', src_mtime:'2024-01-01', concepts:[attack], stats:{kept:2, excluded_private:0, unverified_dropped:0}},
  quotes,
  ins: {headline:attack, headline_src:attack, lede:[[attack, attack]], cards:[], dimdesc:{}, hubsum:{}},
  por: {secs:[{lv:2, t:attack, note:attack, items:[{inf:false, h:attack, miss:attack, ev:[]}]}], skipped:[attack], stat:{items:1, verified:1, quotes:1}},
 };
 const ctx = vm.createContext({
  URLSearchParams, TextDecoder, TextEncoder, atob, crypto: globalThis.crypto,
  setTimeout, clearTimeout, scrollTo(){}, addEventListener(){}, innerWidth: 1200, devicePixelRatio: 1,
  location: {hash: '#portrait', search: ''},
  getComputedStyle(){return {fontFamily:'sans-serif'};},
  document: {
   body: makeEl('body'),
   hidden: false,
   getElementById: id => { if (!nodes.has(id)) nodes.set(id, makeEl(id)); return nodes.get(id); },
   querySelector: () => null,
   querySelectorAll: () => [],
   addEventListener(){},
  },
  fetch: async path => ({
   ok: true, status: 200,
   json: async () => path.includes('/capabilities')
    ? {storage:false, service:false, mutations:false, folio:false, model_read:false, token:'t'}
    : archiveData,
  }),
 });
 // Expose lens helpers cleanly after boot by injecting a hook before the closing IIFE catch
 const instrumented = src.replace(/\r?\nrender\(\);\r?\n/, '\nrender();globalThis.__testHook={esc,portrait,consist,gPanel,GS,S,Q,gLayout,openCard,reader};\n');
 assert.notEqual(instrumented, src, 'test hook must attach to render()');
 vm.runInContext(instrumented, ctx);
 await new Promise(r => setTimeout(r, 30));
 const hook = ctx.__testHook;
 assert.ok(hook, 'original.js must boot cleanly: ' + nodes.get('main').textContent);
 assert.equal(hook.esc(`'"<&>`), '&#39;&quot;&lt;&amp;&gt;');

 // Portrait view: it.h and it.miss must be escaped
 hook.portrait();
 const porHtml = nodes.get('main').innerHTML;
 assert.ok(!porHtml.includes('<img'), 'portrait must escape it.h and it.miss');
 assert.ok(porHtml.includes('&#39;xss&#39;'), 'single quotes must be escaped');

 // Consistency view: META.concepts button text and dates must be escaped
 hook.consist(hook.Q);
 const consistHtml = nodes.get('main').innerHTML;
 assert.ok(!consistHtml.includes('<img'), 'consist must escape META.concepts and dates');

 // Graph quote panel: gHubName gap list, r.date, r.tm must be escaped
 hook.gLayout(hook.Q);
 hook.GS.sel = {t: 'q', id: 1};
 hook.gPanel();
 const gpHtml = nodes.get('gpanel').innerHTML;
 assert.ok(!gpHtml.includes('<img'), 'gPanel must escape gHubName gap list, r.date, and r.tm');
 assert.ok(gpHtml.includes('&#39;xss&#39;'));

 // Card drawer: r.date and r.h must be escaped
 hook.openCard(0);
 assert.ok(!nodes.get('dbody').innerHTML.includes('<img'), 'openCard must escape r.date and r.h');
 assert.ok(!src.includes('<style>'), 'original.js must not inject inline <style> tags');
});

test('folio_app.js escapes single quotes, v.n, and src.line', async () => {
 const src = readFileSync(new URL('../web/js/folio_app.js', import.meta.url), 'utf8');
 const attack = `1"><img src=x onerror='alert(1)'>`;
 const text = '虚构正文';
 const sha = folio.sha256(text);
 const chain = folio.chainLink('GENESIS', sha, 'p1');
 const doc = {
  genesis: 'GENESIS',
  trust: {aiMayRead: {original: true}, aiMayWrite: {original: false}},
  audit: [],
  entries: [{
   id: 'p1', diary_date: '2024-01-01', spoken_at: '2024-01-01 10:00',
   time_precision: 'timestamp', title: '标题', topic: '边界', status: 'live',
   source: {session: 's', file: 'f.txt', line: attack, kind: 'user-original'},
   versions: [
    {n: 1, role: 'original', origin: 'verbatim', author: 'A', text, sha256: sha, at: '2024-01-01', note: ''},
    {n: attack, role: 'revision', origin: 'local', author: 'B', text: '修订', sha256: folio.sha256('修订'), at: '2024-01-02', note: ''},
   ],
   annotations: [], chain_prev: 'GENESIS', chain,
  }],
 };
 const nodes = new Map();
 const makeEl = id => ({
  id, innerHTML: '', textContent: '', value: '', className: '', style: {}, dataset: {},
  classList: {toggle(){}, add(){}, remove(){}},
  setAttribute(){}, removeAttribute(){}, getAttribute(){return '';},
  querySelector(){return null;}, querySelectorAll(){return [];},
  addEventListener(){}, getBoundingClientRect(){return {left:0,top:0,right:100,bottom:100,width:100,height:100};},
  offsetTop: 0, offsetHeight: 20, scrollTop: 0, clientHeight: 200,
 });
 for (const id of ['fatal','chainStatus','spineList','spineFoot','btnNotes','btnTheme','sheet','margin','modalRoot','foot','leaders']) {
  nodes.set(id, makeEl(id));
 }
 const ctx = vm.createContext({
  URLSearchParams, requestAnimationFrame(){}, CSS: {escape: s => s},
  localStorage: {getItem(){return null;}, setItem(){}, removeItem(){}},
  location: {hash: '#/read/p1', search: ''},
  window: {Folio: folio, addEventListener(){}, matchMedia(){return {matches:false};}, innerHeight: 800},
  Folio: folio,
  document: {
   title: '',
   documentElement: {dataset: {}, style: {}},
   body: {style: {}, addEventListener(){}},
   getElementById: id => { if (!nodes.has(id)) nodes.set(id, makeEl(id)); return nodes.get(id); },
   querySelector: () => null,
   querySelectorAll: () => [],
   addEventListener(){},
  },
  fetch: async () => ({ok: true, status: 200, json: async () => ({doc, revision: 'rev', scope: 'sc', token: 'tok'})}),
 });
 ctx.window.window = ctx.window;
 vm.runInContext(src, ctx);
 await new Promise(r => setTimeout(r, 30));
 const sheetHtml = nodes.get('sheet').innerHTML;
 const marginHtml = nodes.get('margin').innerHTML;
 assert.ok(sheetHtml.includes('data-rev="'), 'versions tablist must render');
 assert.ok(!sheetHtml.includes('<img'), 'folio_app.js must escape v.n');
 assert.ok(sheetHtml.includes('&#39;'), 'folio_app.js must escape single quotes');
 assert.ok(!marginHtml.includes('<img'), 'folio_app.js must escape src.line');
 assert.ok(marginHtml.includes('&lt;img'), 'src.line HTML payload must be escaped as text');
});
