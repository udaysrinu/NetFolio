// The Dashboard's main tasks, walked the way a person would, each against a click budget (ux-budgets.json).
//
//   node test_flows.mjs            against the local server (NETFOLIO_URL, default http://localhost:8899)
//
// It fails when a task needs more clicks than its budget, when the daily glance (worth, baskets, movers, what
// needs you) no longer fits above the fold, when a sidebar item does not scroll to its portion, when a refresh redraws
// a section that is not on screen, when a refresh
// with nothing changed redraws anything, when two pages disagree on a total, or when the page logs an error.
// Clicks are real mouse presses in a headless Chrome with a throwaway profile (cdp.mjs); a counter inside the page
// counts trusted clicks and filled fields, so the numbers are what a person would do, not what the script calls.
// A flow whose data is absent (no US account, no dividends) is skipped and said so.
import { readFileSync } from 'node:fs';
import { withPage } from './cdp.mjs';

const BASE = process.env.NETFOLIO_URL || 'http://localhost:8899';
const B = JSON.parse(readFileSync(new URL('./ux-budgets.json', import.meta.url), 'utf8'));
const METER = `window.__ux={clicks:0,fields:0,seen:new WeakSet()};
  window.atTop=s=>{const e=document.querySelector(s), y=e?e.getBoundingClientRect().top:-1; return y>=-2&&y<=150;};
  addEventListener('click',e=>{ if(e.isTrusted) __ux.clicks++; },true);
  const f=e=>{ if(e.target&&!__ux.seen.has(e.target)){__ux.seen.add(e.target); __ux.fields++;} };
  addEventListener('input',f,true); addEventListener('change',f,true); 'ok'`;
const results = [];
const check = (name, ok, detail) => { results.push({ name, ok, detail }); };

