#!/usr/bin/env python3
"""Mutual funds held directly with fund houses (not in the demat account), from the depository's monthly statement.

    python3 mutual_funds.py            -> _mutual_funds.json (private), plus a summary

CDSL mails a Consolidated Account Statement every month. Its "MF Folios" pages name each scheme, and its closing
table gives one row per scheme: ISIN, folio, units, NAV, amount invested, value. inboxkit fetches the PDF; it counts
only if Gmail's DMARC and DKIM verdict says it came from cdslstatement.com, its From is exactly the statement
sender, and the PDF is password-locked (a genuine one always is). The PAN that opens it is read from the keychain
and kept in memory only.

Units and the amount invested are as of the statement's month end. The NAV is refreshed from AMFI's public daily
file (one download of every scheme's NAV, keyed by ISIN; nothing about you is sent), so the value is today's.

The same statement lists every share held in every demat account, by ISIN (`equity`): the depository's own count,
which a page can check its trade-derived holdings against (a split or bonus changes the count, not the cost).

A fund held in a demat account instead (some apps buy funds that way) is on the demat pages: units and value, but
no amount invested, so it is listed without a cost or a profit. Exchange-traded funds are left out: they are bought
like shares and are already in the stock holdings. AMFI's scheme name says which is which.

Limits: a purchase or redemption after the statement's month end shows up with the next statement. No XIRR yet: that needs every
purchase date, which is spread over the older monthly statements.
"""
import contextlib, io, json, os, re, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
P = lambda n: os.path.join(HERE, n)
SENDER = 'ecas@cdslstatement.com'
QUERY = f'from:{SENDER} "Consolidated Account Statement" has:attachment filename:pdf newer_than:100d'
AMFI = 'https://portal.amfiindia.com/spages/NAVAll.txt'
num = lambda s: float(s.replace(',', ''))
# ISIN, then (after a folio or adviser code that moves about between months) units, NAV, amount invested, value.
# The layout changes from month to month, so only this run of four numbers is relied on, and the Grand Total checks it.
# a demat holding: ISIN ... closing balance, three dashes (pledged, frozen...), free balance, price, value
DEMAT = re.compile(r'\b(IN[EF][0-9A-Z]{9})\b.*?\s[\d,]+\.\d{3}\s+--\s+--\s+--\s+([\d,]+\.\d{3})\s+([\d,]+\.\d{4})\s+([\d,]+\.\d\d)\s*$')
ROW = re.compile(r'\b(INF[0-9A-Z]{9})\b.*?\s([\d,]+\.?\d*)\s+([\d,]+\.\d+)\s+([\d,]+\.\d\d)\s+([\d,]+\.\d\d)(?=\s|$)')


