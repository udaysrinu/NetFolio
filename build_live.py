#!/usr/bin/env python3
"""Build live.json for dashboard.html from the map, a Kite holdings snapshot, and the tradebooks.

    python3 build_live.py _holdings_25sep.json

Why the MAP supplies quantities, not Kite: Kite applies a day's net SELLS to holdings at once but a net
BUY only settles T+1, so on a day with both, get_holdings understates the real position. The snapshot
supplies PRICES, and every row is reconciled as map == kite settled + t1.

Why the trades are ADJUSTED: dashboard.html's own FIFO knows nothing about bonuses, splits or
demergers, so it receives tradebook.adjusted_trades() - test_money.py asserts a plain FIFO over that
list reproduces tradebook.fifo() exactly.

Why map FILLS are appended: a Zerodha export is T+1, so trades done after its last date are in no
tradebook. Their realised gain was in neither half of "Combined P&L" - realised stopped at the export,
while holdings were already the post-trade book. Appended only for dates AFTER the last tradebook
trade, so the moment a newer export lands they drop out and the real rows take over. No duplicates.

Private output - never commit live.json.
"""
import json, os, sys
from collections import defaultdict
from tradebook import load_all, adjusted_trades, base, map_fills

HERE = os.path.dirname(os.path.abspath(__file__))
P = lambda n: os.path.join(HERE, n)


def _daily_rows():
    """The dashboard's portfolio-vs-Nifty curve. Empty unless _daily_perf.csv exists (python3 _daily.py)."""
    import csv
    f = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_daily_perf.csv')
    if not os.path.exists(f):
        return []
    num = lambda x: float(x) if x not in (None, '') else None     # an index with no close that day stays a gap
    return [{'d': r['date'], 'v': float(r['value']), 'twr': float(r['twr_pct']), 'nifty': float(r['nifty_pct']),
             'sensex': num(r.get('sensex_pct')), 'n500': num(r.get('n500_pct')), 'mid150': num(r.get('mid150_pct')), 'sml250': num(r.get('sml250_pct'))}
            for r in csv.DictReader(open(f))]



def _basket_extras():
    """Booked profit and dividends per basket and per stock, for the Dashboard's basket rows.
    Realised comes from attribute_sells.py (FIFO, dated basket membership); dividends from _dividends.json
    (dividends.py, bank credits), credited the same dated way. Missing either, that part is just empty."""
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    out = defaultdict(lambda: {'realised': 0.0, 'dividends': 0.0, 'syms': defaultdict(lambda: {'realised': 0.0, 'dividends': 0.0})})
    r = subprocess.run([sys.executable, os.path.join(here, 'attribute_sells.py'), '--json'], cwd=here, capture_output=True, text=True)
    line = next((l for l in r.stdout.splitlines() if l.startswith('JSON:')), None)
    if line:
        j = json.loads(line[5:])
        for tag, v in j['buckets'].items():
            out[tag]['realised'] = round(v, 2)
            for sym, x in j.get('syms', {}).get(tag, {}).items():
                out[tag]['syms'][sym]['realised'] = x
    dv = os.path.join(here, '_dividends.json')
    if os.path.exists(dv):
        for d in json.load(open(dv))['dividends']:
            for tag, x in d['baskets'].items():
                out[tag]['dividends'] = round(out[tag]['dividends'] + x, 2)
                out[tag]['syms'][d['s']]['dividends'] = round(out[tag]['syms'][d['s']]['dividends'] + x, 2)
    res = {t: {'realised': v['realised'], 'dividends': v['dividends'], 'syms': {s: dict(x) for s, x in v['syms'].items()}}
           for t, v in out.items()}
    rw = os.path.join(here, '_rebalance_watch.json')           # rebalance_watch.py: cost of not following the manager
    if os.path.exists(rw):
        for tag, w in json.load(open(rw)).items():
            res.setdefault(tag, {'realised': 0.0, 'dividends': 0.0, 'syms': {}})['watch'] = w
    return res

