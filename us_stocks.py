#!/usr/bin/env python3
"""US stocks held through INDmoney, from its own confirmation emails, valued in dollars and rupees.

    python3 us_stocks.py            -> _us_stocks.json (private), plus a summary

INDmoney sends no statement PDF for the US account. Each executed order gets its own email whose body
lists the facts ("Ticker: ACME Corp / Amount: $500 / Price: $25 / Shares: 20.000000"), and each deposit
gets one with the rupees paid and the dollars credited. inboxkit's fetch_text() reads those bodies; a mail
counts only if Gmail's DMARC and DKIM verdict says it came from indmoney.com AND its From is exactly the
transactions sender (marketing mail comes from other indmoney.com addresses). Cancelled orders change nothing
and are skipped.

Positions are the sum of executed buys minus sells, fractional shares kept. A company name maps to its ticker
through Yahoo's search (US listings only); `us_tickers` in the private map overrides a wrong guess. Prices:
Yahoo's last USD price and USD/INR (INR=X). Rupee cost is what the deposits actually cost per dollar (INDmoney's
conversion rate and GST included), so rupee profit includes both the stock move and the rupee's move.

Limits: dividends and any trade before the first email are invisible. Check the result once against the app.
"""
import contextlib, io, json, os, re, sys, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
P = lambda n: os.path.join(HERE, n)
SENDER = 'transactions@transactions.indmoney.com'
QUERY = f'from:{SENDER} ("order of" OR "US Stocks a/c")'
US_EXCH = {'NMS', 'NGM', 'NCM', 'NYQ', 'ASE', 'PCX', 'BTS', 'NAS'}       # Yahoo's codes for US venues
money = lambda s: float(s.replace(',', '').replace('$', '').replace('₹', ''))


def fields(text):
    """'Label:' lines followed by their value line -> {label: value}."""
    L = [l.strip() for l in text.splitlines() if l.strip()]
    return {L[i][:-1].strip().lower(): L[i + 1] for i in range(len(L) - 1) if L[i].endswith(':')}


def parse(subject, text):
    """One email -> ('trade', {...}) / ('deposit', {...}) / None."""
    m = re.match(r'(?i)(buy|sell) order of (.+?) for \$[\d,.]+ is successful', subject.strip())
    if m:
        f = fields(text)
        return 'trade', {'side': m.group(1).upper(), 'name': f.get('ticker', m.group(2)).strip(),
                         'usd': money(f['amount']), 'price': money(f['price']), 'shares': float(f['shares'])}
    if re.search(r'(?i)deposit of .* is credited', subject):
        f = fields(text)
        return 'deposit', {'inr': money(f['inr value']), 'usd': money(f['dollars'])}
    return None


def day_of(header):
    """An email Date header as the India date it arrived, YYYY-MM-DD."""
    import datetime as dt
    from email.utils import parsedate_to_datetime
    return parsedate_to_datetime(header).astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30))).date().isoformat()


def ticker(name, overrides):
    if name in overrides:
        return overrides[name]
    u = 'https://query1.finance.yahoo.com/v1/finance/search?' + urllib.parse.urlencode({'q': name, 'quotesCount': 8, 'newsCount': 0})
    q = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=15)).get('quotes', [])
    us = [x for x in q if x.get('quoteType') == 'EQUITY' and x.get('exchange') in US_EXCH]
    return us[0]['symbol'] if us else None


def last(sym):
    u = f'https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=1d&interval=1d'
    m = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=15))['chart']['result'][0]['meta']
    return m['regularMarketPrice'], m.get('chartPreviousClose')


