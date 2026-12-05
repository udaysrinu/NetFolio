#!/usr/bin/env python3
"""Dividends per stock and per basket, from the bank credits StatementLens already holds.

    python3 dividends.py            -> _dividends.json (private), plus a report of anything not matched

Kite has no dividend feed, and smallcase only knows its own baskets, but every dividend lands in the
bank account as an ACH/NACH credit naming the company ("NACH- ACME INDIA LIMIT"). Those credits
are read, read-only, from StatementLens's store (STATEMENTLENS_DB, default ~/.statementlens/store.db).

A credit becomes a dividend only if it names a stock that was actually held that day:
  - matched on the company's registered name (from Yahoo) or its symbol; a bank's own abbreviation
    that matches neither ("ABCL") is mapped by `dividend_aliases` in the private map;
  - credited to the basket that held the stock that day, the same dated rule realised profit uses
    (attribute_sells.held_on); held by two baskets, it is split by their current share counts.
Anything else is listed as unmatched and counted nowhere: derive or abstain.
"""
import contextlib, datetime as dt, io, json, os, re, sqlite3, sys, urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
P = lambda n: os.path.join(HERE, n)
DB = os.environ.get('STATEMENTLENS_DB') or os.path.expanduser('~/.statementlens/store.db')
# a dividend arrives as ACH/NACH, as SBI's registrar credit 'C<ref> <ref>COMPANY...', or (InvITs) as a NEFT naming the trust
LOOKS = re.compile(r'ACH ?C|ACH-CR|NACH|\bDIV|^\s*C\d{9,}\s+\d{9,}|^\s*NEFT\*|INVIT', re.I)
# company money that is not a dividend, and the broker's own payouts (a broker's own NEFT can carry the name of a fund house you hold an ETF of)
NOT_DIV = re.compile(r'BUY ?BACK|REFUND|REDEMP|ZERODHA', re.I)
NOISE = {'LTD', 'LIMITED', 'LIMI', 'LIMIT', 'INDIA', 'THE', 'AND', 'CO', 'OF', 'INC', 'PVT', 'INDUSTRIES', 'TECHNOLOGIES'}
squash = lambda s: re.sub(r'[^A-Z]', '', s.upper())


def bank_coverage():
    """(first day, last day, months with no rows) of the account dividends land in, from StatementLens's store."""
    db = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
    acc = db.execute("select account from txns where direction='credit' and description like 'ACHCr%' group by account order by count(*) desc limit 1").fetchone()
    days = [r[0] for r in db.execute('select iso_date from txns where account = ?', acc)] if acc else []
    if not days: return None
    ms = {d[:7] for d in days}; y, m, miss = int(min(days)[:4]), int(min(days)[5:7]), set()
    while f'{y}-{m:02d}' <= max(days)[:7]:
        if f'{y}-{m:02d}' not in ms: miss.add(f'{y}-{m:02d}')
        m += 1
        if m > 12: y, m = y + 1, 1
    return min(days), max(days), miss


def credits():
    """Dividend-looking bank credits: [(date, description, rupees)]."""
    db = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
    rows = db.execute("select iso_date, description, minor from txns where direction = 'credit'").fetchall()
    return [(d, desc, m / 100) for d, desc, m in rows if desc and LOOKS.search(desc) and not NOT_DIV.search(desc)]


def names(symbols):
    """{symbol: registered company name}: fundamentals.py's names first (already fetched), Yahoo for the rest."""
    fp = P('_fundamentals.json')
    known = {s: v['name'] for s, v in (json.load(open(fp)) if os.path.exists(fp) else {}).items() if v.get('name')}
    def one(s):
        for suf in ('.NS', '.BO'):
            try:
                u = f'https://query1.finance.yahoo.com/v8/finance/chart/{s}{suf}?range=1d&interval=1d'
                m = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=12))['chart']['result'][0]['meta']
                return s, m.get('longName') or m.get('shortName') or ''
            except Exception:
                pass
        return s, ''
    with ThreadPoolExecutor(12) as ex:
        return {**dict(ex.map(one, [s for s in symbols if s not in known])), **{s: known[s] for s in symbols if s in known}}


