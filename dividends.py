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
import contextlib, io, json, os, re, sqlite3, sys, urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
P = lambda n: os.path.join(HERE, n)
DB = os.environ.get('STATEMENTLENS_DB') or os.path.expanduser('~/.statementlens/store.db')
LOOKS = re.compile(r'ACH ?C|ACH-CR|NACH|\bDIV', re.I)
NOISE = {'LTD', 'LIMITED', 'LIMI', 'LIMIT', 'INDIA', 'THE', 'AND', 'CO', 'OF', 'INC', 'PVT', 'INDUSTRIES', 'TECHNOLOGIES'}
squash = lambda s: re.sub(r'[^A-Z]', '', s.upper())


def credits():
    """Dividend-looking bank credits: [(date, description, rupees)]."""
    db = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
    rows = db.execute("select iso_date, description, minor from txns where direction = 'credit'").fetchall()
    return [(d, desc, m / 100) for d, desc, m in rows if desc and LOOKS.search(desc)]


def names(symbols):
    """{symbol: registered company name} from Yahoo's chart metadata (no key)."""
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
        return dict(ex.map(one, symbols))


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
    # 'ACHCr <mandate-id> COMPANY ...' or 'NACH- COMPANY ...': drop the prefix and the id, never the name
    body = squash(re.sub(r'^\s*(ACHCr\s+\S+|NACH-)\s*', '', desc.strip(), flags=re.I))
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
    by_basket = {}
    for r in out:
        for t, v in r['baskets'].items():
            by_basket[t] = round(by_basket.get(t, 0) + v, 2)
    json.dump({'source': f'bank credits in {os.path.basename(DB)}', 'dividends': out, 'by_basket': by_basket,
               'unmatched': unmatched}, open(P('_dividends.json'), 'w'), indent=1)
    print(f'{len(out)} dividends, Rs {sum(r["amount"] for r in out):,.2f}; {len(unmatched)} credit(s) not counted')
    for t, v in sorted(by_basket.items(), key=lambda kv: -kv[1]):
        print(f'   {t:16} Rs {v:>10,.2f}')
    for u in unmatched:
        print(f'   not counted: {u["date"]} {u["desc"][:48]:48} Rs {u["amount"]:>9,.2f}  ({u["why"]})')


if __name__ == '__main__':
    main()
