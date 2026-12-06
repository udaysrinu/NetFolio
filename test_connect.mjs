// Connect Gmail, end to end, in a headless Chrome: the hosted site as a visitor gets it (no live.json, nothing
// seeded), the real Python readers running in the page, and a stand-in for Gmail's API.
//
//   node test_connect.mjs          a made-up mailbox (fixtures_connect.py): what must load, what must be refused,
//                                  and a PDF that needs a password the PAN is not
//   node test_connect.mjs --beta   Workbench and ordering are labelled Beta; placing orders needs a Kite key
//   node test_connect.mjs --real   your own mailbox: the browser must return the same fills, funds and US
//                                  positions the Mac pipeline stored (needs the keychain; prints counts only)
//
// The stand-in mailbox is reachable only from a page on localhost (connect-worker.js); on the real site the
// readers talk to Google and nothing else.
import http from 'node:http';
import { spawn, execFileSync } from 'node:child_process';
import { readFileSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { withPage } from './cdp.mjs';

const HERE = dirname(fileURLToPath(import.meta.url)), MODE = process.argv[2] || '';
const SITE = 8904, MAIL = 8905, BASE = `http://localhost:${SITE}`;
const results = [], check = (name, ok, detail = '') => results.push({ name, ok: !!ok, detail });
const sleep = ms => new Promise(r => setTimeout(r, ms));

const site = spawn(process.execPath, [join(HERE, '_devserver.mjs')], { stdio: 'ignore',
  env: { ...process.env, NETFOLIO_CLEAN: '1', NETFOLIO_PORT: String(SITE), GOOGLE_CLIENT_ID: 'test-client.apps.googleusercontent.com' } });
let mailServer = null;
const done = code => { site.kill(); mailServer?.close(); process.exit(code); };
for (let i = 0; i < 40; i++) { try { if ((await fetch(BASE + '/api/config')).ok) break; } catch {} await sleep(250); }

// wait for the page's "Done", or for it to ask for a password, or for it to stop with a message
async function finished(p, secs) {
  for (let i = 0; i < secs; i++) {
    const s = await p.eval(`({done:/Done/.test(document.getElementById('rst').textContent), pw:!document.getElementById('pwbox').hidden,
      err:document.getElementById('msg').textContent, busy:BUSY})`);
    if (!s.busy && (s.done || s.pw || s.err)) return s;
    await sleep(1000);
  }
  return { timeout: true, err: 'timed out' };
}
const stored = p => p.eval(`JSON.parse(localStorage.getItem('sc_connect')||'null')`);
const J = (c, n) => { try { return JSON.parse(c.files[n] || 'null'); } catch { return null; } };

if (MODE === '--beta') {
  await withPage(async p => {
    await p.goto(BASE + '/basket.html', 3000);
    check('the workbench says Beta', await p.eval(`!!document.getElementById('beta') && /locked until you add your own Kite key/.test(document.body.innerText)`));
    const size = `loadDemo(); document.getElementById('amt').value='200000'; calc(); 'ok'`;   // a sized basket shows its order row
    await p.eval(`localStorage.removeItem('ft_kite_api_key'); ${size}`); await p.sleep(1500);
    const a = await p.eval(`({place:!!document.querySelector('button[onclick^="placeInKite"]'), setup:!!document.querySelector('a.setup[href="onboarding.html"]')})`);
    check('no Kite key: no Place in Kite button, a link to the setup instead', !a.place && a.setup, JSON.stringify(a));
    await p.eval(`localStorage.setItem('ft_kite_api_key','abcd1234efgh5678'); ${size}`); await p.sleep(1500);
    check('with a Kite key the Place in Kite button appears', await p.eval(`!!document.querySelector('button[onclick^="placeInKite"]')`));
    await p.goto(BASE + '/onboarding.html', 2000);
    check('the ordering setup says Beta', await p.eval(`!!document.getElementById('beta')`));
    for (const pg of ['dashboard.html', 'method.html', 'connect.html']) {
      await p.goto(`${BASE}/${pg}`, pg === 'dashboard.html' ? 4000 : 1500);
      const n = await p.eval(`({beta:[...document.querySelectorAll('.side a')].filter(a=>/Basket workbench|One-click ordering/.test(a.textContent)&&a.querySelector('.bt')).length,
        connect:!!document.querySelector('.side a[href="connect.html"]')})`);
      check(`${pg}: both links carry Beta, and Connect Gmail is in the sidebar`, n.beta === 2 && n.connect, JSON.stringify(n));
    }
    check('no page errors', p.errors.length === 0, [...new Set(p.errors)].slice(0, 3).join(' | '));
  });
} else if (MODE === '--real') {
  // the token and the PAN go from the keychain to the page in memory; neither is printed or written anywhere
  const token = execFileSync('python3', ['-c', `
import sys, contextlib, io
with contextlib.redirect_stdout(io.StringIO()):
    import contract_notes as cn
    from inboxkit.inbox import GmailDocuments
    from inboxkit.secrets import SecretStore
    svc = GmailDocuments(cn.QUERY, app='netfolio', store=SecretStore('statementlens'), client_config=cn.GOOGLE_CLIENT).authorize()
sys.stdout.write(svc._http.credentials.token)`], { cwd: HERE, encoding: 'utf8' }).trim();
  const pan = execFileSync('security', ['find-generic-password', '-s', 'netfolio', '-a', 'pan', '-w'], { encoding: 'utf8' }).trim();
  await withPage(async p => {
    await p.goto(BASE + '/connect.html', 3000);
    await p.eval(`connectWith(${JSON.stringify(token)}); document.getElementById('pan').value=${JSON.stringify(pan)}; ready(); start(); 'ok'`);
    const s = await finished(p, 1500);
    check('the run finished', s.done && !s.err, s.err || (s.pw ? 'asked for a password' : ''));
    const c = await stored(p);
    if (c) {
      const key = t => [t.id, t.d, t.s, t.t, t.q, t.p].join('|');
      const fills = o => new Set(Object.values(o || {}).flatMap(n => n.trades.map(key)));
      const mac = fills(JSON.parse(readFileSync(join(HERE, '_contract_notes.json'), 'utf8'))), web = fills(J(c, '_contract_notes.json'));
      const only = (a, b) => [...a].filter(x => !b.has(x)).length;
      check('contract notes: the same fills as the Mac pipeline', mac.size > 0 && only(mac, web) === 0 && only(web, mac) === 0,
        `${web.size} in the browser, ${mac.size} on the Mac, ${only(mac, web)} missing, ${only(web, mac)} extra`);
      // CONNECT_DEBUG=<file>: write the fills that differ there (private data: never printed)
      if (process.env.CONNECT_DEBUG) (await import('node:fs')).writeFileSync(process.env.CONNECT_DEBUG,
        JSON.stringify({ mac: [...mac].filter(x => !web.has(x)), web: [...web].filter(x => !mac.has(x)) }));
      const fm = JSON.parse(readFileSync(join(HERE, '_mutual_funds.json'), 'utf8')), fw = J(c, '_mutual_funds.json') || { funds: [] };
      const fk = f => [f.isin, f.units, f.invested, !!f.demat].join('|');
      check('mutual funds: the same funds, units and cost', fm.funds.length > 0 && JSON.stringify(fm.funds.map(fk).sort()) === JSON.stringify(fw.funds.map(fk).sort()),
        `${fw.funds.length} in the browser, ${fm.funds.length} on the Mac`);
      const um = JSON.parse(readFileSync(join(HERE, '_us_stocks.json'), 'utf8')), uw = J(c, '_us_stocks.json') || { rows: [] };
      const uk = r => [r.ticker, r.shares.toFixed(6), r.usd_cost.toFixed(2)].join('|');
      check('US stocks: the same tickers, shares and cost', um.rows.length > 0 && JSON.stringify(um.rows.map(uk).sort()) === JSON.stringify(uw.rows.map(uk).sort()),
        `${uw.rows.length} in the browser, ${um.rows.length} on the Mac`);
      const leak = await p.eval(`(localStorage.getItem('sc_connect')||'').includes(${JSON.stringify(pan)}) || document.documentElement.outerHTML.includes(${JSON.stringify(token)})`);
      check('neither the PAN nor the token is stored or on the page', !leak);
    }
    await p.eval(`localStorage.removeItem('sc_connect'); 'ok'`);
    check('no page errors', p.errors.length === 0, [...new Set(p.errors)].slice(0, 3).join(' | ').replaceAll(token, '<token>').replaceAll(pan, '<pan>'));
  });
} else {
  const dir = mkdtempSync(join(tmpdir(), 'connect-'));
  execFileSync('python3', [join(HERE, 'fixtures_connect.py'), dir]);
  const box = JSON.parse(readFileSync(join(dir, 'mailbox.json'), 'utf8')); rmSync(dir, { recursive: true });
  const seen = { auth: new Set(), n: 0 };
  mailServer = http.createServer((req, res) => {
    res.setHeader('Access-Control-Allow-Origin', '*'); res.setHeader('Access-Control-Allow-Headers', 'authorization');
    if (req.method === 'OPTIONS') { res.statusCode = 204; return res.end(); }
    seen.n++; seen.auth.add(req.headers.authorization || '');
    const u = new URL(req.url, 'http://x'), parts = u.pathname.split('/').filter(Boolean), json = o => { res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify(o)); };
    if (parts[0] !== 'messages') { res.statusCode = 404; return res.end(); }
    if (parts.length === 1) { const q = (u.searchParams.get('q') || '').toLowerCase();
      return json({ messages: box.messages.filter(m => q.includes('from:' + m.from)).reverse().map(m => ({ id: m.id })) }); }
    const m = box.messages.find(x => x.id === decodeURIComponent(parts[1]));
    if (!m) { res.statusCode = 404; return res.end(); }
    if (parts[2] === 'attachments') return json({ data: m.attachments[decodeURIComponent(parts[3])] });
    return json({ id: m.id, labelIds: m.labelIds, payload: m.payload });
  }).listen(MAIL, '127.0.0.1');

  await withPage(async p => {
    // the no-popup sign-in: Google sends the browser back with the token after the #, and a one-time state must match
    await p.goto(BASE + '/connect.html', 2500);
    await p.eval(`sessionStorage.setItem('sc_oauth_state','abc'); location.href='${BASE}/connect.html#access_token=from-google&state=WRONG&token_type=Bearer'; 'ok'`);
    await p.sleep(400); await p.eval(`location.reload(); 'ok'`); await p.sleep(2500);
    check('a token that did not start on this page is ignored', await p.eval(`TOKEN==='' && location.hash==='' && /ignored/.test(document.getElementById('gst').textContent)`),
      await p.eval(`document.getElementById('gst').textContent`));
    await p.eval(`sessionStorage.setItem('sc_oauth_state','abc'); location.href='${BASE}/connect.html#access_token=from-google&state=abc&token_type=Bearer'; 'ok'`);
    await p.sleep(400); await p.eval(`location.reload(); 'ok'`); await p.sleep(2500);
    check('back from Google with the right state: connected, and the token is off the address bar',
      await p.eval(`TOKEN==='from-google' && location.hash==='' && sessionStorage.getItem('sc_oauth_state')===null && /Connected/.test(document.getElementById('gst').textContent)`));
    await p.goto('about:blank', 300);
    await p.goto(BASE + '/connect.html', 3000);
    check('before sign-in, Read my mail is disabled', await p.eval(`document.getElementById('go').disabled && document.getElementById('have').hidden`));
    await p.eval(`window.__gmail='http://localhost:${MAIL}/'; connectWith('test-token'); 'ok'`);
    await p.eval(`document.getElementById('pan').focus(); 'ok'`); await p.type(box.pan);
    check('a PAN enables Read my mail', await p.eval(`!document.getElementById('go').disabled`));
    await p.click('#go');
    let s = await finished(p, 240);
    check('the first pass asks for the password the PAN is not', s.pw && !s.err, JSON.stringify(s));
    let c = await stored(p);
    const refused = Object.entries(J(c || { files: {} }, '_contract_notes_refused.json') || {});
    const why = id => (refused.find(([k]) => k === id) || [0, {}])[1].why || '';
    check('the forged sender is refused', /dkim|dmarc|spf|signature/i.test(why('m3-forged')), why('m3-forged'));
    check('the unlocked PDF is refused', /not password-locked/.test(why('m4-open')), why('m4-open'));
    check('the note with another password waits, it is not dropped', /NEEDS_PASSWORD/.test(why('m5-other-password')), why('m5-other-password'));
    check('two notes are in so far', Object.keys(J(c, '_contract_notes.json') || {}).sort().join() === 'm1,m2');
    await p.eval(`document.getElementById('pw').focus(); 'ok'`); await p.type(box.other_password);
    await p.click('#pwbox button');
    s = await finished(p, 120);
    check('with that password the run completes', s.done && !s.pw && !s.err, JSON.stringify(s));
    c = await stored(p);
    const notes = J(c, '_contract_notes.json') || {}, mf = J(c, '_mutual_funds.json') || {}, us = J(c, '_us_stocks.json') || {};
    check('three notes, three fills', Object.keys(notes).sort().join() === 'm1,m2,m5-other-password' && Object.values(notes).flatMap(n => n.trades).length === 3);
    check('the fund folio is read, and its sums checked', (mf.funds || []).length === 1 && mf.funds[0].units === 100.5 && mf.funds[0].invested === 1500, JSON.stringify(mf.funds));
    check('the US order becomes a position with its ticker', (us.rows || []).length === 1 && us.rows[0].ticker === 'AAPL' && us.rows[0].shares === 2 && us.rows[0].price > 0, JSON.stringify((us.rows || []).map(r => [r.ticker, r.shares, r.price])));
    check('every Gmail call carried the visitor\'s token', seen.n > 8 && seen.auth.size === 1 && seen.auth.has('Bearer test-token'), `${seen.n} calls`);
    check('the PAN and the PDF password are not stored', await p.eval(`!Object.keys(localStorage).some(k=>/${box.pan}|${box.other_password}/.test(localStorage.getItem(k)))`));
    check('the summary names what was read', await p.eval(`/3\\s*trades from\\s*3\\s*contract notes/.test(document.getElementById('sum').innerText.replace(/\\s+/g,' ')) && !document.getElementById('have').hidden`),
      await p.eval(`document.getElementById('sum').innerText.slice(0,140)`));

    // the Dashboard, fed by what was stored
    await p.goto('about:blank', 300); await p.goto(BASE + '/dashboard.html#home', 9000);
    const d = await p.eval(`({h:(DATA.holdings||[]).map(h=>[h.s,h.q,Math.round(h.avg*100)/100]).sort(), rt:DATA.roundtrips.map(r=>[r.sym,r.qty,Math.round(r.pnl)]),
      mf:(DATA._mf||{funds:[]}).funds.length, us:((DATA._us||{}).rows||[]).map(r=>r.ticker), upd:document.getElementById('upd').textContent,
      links:[...document.querySelectorAll('.side a[data-sub]')].filter(a=>!a.hidden).map(a=>a.dataset.sub), worth:accounts(DATA).worth>0})`);
    // ACME: 10 bought, 4 sold, 6 left at 100; the statement counts 12 (a bonus), so 12 at 50. BETA was bought after the statement.
    check('holdings: the depository\'s count where it has one, FIFO otherwise', JSON.stringify(d.h) === JSON.stringify([['ACME', 12, 50], ['BETA', 5, 50]]), JSON.stringify(d.h));
    check('booked profit from the sale', JSON.stringify(d.rt) === JSON.stringify([['ACME', 4, 80]]), JSON.stringify(d.rt));
    check('mutual funds and US stocks are on the Dashboard', d.mf === 1 && d.us.join() === 'AAPL' && d.links.includes('holdings/mf') && d.links.includes('holdings/us') && d.worth, JSON.stringify(d));
    await p.goto(BASE + '/connect.html', 2500);
    await p.click('#have button.ghost');
    check('Forget this data removes it', await p.eval(`localStorage.getItem('sc_connect')===null && document.getElementById('have').hidden`));
    check('no page errors', p.errors.length === 0, [...new Set(p.errors)].slice(0, 3).join(' | '));
  });
}

const w = Math.max(...results.map(r => r.name.length));
for (const r of results) console.log(`${r.ok ? 'ok  ' : 'FAIL'}  ${r.name.padEnd(w)}  ${r.detail}`);
const bad = results.filter(r => !r.ok).length, label = MODE === '--beta' ? 'beta verification' : MODE === '--real' ? 'real mailbox parity' : 'connect verification';
console.log(bad || !results.length ? `\n${bad} of ${results.length} checks FAILED` : `\n${label} passed (${results.length} checks)`);
done(bad || !results.length ? 1 : 0);