def _exit_prices(tr_rows, held, M):
    """Today's price, and the splits and bonuses since, for every stock you no longer hold, for the Dashboard's
    "If you had never sold". The page knows live prices only for what you hold, so without this every full exit
    dropped out of that comparison. A split after you sold also changes the share count you would have today:
    Yahoo reports bonuses as splits, so `splits` covers both. Renamed stocks use the map's price_aliases; a
    stock with no series left (no_price_series) is skipped, never guessed."""
    import urllib.request, datetime as dt
    from concurrent.futures import ThreadPoolExecutor
    alias, none = M.get('price_aliases', {}), set(M.get('no_price_series', []))
    first = {}
    for t in tr_rows:
        first[t['sym']] = min(first.get(t['sym'], t['date']), t['date'])
    gone = sorted(s for s in first if base(s) not in held and base(s) not in none)
    ist = lambda x: dt.datetime.fromtimestamp(x + 19800, dt.timezone.utc).date().isoformat()

    def one(s):
        name = alias.get(base(s), base(s)); p1 = int(dt.datetime.fromisoformat(first[s]).timestamp())
        for t in (f'{name}.NS', f'{name}.BO'):
            try:
                u = f'https://query1.finance.yahoo.com/v8/finance/chart/{t}?period1={p1}&period2={int(dt.datetime.now().timestamp())}&interval=1d&events=split'
                r = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=15))['chart']['result'][0]
                if r['meta'].get('currency') == 'INR' and r['meta'].get('regularMarketPrice'):
                    sp = [{'d': ist(e['date']), 'r': e['numerator'] / e['denominator']} for e in (r.get('events', {}).get('splits') or {}).values()]
                    return s, {'px': r['meta']['regularMarketPrice'], 'via': t, 'splits': sorted(sp, key=lambda x: x['d'])}
            except Exception:
                pass
        return s, None
    cache = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_exit_px.json')   # today's answers, reused all day
    old = json.load(open(cache)) if os.path.exists(cache) else {}
    if old.get('asof') == dt.date.today().isoformat() and set(gone) <= set(old['px']) | set(old.get('missing', [])):
        return {s: old['px'][s] for s in gone if s in old['px']}
    with ThreadPoolExecutor(12) as ex:
        got = {s: v for s, v in ex.map(one, gone) if v}
    json.dump({'asof': dt.date.today().isoformat(), 'px': got, 'missing': [s for s in gone if s not in got]}, open(cache, 'w'))
    return got


def _nps():
    """The latest NPS position from StatementLens's store, or None. The statement is monthly, so this is a month-end value."""
    import sqlite3
    db = os.environ.get('STATEMENTLENS_DB') or os.path.expanduser('~/.statementlens/store.db')
    if not os.path.exists(db):
        return None
    try:
        with sqlite3.connect(f'file:{db}?mode=ro', uri=True) as c:
            row = c.execute("select data from positions where kind='nps' order by as_of desc limit 1").fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    p = json.loads(row[0]); r = lambda paise: round(paise / 100, 2)
    return {'label': p['label'], 'as_of': p['as_of'], 'value': r(p['value']), 'contributed': r(p['contributed']),
            'withdrawn': r(p['withdrawn']), 'gain': r(p['gain']), 'xirr_pct': p.get('xirr_pct'),
            'schemes': [{'scheme': s['scheme'], 'value': r(s['value']), 'units': s['units'], 'nav': s['nav']} for s in p.get('schemes', [])]}