def keys(sym, name):
    """Strings whose presence in a squashed bank description identifies this stock."""
    words = [w for w in re.findall(r'[A-Za-z]+', name.upper()) if w not in NOISE]
    out = {squash(sym)} if len(squash(sym)) >= 3 else set()
    if words:
        out.add(squash(''.join(words[:2]))[:12])               # "ACME INDIA LIMITED" -> ACME
        if len(words[0]) >= 5:
            out.add(words[0])
        if len(words[0]) >= 3 and words[0] == squash(sym):
            out.add(words[0])                                    # a 3-letter name that is the symbol itself
    return {k for k in out if len(k) >= 3}


def match(desc, index, aliases, held_on_day=None):
    """The one symbol a description names, or None (no match, or more than one)."""
    # 'ACHCr <mandate-id> COMPANY', 'NACH- COMPANY', 'C<ref> <ref>COMPANY', 'NEFT*<ifsc>*<ref>*COMPANY': drop the prefix, keep the name
    body = squash(re.sub(r'^\s*(ACHCr\s+\S+|NACH-|C\d{9,}\s+\d{9,}|NEFT\*[^*]*\*[^*]*\*)\s*', '', desc.strip(), flags=re.I))
    found = lambda k: body.startswith(k) if len(k) < 4 else k in body   # a short key only as the first word
    for a, s in sorted(aliases.items(), key=lambda kv: -len(kv[0])):
        if found(squash(a)):
            return s
    hit = {s for s, ks in index.items() if any(found(k) for k in ks)}
    if len(hit) > 1 and held_on_day:                             # two names fit (a parent and its demerged child): the one held
        hit = {s for s in hit if held_on_day(s)} or hit
    if len(hit) > 1:                                             # then the symbol itself, then the longest key
        best = max(hit, key=lambda s: (squash(s) in index[s] and found(squash(s)), max(len(k) for k in index[s] if found(k))))
        hit = {best}
    return hit.pop() if hit else None


