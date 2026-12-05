// Drive a headless Chrome with a throwaway profile over the DevTools protocol: no dependency, nothing of yours
// (no bookmarks, no tabs, nothing on your screen). Used by test_flows.mjs, and directly for screenshots:
//
//   node cdp.mjs steps.json
//   steps: [{"url"?, "load"?, "width"?, "height"?, "click"?, "js"?, "wait"?, "out"?}]
//
// `click` is a CSS selector, clicked with a real (trusted) mouse press at its centre, the way a person would.
import { spawn } from 'node:child_process';
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const CHROME = process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const sleep = ms => new Promise(r => setTimeout(r, ms));

export async function withPage(fn, { port = 9333 } = {}) {
  const profile = mkdtempSync(join(tmpdir(), 'nf-cdp-'));
  const chrome = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`,
    '--no-first-run', '--hide-scrollbars', '--window-size=1440,900', 'about:blank'], { stdio: 'ignore' });
  let target;
  for (let i = 0; i < 50 && !target; i++) {
    await sleep(200);
    try { target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === 'page'); } catch {}
  }
  if (!target) { chrome.kill(); throw new Error('headless Chrome did not start'); }
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise(r => ws.addEventListener('open', r, { once: true }));
  let id = 0; const pending = new Map(), errors = [];
  ws.addEventListener('message', e => {
    const m = JSON.parse(e.data);
    if (pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
    else if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
    else if (m.method === 'Runtime.consoleAPICalled' && (m.params.type === 'error' || m.params.type === 'assert'))
      errors.push(m.params.args.map(a => a.value ?? a.description ?? '').join(' '));
  });
  const send = (method, params = {}) => new Promise(r => { pending.set(++id, r); ws.send(JSON.stringify({ id, method, params })); });
  await send('Runtime.enable');
  // scrolls are instant, so a check right after a click sees the final position
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
  const page = {
    errors, sleep,
    size: (width, height = 900) => send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 2, mobile: width < 600 }),
    goto: async (url, wait = 4000) => { await send('Page.navigate', { url }); await sleep(wait); },
    eval: async js => {
      const r = await send('Runtime.evaluate', { expression: '{' + js + '}', awaitPromise: true, returnByValue: true });
      if (r.result?.exceptionDetails) throw new Error(`${r.result.exceptionDetails.text} ${r.result.exceptionDetails.exception?.description || ''}`);
      return r.result?.result?.value;
    },
    // a real click: scroll the element into view, then press and release the mouse at its centre
    click: async sel => {
      const box = await page.eval(`const e=document.querySelector(${JSON.stringify(sel)}); if(!e) null; else { e.scrollIntoView({block:'center'});
        const r=e.getBoundingClientRect(); ({x:r.left+r.width/2,y:r.top+r.height/2}); }`);
      if (!box) throw new Error('nothing matches ' + sel);
      for (const type of ['mousePressed', 'mouseReleased'])
        await send('Input.dispatchMouseEvent', { type, x: box.x, y: box.y, button: 'left', clickCount: 1 });
      await sleep(350);
    },
    type: async text => { await send('Input.insertText', { text }); },
    key: async key => { for (const type of ['keyDown', 'keyUp']) await send('Input.dispatchKeyEvent', { type, key, code: key, windowsVirtualKeyCode: key === 'Enter' ? 13 : 0 }); await sleep(350); },
    shot: async out => { const s = await send('Page.captureScreenshot', { format: 'png' }); writeFileSync(out, Buffer.from(s.result.data, 'base64')); },
  };
  await page.size(1440, 900);
  try { return await fn(page); }
  finally { ws.close(); chrome.kill(); await sleep(500); rmSync(profile, { recursive: true, force: true }); }
}

if (import.meta.url === pathToFileURL(process.argv[1] || '').href) {
  const steps = JSON.parse(readFileSync(process.argv[2], 'utf8'));
  await withPage(async p => {
    for (const s of steps) {
      if (s.width) await p.size(s.width, s.height || 900);
      if (s.url) await p.goto(s.url, s.load ?? 4000);
      if (s.click) await p.click(s.click);
      if (s.js) { const v = await p.eval(s.js); if (v !== undefined) console.log(JSON.stringify(v)); }
      await sleep(s.wait ?? 1200);
      if (s.out) { await p.shot(s.out); console.log('saved', s.out); }
    }
    if (p.errors.length) console.log('PAGE ERRORS:', JSON.stringify([...new Set(p.errors)].slice(0, 8)));
  });
}