def parse(text):
    """One statement's text -> {as_of, funds: [{isin, name, amc, folio, units, nav, invested, value}]}. Raises if its sums fail."""
    m = re.search(r'TO\s+(\d\d)-(\d\d)-(\d{4})', text)
    if not m:
        raise ValueError('no statement period')
    names, amc, scheme, folio = {}, None, None, ''
    for line in text.splitlines():
        if (a := re.match(r'AMC Name\s*:\s*(.+)', line)):
            amc = a.group(1).strip()
        elif (s := re.match(r'Scheme Name\s*:\s*(.+?)\s+Scheme Code\s*:', line)):
            scheme = s.group(1).strip()
        elif (f := re.match(r'Folio No\s*:\s*(\S+)', line)):
            folio = f.group(1)
        elif (i := re.match(r'ISIN\s*:\s*(INF[0-9A-Z]{9})', line)) and scheme:
            names[i.group(1)] = (scheme, amc, folio); scheme = None
    funds = []
    for line in text.splitlines():
        r = ROW.search(line)
        if r and r.group(1) in names:                      # demat rows (ETFs) have no folio page, so they never match
            isin, units, nav, inv, val = r.groups()
            funds.append({'isin': isin, 'name': names[isin][0], 'amc': names[isin][1], 'folio': names[isin][2],
                          'units': num(units), 'nav': num(nav), 'invested': num(inv), 'value': num(val)})
    g = re.search(r'Grand Total\s+([\d,]+\.\d\d)\s+([\d,]+\.\d\d)', text)
    if funds and not g:
        raise ValueError('fund rows but no Grand Total to check them against')
    if g and (abs(sum(f['invested'] for f in funds) - num(g.group(1))) > 1 or abs(sum(f['value'] for f in funds) - num(g.group(2))) > 1):
        raise ValueError('fund rows do not add up to the statement\'s Grand Total')
    demat, equity = [], []                                 # INF... is a fund or ETF unit, INE... a share
    for line in text.splitlines():
        r = DEMAT.search(line)
        if r and abs(num(r.group(2)) * num(r.group(3)) - num(r.group(4))) < 1:
            if r.group(1).startswith('INF'):
                demat.append({'isin': r.group(1), 'units': num(r.group(2)), 'nav': num(r.group(3)), 'value': num(r.group(4))})
            else:
                equity.append({'isin': r.group(1), 'qty': num(r.group(2)), 'price': num(r.group(3))})
    return {'as_of': f'{m.group(3)}-{m.group(2)}-{m.group(1)}', 'funds': funds, 'demat': demat, 'equity': equity}


def navs(isins):
    """Today's NAV per ISIN from AMFI's daily file: 'code;ISIN growth;ISIN reinvestment;name;...;NAV;date' lines.
    The NAV and its date are the last two fields (AMFI has added columns between before)."""
    import ssl
    ctx = ssl.create_default_context()
    with contextlib.suppress(ImportError):                 # some Python builds ship without the CA that signs AMFI's site
        import certifi; ctx = ssl.create_default_context(cafile=certifi.where())
    out = {}
    text = urllib.request.urlopen(urllib.request.Request(AMFI, headers={'User-Agent': 'Mozilla/5.0'}), timeout=30, context=ctx).read().decode('utf-8', 'replace')
    for line in text.splitlines():
        c = line.split(';')
        if len(c) >= 6:
            for i in c[1:3]:
                if i in isins:
                    with contextlib.suppress(ValueError):
                        out[i] = (float(c[-2]), c[-1].strip(), ' '.join(c[3:-2]))
    return out


