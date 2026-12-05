// The hosted site has what Connect Gmail needs: the onboarding page, the worker, the Python files it loads,
// a Google client id from the deployment's settings, and the NAV and ticker services.
//
//   node check_live.mjs [https://your-site]     default: https://sharecase-mu.vercel.app
const BASE = (process.argv[2] || 'https://sharecase-mu.vercel.app').replace(/\/$/, '');
const results = [], check = (name, ok, detail = '') => results.push({ name, ok: !!ok, detail });
const get = async p => { const r = await fetch(BASE + p, { signal: AbortSignal.timeout(20000) }); return { r, t: await r.text() }; };

const page = await get('/connect.html');
check('connect.html is served and is the onboarding page', page.r.ok && /Connect your Gmail/.test(page.t) && /connect-worker\.js/.test(page.t), 'HTTP ' + page.r.status);
const worker = await get('/connect-worker.js');
check('the worker is served and talks to Gmail only', worker.r.ok && /gmail\.googleapis\.com/.test(worker.t) && /hostname === 'localhost'/.test(worker.t), 'HTTP ' + worker.r.status);
for (const f of ['connect.py', 'contract_notes.py', 'mutual_funds.py', 'us_stocks.py']) {
  const x = await get('/py/' + f);
  check(`/py/${f} is served`, x.r.ok && /def /.test(x.t), 'HTTP ' + x.r.status);
}
const whl = (worker.t.match(/py\/(inboxkit-[\d.]+-py3-none-any\.whl)/) || [])[1];
const w = whl ? await fetch(`${BASE}/py/${whl}`) : null;
check('the inboxkit wheel the worker names is served', w && w.ok && +(w.headers.get('content-length') || 1) > 0, whl || 'no wheel named in the worker');
const cfg = await get('/api/config');
let id = null; try { id = JSON.parse(cfg.t).google_client_id; } catch {}
check('a Google client id comes from the deployment\'s settings', cfg.r.ok && /\.apps\.googleusercontent\.com$/.test(id || ''), id ? 'set' : 'not set (GOOGLE_CLIENT_ID)');
const nav = await get('/api/nav?isins=INF879O01027');
let n = null; try { n = JSON.parse(nav.t).navs.INF879O01027; } catch {}
check('the NAV service answers', nav.r.ok && n && n[0] > 0, 'HTTP ' + nav.r.status);
const find = await get('/api/price?find=Apple');
check('the ticker lookup answers', find.r.ok && /"symbol":"AAPL"/.test(find.t), find.t.slice(0, 60));
check('no private data file is on the site', (await fetch(BASE + '/live.json')).status === 404);
for (const pg of ['dashboard.html', 'basket.html']) {
  const x = await get('/' + pg);
  check(`${pg} links to Connect Gmail and marks Beta`, x.r.ok && /href="connect\.html"/.test(x.t) && /class="bt"/.test(x.t));
}

const wd = Math.max(...results.map(r => r.name.length));
for (const r of results) console.log(`${r.ok ? 'ok  ' : 'FAIL'}  ${r.name.padEnd(wd)}  ${r.detail}`);
const bad = results.filter(r => !r.ok).length;
console.log(bad ? `\n${bad} of ${results.length} checks FAILED` : `\nlive verification passed (${results.length} checks)`);
process.exit(bad ? 1 : 0);
