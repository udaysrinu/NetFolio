#!/usr/bin/env python3
"""What not following a basket manager's rebalance has cost or saved you, recomputed every day.

    python3 rebalance_watch.py      -> _rebalance_watch.json (latest, per basket tag) + _rebalance_watch.csv (history)

Reads every `declined_rebalance_*` and `pending_rebalance_*` record in the private map that carries a
`counterfactual`: {date, legs: {SYMBOL: [signed_qty, price_then]}}, buys positive and sells negative, priced on the
day the manager's orders could have been placed. Following the manager differs from what you did only in those
legs, so the gap is

    sum(qty * (price_now - price_then))      positive: following would have been better; negative: you were right

The small net cash between the legs is treated as idle on both sides. Prices now are Yahoo's live quotes. A leg
with no price today is skipped and named, never guessed. Never fails the daily sync.
"""
import csv, datetime as dt, json, os, sys, urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
P = lambda n: os.path.join(HERE, n)


def gap(legs, now):
    """(gap in rupees, symbols with no price now)."""
    miss = [s for s in legs if now.get(s) is None]
    return round(sum(q * (now[s] - p) for s, (q, p) in legs.items() if s not in miss), 2), miss


def price(sym):
    base = sym.replace('-BE', '')
    for t in (f'{sym}.NS', f'{base}.NS', f'{base}.BO'):
        try:
            u = f'https://query1.finance.yahoo.com/v8/finance/chart/{t}?range=1d&interval=1d'
            m = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=12))['chart']['result'][0]['meta']
            if m.get('currency') == 'INR' and m.get('regularMarketPrice'):
                return m['regularMarketPrice']
        except Exception:
            pass
    return None


def main():
    M = json.load(open(P('_smallcase_map.json')))['batches']
    recs = [(b.get('tag') or k, key, r) for k, b in M.items() for key, r in b.items()
            if key.startswith(('declined_rebalance_', 'pending_rebalance_')) and isinstance(r, dict) and r.get('counterfactual')]
    syms = sorted({s for _, _, r in recs for s in r['counterfactual']['legs']})
    # today's price snapshot (_snapshot.py, earlier in the same sync) already priced every stock you hold
    import glob
    snaps = sorted(glob.glob(P('_holdings_*.json')), key=os.path.getmtime)
    snap = json.load(open(snaps[-1])) if snaps else {}
    now = {s: h['ltp'] for s, h in snap.get('holdings', {}).items()} if snap.get('asof') == dt.date.today().isoformat() else {}
    rest = [s for s in syms if now.get(s) is None]
    with ThreadPoolExecutor(8) as ex:
        now.update(zip(rest, ex.map(price, rest)))
    print(f'{len(syms) - len(rest)} legs priced from today\'s snapshot, {len(rest)} fetched')
    today, out, rows = dt.date.today().isoformat(), {}, []
    for tag, key, r in recs:
        cf = r['counterfactual']; g, miss = gap(cf['legs'], now)
        kind = 'declined' if key.startswith('declined') else 'pending'
        out.setdefault(tag, []).append({'key': key, 'kind': kind, 'since': cf['date'], 'gap': g, 'asof': today, 'missing': miss,
                                        'legs': cf['legs']})      # the Dashboard re-prices these on every refresh
        rows.append([today, tag, key, cf['date'], g])
        print(f'{tag:9} {kind:8} since {cf["date"]}: following would have made {g:+,.0f}' + (f'  (no price: {", ".join(miss)})' if miss else ''))
    json.dump(out, open(P('_rebalance_watch.json'), 'w'), indent=1)
    hist = P('_rebalance_watch.csv'); old = list(csv.reader(open(hist))) if os.path.exists(hist) else [['date', 'tag', 'rebalance', 'since', 'gap']]
    keep = [x for x in old if x[0] != today]                     # one row per rebalance per day: a rerun replaces it
    csv.writer(open(hist, 'w', newline='')).writerows(keep + rows)


if __name__ == '__main__':
    # self-check: sold 10 at 100 (now 90) and bought 5 at 200 (now 210): following made 100 + 50
    assert gap({'A': [-10, 100], 'B': [5, 200]}, {'A': 90, 'B': 210}) == (150, [])
    assert gap({'A': [-10, 100]}, {'A': None}) == (0, ['A'])
    try:
        main()
    except Exception as e:                                       # never block the sync on this
        print(f'rebalance watch skipped: {type(e).__name__}: {e}', file=sys.stderr)
