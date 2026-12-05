#!/usr/bin/env python3
"""Company facts for every stock you have traded: what the Dashboard's stock sheet shows beside the chart.

    python3 fundamentals.py          -> _fundamentals.json (private: the symbol list is your trading history)

Source: Yahoo Finance through the yfinance library (pip install yfinance). Per stock: name, sector and
industry, a description, trailing P/E, beta (Yahoo's: 5 years of monthly returns), trailing dividend yield,
the 52-week high and low (intraday), and market cap. These move slowly, so an entry is refetched only when it
is a week old; a stock Yahoo can't find keeps its last good entry, and none is ever made up. Never fails the
daily sync: stale company facts are better than no prices.
"""
import contextlib, datetime, io, json, os, re, sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, '_fundamentals.json')
MAX_AGE_DAYS = 7
SERIES = re.compile(r'-(BE|BZ|BL|IV)$')         # the Dashboard keys a stock the same way (SKEY)


def fetch(sym):
    """{facts} for one NSE/BSE symbol from Yahoo, or None. Tries the full symbol, then the base, NSE then BSE."""
    import yfinance as yf
    us = sym.startswith('US:')                       # a US listing held through INDmoney (us_stocks.py)
    base = SERIES.sub('', sym)
    for t in ([sym[3:]] if us else dict.fromkeys([f'{sym}.NS', f'{base}.NS', f'{base}.BO'])):
        try:
            i = yf.Ticker(t).info or {}
        except Exception:
            continue
        if i.get('currency') != ('USD' if us else 'INR') or not (i.get('longName') or i.get('shortName')):
            continue
        num = lambda k: i[k] if isinstance(i.get(k), (int, float)) else None
        dy = num('trailingAnnualDividendYield')
        return {'ticker': t, 'name': i.get('longName') or i.get('shortName'), 'sector': i.get('sector'),
                'industry': i.get('industry'), 'about': i.get('longBusinessSummary'), 'pe': num('trailingPE'),
                'beta': num('beta'), 'dy': round(dy * 100, 3) if dy is not None else None,
                'hi52': num('fiftyTwoWeekHigh'), 'lo52': num('fiftyTwoWeekLow'), 'mcap': num('marketCap'),
                'asof': datetime.date.today().isoformat()}
    return None


def main():
    with contextlib.redirect_stdout(io.StringIO()):
        import attribute_sells as A                  # every symbol you have traded, aliases applied
    syms = sorted({SERIES.sub('', A.norm(t['s'])) for t in A.trades})
    usf = os.path.join(HERE, '_us_stocks.json')
    if os.path.exists(usf):
        syms += ['US:' + r['ticker'] for r in json.load(open(usf))['rows'] if r.get('ticker')]
    old = json.load(open(OUT)) if os.path.exists(OUT) else {}
    cutoff = (datetime.date.today() - datetime.timedelta(days=MAX_AGE_DAYS)).isoformat()
    due = [s for s in syms if old.get(s, {}).get('asof', '') < cutoff]
    with ThreadPoolExecutor(4) as ex:                # ponytail: 4 at a time keeps Yahoo from rate-limiting
        got = dict(zip(due, ex.map(fetch, due)))
    new = {**old, **{s: v for s, v in got.items() if v}}
    json.dump(dict(sorted(new.items())), open(OUT, 'w'), indent=1)
    miss = [s for s, v in got.items() if not v]
    print(f'{len(syms)} stocks: {len(due) - len(miss)} refreshed, {len(syms) - len(due)} still fresh, '
          f'{len(miss)} not found on Yahoo{" (" + ", ".join(miss) + ")" if miss else ""}')


if __name__ == '__main__':
    try:
        main()
    except Exception as e:                           # never block the sync on company facts
        print(f'fundamentals skipped: {type(e).__name__}: {e}', file=sys.stderr)