def main():
    with contextlib.redirect_stdout(io.StringIO()):
        import attribute_sells as A                              # dated basket membership, as for realised
    M = json.load(open(P('_smallcase_map.json')))
    trades = A.trades
    syms = sorted({t['s'] for t in trades} | {A.norm(s) for s in M.get('known_uncosted', {})})
    index = {s: keys(s, n) for s, n in names(syms).items()}
    aliases = M.get('dividend_aliases', {})
    qty_now = {}
    for b in M['batches'].values():
        for s, h in b['holdings'].items():
            qty_now.setdefault(A.norm(s), {})[b.get('tag')] = h['q'] if isinstance(h, dict) else h

    uncosted = {A.norm(s) for s in M.get('known_uncosted', {})}    # e.g. an IPO allotment: no trade, still held

    def held(sym, day):
        if sym in uncosted:
            return 1
        return sum(t['q'] * (1 if t['t'] == 'buy' else -1) for t in trades if t['s'] == sym and t['d'] <= day)

    out, unmatched = [], []
    for d, desc, amt in sorted(credits()):
        s = match(desc, index, aliases, lambda x: held(x, d) > 0)
        if not s:
            unmatched.append({'date': d, 'desc': desc, 'amount': amt, 'why': 'names no stock you traded'}); continue
        if held(s, d) <= 0:
            unmatched.append({'date': d, 'desc': desc, 'amount': amt, 'why': f'{s} not held that day'}); continue
        tags = A.held_on(s, d)
        if not tags:
            split = {'OUTSIDE BASKETS': amt}
        else:                                                    # ponytail: split by today's counts, not record-date counts
            w = {t: qty_now.get(s, {}).get(t, 0) for t in tags}
            tot = sum(w.values()) or len(w)
            split = {t: amt * ((w[t] / tot) if sum(w.values()) else 1 / len(w)) for t in tags}
        out.append({'date': d, 's': s, 'amount': amt, 'baskets': {t: round(v, 2) for t, v in split.items()}, 'desc': desc})
    # Company notices (dividend_mails.py) are the record of what each company paid; the bank confirms it arrived.
    # A notice that matches a bank credit (same stock, amount, within days of its payment date) is that same money.
    # A notice with no such credit counts only as `no bank data` (a month whose statement was never imported, or
    # before the data starts). `not in bank` (the bank covers that day and shows nothing) is listed for a look and
    # left out of every total: derive or abstain.
    notices = json.load(open(P('_dividend_mails.json'))) if os.path.exists(P('_dividend_mails.json')) else {}
    cov = bank_coverage(); used = set(); recon = []; told = set()
    for p in notices.get('payments', []):
        when = p.get('paid') or p.get('record') or ''
        if not when or held(p['s'], when) <= 0 and p['s'] not in uncosted:
            continue
        if (p['s'], when, p['net']) in told:                     # the same payment announced in a second email
            continue
        told.add((p['s'], when, p['net']))
        lo = (dt.date.fromisoformat(when) - dt.timedelta(days=5)).isoformat(); hi = (dt.date.fromisoformat(when) + dt.timedelta(days=20)).isoformat()
        hit = next((i for i, b in enumerate(out) if i not in used and b.get('source') != 'notice' and b['s'] == p['s']
                    and lo <= b['date'] <= hi and abs(b['amount'] - p['net']) <= max(1.0, 0.02 * p['net'])), None)
        if hit is not None:
            used.add(hit); out[hit]['notice'] = {k: p.get(k) for k in ('shares', 'dps', 'gross', 'tds', 'mode', 'registrar')}
            recon.append({**p, 'status': 'received'}); continue
        status = 'not in bank' if cov and cov[0] <= when <= cov[1] and when[:7] not in cov[2] else 'no bank data'
        recon.append({**p, 'status': status})
        if status == 'not in bank':          # the bank covers that day and shows no such credit: listed, never counted
            continue
        tags = A.held_on(p['s'], when)
        w = {t: qty_now.get(p['s'], {}).get(t, 0) for t in tags}; tot = sum(w.values())
        split = {'OUTSIDE BASKETS': p['net']} if not tags else {t: p['net'] * ((w[t] / tot) if tot else 1 / len(w)) for t in tags}
        out.append({'date': when, 's': p['s'], 'amount': p['net'], 'baskets': {t: round(v, 2) for t, v in split.items()},
                    'desc': f"notice: {p.get('company', '')} ({status})", 'source': 'notice', 'status': status})
    by_basket = {}
    for r in out:
        for t, v in r['baskets'].items():
            by_basket[t] = round(by_basket.get(t, 0) + v, 2)
    json.dump({'source': f'bank credits in {os.path.basename(DB)} + registrar notices', 'dividends': out, 'by_basket': by_basket,
               'unmatched': unmatched, 'notices': recon, 'unclaimed': notices.get('unclaimed', [])}, open(P('_dividends.json'), 'w'), indent=1)
    nb = [r for r in out if r.get('source') != 'notice']; nn = [r for r in out if r.get('source') == 'notice']
    print(f'{len(out)} dividends, Rs {sum(r["amount"] for r in out):,.2f}: {len(nb)} from the bank (Rs {sum(r["amount"] for r in nb):,.0f}, '
          f'{sum(1 for r in nb if r.get("notice"))} confirmed by a notice) + {len(nn)} from notices only (Rs {sum(r["amount"] for r in nn):,.0f}); '
          f'{len(unmatched)} credit(s) not counted')
    for u in notices.get('unclaimed', []):
        print(f"   UNCLAIMED (paid, never received): {u['s']} Rs {u['total']:,.2f}")
    for t, v in sorted(by_basket.items(), key=lambda kv: -kv[1]):
        print(f'   {t:16} Rs {v:>10,.2f}')
    for u in unmatched:
        print(f'   not counted: {u["date"]} {u["desc"][:48]:48} Rs {u["amount"]:>9,.2f}  ({u["why"]})')


if __name__ == '__main__':
    main()