def main(snap_path):
    snap = json.load(open(P(snap_path) if not os.path.isabs(snap_path) else snap_path))
    asof, K = snap['asof'], snap['holdings']
    M = json.load(open(P('_smallcase_map.json')))
    alias = M.get('symbol_aliases', {})
    norm = lambda s: alias.get(s, alias.get(base(s), base(s)))

    # ---- positions from the map, one row per symbol
    agg = defaultdict(lambda: [0.0, 0.0])
    for b in M['batches'].values():
        for s, h in b['holdings'].items():
            a = agg[base(s)]; a[0] += h['q']; a[1] += h['q'] * h['avg']

    # ---- fills the tradebook cannot contain yet, from the map's own rebalance records
    trades, _, _ = load_all(verbose=False)
    # The Tracker page (and parity.mjs, which runs its code) seeds its trade list from _trades_seed.json.
    # It was a one-off snapshot, so when contract notes added real fills it fell behind and the page
    # disagreed with Python. Rewritten here from the same merged trades on every build, so it cannot lag.
    json.dump({f"{t['d']}|{t['x']}|{t['id']}": {k: t[k] for k in ('s', 'd', 't', 'q', 'p', 'id', 'x', 'tm', 'isin')}
               for t in trades}, open(P('_trades_seed.json'), 'w'))
    tb_last = max(t['d'] for t in trades)
    fills = [dict(f, oid=f['id']) for f in map_fills(M, tb_last, norm)]

    # shares bought ON the snapshot date: their day move runs from the FILL, not yesterday's close
    bought_today = defaultdict(lambda: [0.0, 0.0])
    for f in fills:
        if f['d'] == asof and f['t'] == 'buy':
            a = bought_today[f['s']]; a[0] += f['q']; a[1] += f['q'] * f['p']

    rows, bad = [], []
    for s, (q, cost) in sorted(agg.items()):
        k = K.get(s)
        if not k:
            bad.append(f'{s}: in the map, not in the snapshot')
            continue
        if abs(k['q'] - q) > 1e-6:
            bad.append(f'{s}: map {q:g} vs Kite {k["q"]:g}')
        ltp, close, avg = k['ltp'], k['close'], cost / q
        bq, bc = bought_today.get(s, (0.0, 0.0))
        dpnl = (q - bq) * (ltp - close) + (bq * ltp - bc)
        rows.append({'s': s, 'q': q, 'avg': round(avg, 4), 'ltp': ltp, 'close': close,
                     'pnl': round(q * (ltp - avg), 2), 'dpnl': round(dpnl, 2),
                     'day': round((ltp / close - 1) * 100, 2) if close else 0.0})
    for s in sorted(set(K) - set(agg)):
        bad.append(f'{s}: held at Kite, in no basket')
    if bad:
        print('DID NOT RECONCILE - live.json not written:')
        for b in bad:
            print('   ' + b)
        sys.exit(1)

    adj = adjusted_trades(trades, M.get('corporate_actions', []), norm=norm)
    tr_rows = [{'sym': t['s'], 'date': t['d'], 'type': t['t'], 'qty': float(t['q']), 'price': float(t['p']),
                'time': t.get('tm') or t['d']} for t in adj]
    # order ids are fixed-width and monotonic within a day, so they order same-day fills correctly
    tr_rows += [{'sym': f['s'], 'date': f['d'], 'type': f['t'], 'qty': f['q'], 'price': f['p'],
                 'time': f['d'] + 'T~' + f['oid']} for f in sorted(fills, key=lambda f: (f['d'], f['oid']))]

    iv = sum(r['q'] * r['avg'] for r in rows); mk = sum(r['q'] * r['ltp'] for r in rows)
    out = {
        '_note': 'Built by build_live.py. PRIVATE - never commit. Quantities from _smallcase_map.json, prices '
                 f'from {os.path.basename(snap_path)}. Every row reconciles map == Kite settled + t1.',
        'asof': asof, 'tradebook_last': tb_last, 'holdings': rows,
        'totals': {'invested': round(iv, 2), 'market': round(mk, 2), 'unrealised': round(mk - iv, 2),
                   'day_pnl': round(sum(r['dpnl'] for r in rows), 2), 'holdings': len(rows)},
        '_trades': tr_rows,
        # prices (and splits since) for stocks no longer held, for the Dashboard's never-sold comparison
        '_exit_px': _exit_prices(tr_rows, {base(r['s']) for r in rows}, M),
        # Daily performance from _daily.py (value, time-weighted return, Nifty), when it has been run.
        '_daily': _daily_rows(),
        # booked profit and dividends per basket and per stock (_basket_extras)
        '_baskets': _basket_extras(),
        # company facts per stock (fundamentals.py, Yahoo via yfinance) for the Dashboard's stock sheet
        '_fund': json.load(open(P('_fundamentals.json'))) if os.path.exists(P('_fundamentals.json')) else {},
        # every dividend (bank credit, with its company notice where one exists), notices the bank does not confirm,
        # and unclaimed reminders, for the Dashboard's Dividends page (dividends.py)
        '_divs': (lambda j: {k: j.get(k, []) for k in ('dividends', 'notices', 'unclaimed')})(json.load(open(P('_dividends.json'))))
                 if os.path.exists(P('_dividends.json')) else None,
        # US stocks held through INDmoney (us_stocks.py, from its confirmation emails), in dollars and rupees
        '_us': {k: v for k, v in json.load(open(P('_us_stocks.json'))).items() if k != 'refused'}
               if os.path.exists(P('_us_stocks.json')) else None,
        # mutual fund folios (mutual_funds.py, from the depository's monthly statement), valued at AMFI's NAV
        '_mf': {k: v for k, v in json.load(open(P('_mutual_funds.json'))).items() if k != 'seen'}
               if os.path.exists(P('_mutual_funds.json')) else None,
        # the pension account: the newest NPS statement StatementLens has read (its store, read-only), in rupees
        '_nps': _nps(),
        '_trades_note': f'{len(trades)} tradebook trades to {tb_last}, {len(adj) - len(trades)} synthetic '
                        f'corporate-action rows, and {len(fills)} map fills dated after {tb_last}.',
    }
    json.dump(out, open(P('live.json'), 'w'), indent=1)
    print(f'live.json: {len(rows)} holdings, asof {asof}, invested {iv:,.0f}, market {mk:,.0f}, '
          f'day {out["totals"]["day_pnl"]:+,.0f}')
    print(f'  _trades: {len(trades)} tradebook + {len(adj) - len(trades)} corporate-action + '
          f'{len(fills)} fills after {tb_last}')


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '_holdings.json')