def main():
    from email.utils import parseaddr
    with contextlib.redirect_stdout(io.StringIO()):
        import contract_notes as C                                   # the Google sign-in Netfolio already uses
    from inboxkit.inbox import GmailDocuments
    from inboxkit.pdf import PdfDecryptor, PdfTextExtractor
    from inboxkit.secrets import SecretStore
    old = json.load(open(P('_mutual_funds.json'))) if os.path.exists(P('_mutual_funds.json')) else {}
    src = GmailDocuments(QUERY, app='netfolio', store=SecretStore('statementlens'), client_config=C.GOOGLE_CLIENT)
    out, note, seen = old, 'no newer statement', set(old.get('seen', []))
    for d in src.fetch(skip_ids=seen):                               # statements already read are not downloaded again
        seen.add(d.message_id)
        why = d.authenticated('cdslstatement.com') or (None if parseaddr(d.sender)[1].lower() == SENDER else 'not the statement sender') \
            or (None if C.locked(d.data) else 'PDF is not password-locked')
        if not why:
            pan = SecretStore('netfolio').get('pan') or sys.exit('no PAN in the keychain: security add-generic-password -s netfolio -a pan -w')
            try:
                got = parse(PdfTextExtractor().extract(PdfDecryptor().decrypt(d.data, {'pan': pan})))
            except Exception as e:                                   # refuse the statement, keep the last good one, say so
                why = str(e)
        if why:
            print(f'   refused: {d.subject[:60]} ({why})'); continue
        if got['as_of'] > out.get('as_of', ''):
            out = got; note = f'statement to {got["as_of"]} read'
    out['seen'] = sorted(seen)
    if not out.get('funds') and not out.get('demat'):
        print('no mutual funds found'); return
    try:
        live = navs({f['isin'] for f in out['funds'] + out.get('demat', [])})
    except Exception as e:                                           # AMFI down: keep the last NAV, say so
        live = {}; print(f'   AMFI NAV not refreshed ({e}); showing the last known NAV')
    for f in out.pop('demat', []):                                   # sort the demat-held ones once: fund or ETF
        name = live.get(f['isin'], (0, 0, ''))[2]
        if name and not re.search(r'(?i)\bETF\b|exchange traded', name):
            out['funds'].append({**f, 'name': name, 'amc': '', 'folio': '', 'invested': None, 'demat': True})
        elif not name:
            print(f"   {f['isin']}: held in demat, not in AMFI's file today, left out")
    for f in out['funds']:
        if f['isin'] in live:
            f['nav'], f['nav_date'] = live[f['isin']][:2]
            f['value'] = round(f['units'] * f['nav'], 2)
    out['source'] = f'CDSL statement to {out["as_of"]} from {SENDER}; NAV from AMFI'
    json.dump(out, open(P('_mutual_funds.json'), 'w'), indent=1)
    C = [f for f in out['funds'] if f['invested'] is not None]
    inv, val, all_ = sum(f['invested'] for f in C), sum(f['value'] for f in C), sum(f['value'] for f in out['funds'])
    print(f'{len(out["funds"])} mutual funds worth ₹{all_:,.0f}; the {len(C)} with a known cost: ₹{val:,.0f} on ₹{inv:,.0f} invested ({val - inv:+,.0f}); {note}')
    for f in out['funds']:
        print(f"   {f['name'][:44]:44} {f['units']:11.3f} u  NAV {f['nav']:9.4f} ({f.get('nav_date', 'statement')})  ₹{f['value']:,.0f}")


if __name__ == '__main__':
    # self-check on a made-up statement, the shape CDSL uses
    T = ('FOR THE PERIOD FROM 01-01-2026\nTO 31-01-2026\nAMC Name : Acme Mutual Fund\n'
         'Scheme Name : Acme Flexi Fund - Direct Plan Scheme Code : AFDG\nFolio No : 123/0 Mode of Holding : Single\n'
         'ISIN : INF000A01011 UCC : 1 RTA : CAMS\n'
         'INF000B01019 ACME FUND 10.000 -- -- -- 10.000 20.0000 200.00\n'
         'Flexi Fund - INF000A01011 123/0 100.5 20.0000 1,500.00 2,010.00 510.00 34.00\nGrand Total 1,500.00 2,010.00\n')
    # another month's layout: the folio wraps onto other lines and cost columns follow the value
    assert parse(T.replace('INF000A01011 123/0 100.5', 'INF000A01011 DIRECT 100.5').replace('2,010.00 510.00', '2,010.00 0 .65 0 510.00'))['funds'][0]['units'] == 100.5
    assert parse(T) == {'as_of': '2026-01-31', 'funds': [{'isin': 'INF000A01011', 'name': 'Acme Flexi Fund - Direct Plan',
        'amc': 'Acme Mutual Fund', 'folio': '123/0', 'units': 100.5, 'nav': 20.0, 'invested': 1500.0, 'value': 2010.0}],
        'demat': [{'isin': 'INF000B01019', 'units': 10.0, 'nav': 20.0, 'value': 200.0}], 'equity': []}, parse(T)
    assert parse(T + 'INE000A01018 12.000 -- -- -- 12.000 50.0000 600.00\n')['equity'] == [{'isin': 'INE000A01018', 'qty': 12.0, 'price': 50.0}]
    try: parse(T.replace('Grand Total 1,500.00', 'Grand Total 1,600.00')); raise SystemExit('a wrong total was accepted')
    except ValueError: pass
    main()