await withPage(async p => {
  // every flow starts from a fresh load (a hash-only navigation would keep the last flow's state and counter)
  const home = async () => { await p.goto('about:blank', 300); await p.goto(`${BASE}/dashboard.html#home`, 9000); await p.eval(METER); };
  const used = () => p.eval('({clicks:__ux.clicks,fields:__ux.fields})');
  const flow = async (name, steps, goal) => {
    await home();
    const skip = await steps();
    if (skip) return check(name, true, 'skipped: ' + skip);
    const u = await used(), bud = B.flows[name], reached = await p.eval(goal);
    const within = Object.entries(bud).every(([k, v]) => u[k] <= v);
    check(name, !!reached && within, `${u.clicks} click${u.clicks === 1 ? '' : 's'}${u.fields ? `, ${u.fields} field` : ''} (budget ${JSON.stringify(bud)})${reached ? '' : ', goal NOT reached'}`);
  };

  // the daily glance: nothing to click, nothing to scroll
  for (const [dev, f] of Object.entries(B.fold)) {
    await p.size(f.width, f.height); await home();
    const vh = await p.eval(`innerHeight - (getComputedStyle(document.querySelector('.botbar')).display==='none'?0:document.querySelector('.botbar').offsetHeight)`);
    for (const sel of f.above) {
      const b = await p.eval(`const e=document.querySelector(${JSON.stringify(sel)}); e?Math.round(e.getBoundingClientRect().bottom):null`);
      check(`above the fold, ${dev}: ${sel}`, b !== null && b <= vh, b === null ? 'not on the page' : `ends at ${b}px of ${vh}px`);
    }
    const ox = await p.eval('document.documentElement.scrollWidth-innerWidth');
    check(`no sideways scroll, ${dev}`, ox <= 0, `${ox}px`);
  }
  await p.size(1440, 900);

  await flow("open a basket's stocks", async () => { await p.click('#pg-home .hgrid td.sym a'); },
    `location.hash.startsWith('#holdings/basket/') && !!document.querySelector('#pg-holdings details.bk[open] tbody tr')`);
  await flow('see US stocks', async () => {
    if (!(await p.eval(`!!document.querySelector('.hl.nw a[href="#holdings/us"]')`))) return 'no US account in this data';
    await p.click('.hl.nw a[href="#holdings/us"]');
  }, `location.hash==='#holdings/us' && atTop('#sec-holdings-us') && document.querySelectorAll('#sec-holdings-us table.mv tbody tr').length>0`);
  await flow('see dividends', async () => {
    if (await p.eval(`document.querySelector('.side a[data-tab="dividends"]').hidden`)) return 'no dividend data';
    await p.click('.side a[data-tab="dividends"]');
  }, `location.hash==='#dividends' && atTop('#pg-dividends') && document.querySelectorAll('#divt tbody tr').length>0`);
  let month = null;
  await flow('see what one month booked', async () => {
    await p.click('.side a[data-sub="pnl/months"]');
    month = await p.eval(`const m=Object.keys(MDET).sort(); m.length>2?m[m.length-3]:null`);
    if (!month) return 'fewer than three months of sales';
    await p.click(`#ch-month rect[data-m="${month}"]`);
  }, `location.hash.startsWith('#pnl/months/') && PNL_M===location.hash.split('/')[2] && document.querySelectorAll('#sec-pnl-months table.mv tbody tr').length>0`);
  await flow("open a stock's card from Home", async () => {
    if (!(await p.eval(`!!document.querySelector('.mv2 button.stk')`))) return 'no movers';
    await p.click('.mv2 button.stk');
  }, `document.getElementById('stkdlg').open`);
  await flow("open a stock's card by search", async () => {
    const sym = await p.eval(`(document.querySelector('#stklist option')||{}).value||null`);
    if (!sym) return 'nothing to search';
    await p.eval(`document.getElementById('stksearch').focus(); 'ok'`);   // focusing a field is part of filling it
    await p.type(sym); await p.key('Enter');
  }, `document.getElementById('stkdlg').open`);

  // one scrolling page: every sidebar item lands its portion at the top, and is the one marked as current
  await home();
  const items = await p.eval(`[...document.querySelectorAll('.side a[data-tab],.side a[data-sub]')].filter(a=>!a.hidden).map(a=>a.getAttribute('href'))`);
  const miss = [];
  for (const h of items.reverse()) {
    await p.click(`.side a[href="${h}"]`);
    const ok = await p.eval(`const [pg,t]=${JSON.stringify(h)}.slice(1).split('/'), a=document.querySelector('.side a[href="${h}"]');
      atTop(t?'#sec-'+pg+'-'+t:'#pg-'+pg) && !!a.getAttribute('aria-current') && location.hash===${JSON.stringify(h)}`);
    if (!ok) miss.push(h);
  }
  check('every sidebar item scrolls to its portion', !miss.length, miss.join(' ') || `${items.length} items`);

  // lazy: a refresh redraws only the sections on screen, and a refresh with nothing new redraws nothing
  await home();
  await p.eval(`window.__r={}; for(const k of Object.keys(PG)){const f=PG[k]; PG[k]=d=>{__r[k]=(__r[k]||0)+1; return f(d);};} 'ok'`);
  await p.eval(`LASTSIG=null; load(true); 'ok'`); await p.sleep(4000);
  const r1 = await p.eval('JSON.stringify(__r)');
  check('a refresh redraws only the sections on screen', r1 === '{"home":1}', r1);
  await p.eval(`__r={}; load(); 'ok'`); await p.sleep(4000);
  const r2 = await p.eval('JSON.stringify(__r)');
  check('a refresh with nothing changed redraws nothing', r2 === '{}', r2);

  // the pages agree: the basket rows add up to the Indian account, and the Dividends page to the baskets' dividends
  const sums = await p.eval(`const A=accounts(DATA), bs=basketStats(DATA.holdings||[]), V=DATA._divs;
    ({worth:[bs.reduce((a,b)=>a+b.val,0),A.ind.worth], divs:V?[V.dividends.reduce((a,r)=>a+r.amount,0),A.ind.divs]:null})`);
  check('basket rows add up to Worth', Math.abs(sums.worth[0] - sums.worth[1]) < 1, sums.worth.map(v => Math.round(v)).join(' vs '));
  if (sums.divs) check('Dividends page adds up to the baskets\' dividends', Math.abs(sums.divs[0] - sums.divs[1]) < 1, sums.divs.map(v => Math.round(v)).join(' vs '));

  check('no page errors', p.errors.length === 0, [...new Set(p.errors)].slice(0, 3).join(' | ') || 'none');
});

const w = Math.max(...results.map(r => r.name.length));
for (const r of results) console.log(`${r.ok ? 'ok  ' : 'FAIL'}  ${r.name.padEnd(w)}  ${r.detail}`);
const bad = results.filter(r => !r.ok).length;
console.log(bad ? `\n${bad} of ${results.length} checks FAILED` : `\nall ${results.length} checks pass`);
process.exit(bad ? 1 : 0);