def main():
    from email.utils import parseaddr
    with contextlib.redirect_stdout(io.StringIO()):
        import contract_notes as C                                   # the Google sign-in Netfolio already uses
    from inboxkit.inbox import GmailDocuments
    from inboxkit.secrets import SecretStore
    src = GmailDocuments(QUERY, app='netfolio', store=SecretStore('statementlens'), client_config=C.GOOGLE_CLIENT)
    # incremental: mails already parsed are kept from the last run and not downloaded again
    old = json.load(open(P('_us_stocks.json'))) if os.path.exists(P('_us_stocks.json')) else {}
    trades, deposits, refused = old.get('trades', []), old.get('deposits', []), old.get('refused', [])
    seen = {x['id'] for x in trades + deposits + refused if x.get('id')}
    for d in src.fetch_text(skip_ids=seen):
        why = d.authenticated('indmoney.com') or (None if parseaddr(d.sender)[1].lower() == SENDER else 'not the transactions sender')
        if why:
            refused.append({'date': d.date, 'subject': d.subject, 'why': why, 'id': d.message_id}); continue
        r = parse(d.subject, d.text)
        if r:
            (trades if r[0] == 'trade' else deposits).append({**r[1], 'date': d.date, 'day': day_of(d.date), 'id': d.message_id})
        else:
            refused.append({'date': d.date, 'subject': d.subject, 'why': 'not an order or deposit (cancelled)', 'id': d.message_id})
    if src.truncated:
        sys.exit('Gmail search hit its limit: raise it before trusting the positions')
    overrides = json.load(open(P('_smallcase_map.json'))).get('us_tickers', {}) if os.path.exists(P('_smallcase_map.json')) else {}
    pos = {}
    for t in trades:
        o = pos.setdefault(t['name'], {'name': t['name'], 'shares': 0.0, 'usd_cost': 0.0, 'trades': 0})
        sgn = 1 if t['side'] == 'BUY' else -1
        if sgn < 0 and o['shares']:                                   # a sale takes average cost off
            o['usd_cost'] -= o['usd_cost'] * min(1, t['shares'] / o['shares'])
        else:
            o['usd_cost'] += t['usd']
        o['shares'] += sgn * t['shares']; o['trades'] += 1
    inr_paid, usd_got = sum(x['inr'] for x in deposits), sum(x['usd'] for x in deposits)
    rate_paid = inr_paid / usd_got if usd_got else None             # rupees per dollar, charges included
    fx, fx_prev = last('INR=X')
    rows = []
    for o in pos.values():
        if o['shares'] < 1e-6:
            continue
        sym = ticker(o['name'], overrides); px, prev = last(sym) if sym else (None, None)
        val = o['shares'] * px if px else None
        rows.append({**o, 'ticker': sym, 'price': px, 'prev': prev, 'usd_value': val, 'avg': o['usd_cost'] / o['shares'],
                     'usd_pnl': val - o['usd_cost'] if val is not None else None,
                     'inr_cost': o['usd_cost'] * rate_paid if rate_paid else None, 'inr_value': val * fx if val is not None else None})
    out = {'source': f'{len(trades)} executed orders and {len(deposits)} deposits from {SENDER}', 'fx': fx, 'fx_prev': fx_prev,
           'rate_paid': rate_paid, 'deposited_inr': inr_paid, 'deposited_usd': usd_got, 'rows': rows, 'trades': trades,
           'deposits': deposits, 'refused': refused}
    json.dump(out, open(P('_us_stocks.json'), 'w'), indent=1)
    tv = sum(r['usd_value'] or 0 for r in rows); tc = sum(r['usd_cost'] for r in rows)
    print(f'{len(rows)} US stocks: ${tv:,.2f} now on ${tc:,.2f} cost ({tv - tc:+,.2f}); ₹{tv * fx:,.0f} at {fx:.2f}/$ '
          f'against ₹{inr_paid:,.0f} deposited ({rate_paid:.2f}/$ paid); {len(seen)} mail(s) already read, '
          f'{sum(1 for x in refused if x["why"].startswith("not an order"))} cancelled/other')
    for r in rows:
        print(f"   {r['ticker'] or '?':6} {r['name'][:24]:24} {r['shares']:11.6f} sh  avg ${r['avg']:,.2f}  now ${r['price'] or 0:,.2f}  {r['usd_pnl'] or 0:+,.2f}")
    for x in refused:
        if not x['why'].startswith('not an order'):
            print(f"   refused: {x['date'][:16]} {x['subject'][:50]} ({x['why']})")


if __name__ == '__main__':
    # self-check on a made-up confirmation, the shape INDmoney uses
    k, t = parse('BUY order of ACME Corp for $500 is successful',
                 'Your BUY order for ACME Corp is successful.\nTicker:\nACME Corp\nAmount:\n$500\nPrice:\n$25\nShares:\n20.000000\nOrder Type:\nLimit')
    assert (k, t) == ('trade', {'side': 'BUY', 'name': 'ACME Corp', 'usd': 500.0, 'price': 25.0, 'shares': 20.0}), t
    assert parse('Buy order of ACME Corp is cancelled', 'Ticker:\nACME Corp') is None
    assert parse('Your US Stocks a/c XX0000 | Deposit of $100.00 is credited', 'INR value:\n₹9,500\nDollars:\n$100.00') == ('deposit', {'inr': 9500.0, 'usd': 100.0})
    main()
