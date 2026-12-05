#!/usr/bin/env python3
"""Dividends as the companies report them: the registrars' payment emails, checked against the bank.

    python3 dividend_mails.py        -> _dividend_mails.json (private), plus a reconciliation summary

When a company pays a dividend its registrar (KFintech, MUFG/Link Intime, Datamatics, Beetal, Purva, NDML, MCS,
MDPL, Masserv...) emails each shareholder a table: shares held on the record date, dividend per share, gross, tax
deducted, net, the date and mode of payment. The bank shows only the net credit, and only for months whose
statements were imported; the notice covers every payment and says how it was sent.

A notice counts only if Gmail's DMARC and DKIM verdict says it came from one of REGISTRARS (an unknown sender is
listed with the reason, never counted). Its company is matched to your symbol with dividends.py's matcher. Each
payment is then reconciled with the bank credits dividends.py found: `received` (a credit for that stock within days
of the payment date, same amount), `not in bank` (the bank data covers that date but shows no such credit: money
that may have gone elsewhere), or `no bank data` (a date the imported statements do not cover). Already-read mails
are skipped on the next run.
"""
import contextlib, datetime as dt, io, json, os, re, sqlite3, sys
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
P = lambda n: os.path.join(HERE, n)
OUT = P('_dividend_mails.json')
REGISTRARS = ('kfintech.com', 'karvy.com', 'mufg.com', 'linkintime.co.in', 'datamaticsrta.com', 'beetalfinancial.com',
              'purvashare.com', 'ndml.in', 'mcsregistrars.com', 'mdpl.in', 'mdplcorporate.com', 'masserv.com',
              'bigshareonline.com', 'skylinerta.com', 'cameoindia.com', 'integratedregistry.in', 'alankit.com')
QUERY = ('subject:(dividend OR distribution) (intimation OR payment OR credit OR remittance OR paid) '
         '-subject:AGM -subject:"general meeting" -subject:"deduction of tax" -subject:TDS -subject:"tax at source" '
         '-subject:"tax deduction" -subject:unclaimed')
UNCLAIMED_Q = 'subject:unclaimed (dividend OR distribution)'
MON = {m: i + 1 for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'])}


class Tables(HTMLParser):
    """Every table row of an HTML mail as a list of cell texts."""
    def __init__(self):
        super().__init__(); self.rows, self.row, self.cell, self.inc = [], None, [], False
    def handle_starttag(self, t, a):
        if t == 'tr': self.row = []
        elif t in ('td', 'th'): self.cell, self.inc = [], True
        elif t == 'br' and self.inc: self.cell.append(' ')
    def handle_endtag(self, t):
        if t in ('td', 'th') and self.row is not None:
            self.row.append(re.sub(r'\s+', ' ', ''.join(self.cell)).strip()); self.inc = False
        elif t == 'tr' and self.row is not None:
            if any(self.row): self.rows.append(self.row)
            self.row = None
    def handle_data(self, d):
        if self.inc: self.cell.append(d)


def num(v):
    """'***30.000' -> 30.0, 'Re. 0.80/-' -> 0.8, '₹ 22.00 per share' -> 22.0; None when there is no number."""
    m = re.search(r'\d[\d,]*\.?\d*', v.replace('*', ''))
    return float(m.group(0).replace(',', '')) if m else None


def day(v):
    """'12th August, 2024' / 'September 25, 2026' / '25/09/2026' / '20.07.2026' / '13-10-2026 ...' -> ISO date."""
    v = v.strip()
    m = re.search(r'\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b', v)
    if m: return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
    m = re.search(r'\b(\d{1,2})(?:st|nd|rd|th)?[\s-]+([A-Za-z]{3})[a-z]*[\s,.-]+(\d{4})', v)
    if m and m.group(2).lower() in MON: return dt.date(int(m.group(3)), MON[m.group(2).lower()], int(m.group(1))).isoformat()
    m = re.search(r'\b([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})', v)
    if m and m.group(1).lower() in MON: return dt.date(int(m.group(3)), MON[m.group(1).lower()], int(m.group(2))).isoformat()
    return None


FIELDS = [  # (field, label pattern), first match wins; '%' rows are rates, never amounts
    ('record', r'record date'), ('paid', r'date of (credit|payment|remittance|dispatch)|(credit|payment) date'),
    ('mode', r'mode of payment|payment mode'), ('tds_rate', r'%'), ('gross', r'gross'),
    ('tds', r'\btds\b|tax deducted'), ('dps', r'per (share|unit)|rate of (dividend|distribution)|dividend rate'),
    ('shares', r'(shares|units)\b.*(held|holding)|no\.? ?of (equity )?(shares|units)|number of (shares|units)'),
    ('net', r'\bnet\b|amount of (dividend|distribution)|amount (payable|paid|credited)'),
]


def parse(html, text):
    """The payments in one notice: a list of {shares, dps, gross, tds, net, paid, mode, record, kind}."""
    t = Tables(); t.feed(html or '')
    cols, kinds = {}, {}
    for r in t.rows:
        r = [c for c in r]
        while r and re.fullmatch(r'\d{1,2}\.?', r[0]): r = r[1:]          # a serial-number cell
        if len(r) < 2: continue
        label, vals = r[0].lower(), r[1:]
        if not label and all(not num(v) or re.search(r'(?i)dividend|distribution', v) for v in vals):
            kinds = {j: v for j, v in enumerate(vals)}; continue            # a header row naming each payment column
        f = next((f for f, pat in FIELDS if re.search(pat, label)), None)
        if not f: continue
        for j, v in enumerate(vals):
            if not v: continue
            c = cols.setdefault(j, {})
            if f in c: continue
            c[f] = (day(v) if f in ('paid', 'record') else v.strip() if f == 'mode' else num(v))
    out = []
    for j, c in sorted(cols.items()):
        if c.get('gross') is None and c.get('shares') and c.get('dps'): c['gross'] = round(c['shares'] * c['dps'], 2)
        if c.get('net') is None and c.get('gross') is not None: c['net'] = round(c['gross'] - (c.get('tds') or 0), 2)
        if c.get('net') is None: continue
        c.pop('tds_rate', None); c['kind'] = kinds.get(j, '')
        out.append(c)
    return out


def company(subject, html):
    """The paying company's name: from the subject, else the first table row."""
    s = re.sub(r'\s+', ' ', subject)
    for pat in (r'^(.+?\b(?:limited|ltd\.?|trust))\b', r'.*\bof (?:the )?([^-–|]+?\b(?:limited|ltd\.?|trust|invit))\b',
                r'^([^-–|]+?)\s*[-–|]'):
        m = re.search(pat, s, re.I)
        if m and not re.search(r'(?i)intimation|dividend|payment', m.group(1)): return m.group(1).strip(' .-')
    t = Tables(); t.feed(html or '')
    for r in t.rows[:3]:
        m = re.match(r'([A-Z][\w&.,\s]+?\b(?:LIMITED|Limited|LTD|Ltd|TRUST|Trust))\b', r[0])
        if m: return m.group(1).strip()
    return ''


def sender_ok(d, org):
    """None when Gmail's verdict proves the mail came from `org`. Its DMARC result when the domain publishes DMARC;
    several registrars publish none, and then a passing DKIM signature by `org` itself, which is DMARC's own
    alignment test, in Gmail's topmost Authentication-Results."""
    why = d.authenticated(org)
    if why != 'expected one DMARC result, found 0':
        return why
    from inboxkit.inbox import _auth_results
    auth = [v for k, v in d.headers if k.lower() == 'authentication-results']
    server, entries = _auth_results(auth[0]) if auth else (None, None)
    within = lambda h: h == org or h.endswith('.' + org)
    signer = lambda p: (p.get('header.d') or p.get('header.i', '').rsplit('@', 1)[-1]).lower()
    if server == 'mx.google.com' and entries and any(m == 'dkim' and r == 'pass' and within(signer(p)) for m, r, p in entries):
        return None
    return 'no DMARC published, and no passing DKIM signature by ' + org


def unclaimed(text):
    """An 'unclaimed dividend/distribution' reminder -> [{period, instrument, date, amount}] from its table rows."""
    out = []
    for m in re.finditer(r'(FY[\s-]*\d{2,4}\s*-\s*\d{2,4}(?:\s*Q\d)?|\d{4}-\d{2,4})\s+(\S+)\s+(\d{1,2}[-./]\d{1,2}[-./]\d{4})\s+([\d,]+\.\d{2})', text):
        out.append({'period': re.sub(r'\s+', ' ', m.group(1)), 'instrument': m.group(2), 'date': day(m.group(3)), 'amount': num(m.group(4))})
    return out


def coverage():
    """The bank's date coverage for dividends: (first, last, missing months) of the account they land in."""
    db = sqlite3.connect(f"file:{os.environ.get('STATEMENTLENS_DB') or os.path.expanduser('~/.statementlens/store.db')}?mode=ro", uri=True)
    acc = 'SBI ••5111'
    days = [r[0] for r in db.execute('select iso_date from txns where account = ?', (acc,))]
    if not days: return None
    ms = {d[:7] for d in days}; a, z = min(days), max(days)
    y, m, miss = int(a[:4]), int(a[5:7]), set()
    while f'{y}-{m:02d}' <= z[:7]:
        if f'{y}-{m:02d}' not in ms: miss.add(f'{y}-{m:02d}')
        m += 1
        if m > 12: y, m = y + 1, 1
    return a, z, miss


def main():
    from email.utils import parseaddr
    with contextlib.redirect_stdout(io.StringIO()):
        import contract_notes as C, dividends as V, attribute_sells as A
    from inboxkit.inbox import GmailDocuments
    from inboxkit.secrets import SecretStore
    M = json.load(open(P('_smallcase_map.json')))
    old = json.load(open(OUT)) if os.path.exists(OUT) else {}
    pays, refused, unparsed = old.get('payments', []), old.get('refused', []), old.get('unparsed', [])
    seen = {x['id'] for x in pays + refused + unparsed}
    src = GmailDocuments(QUERY, app='netfolio', store=SecretStore('statementlens'), client_config=C.GOOGLE_CLIENT)
    syms = sorted({t['s'] for t in A.trades} | {A.norm(s) for s in M.get('known_uncosted', {})})
    index = {s: V.keys(s, n) for s, n in V.names(syms).items()}
    aliases = M.get('dividend_aliases', {})
    for d in src.fetch_text(skip_ids=seen):
        host = parseaddr(d.sender)[1].lower().rsplit('@', 1)[-1]
        org = next((r for r in REGISTRARS if host == r or host.endswith('.' + r)), None)
        why = 'not a known registrar' if not org else sender_ok(d, org)
        if why:
            refused.append({'id': d.message_id, 'date': d.date, 'subject': d.subject, 'from': host, 'why': why}); continue
        html = d.html or (d.text if re.search(r'(?i)<(table|tr|td)\b', d.text) else '')
        name = company(d.subject, html)
        got = parse(html, d.text)
        sym = V.match(name, index, aliases) if name else None
        if not got or not sym:
            unparsed.append({'id': d.message_id, 'date': d.date, 'subject': d.subject, 'company': name,
                             'why': 'no payment table' if not got else 'company not matched to a stock'}); continue
        for g in got:
            pays.append({'id': d.message_id, 'mail_date': d.date, 'registrar': org, 'company': name, 's': sym, **g})
    if src.truncated:
        sys.exit('Gmail search hit its limit: raise it before trusting the notices')
    # unclaimed reminders: paid by the company (usually a paper draft) but never received; the latest letter per company wins
    uc = {}
    for d in GmailDocuments(UNCLAIMED_Q, app='netfolio', store=SecretStore('statementlens'), client_config=C.GOOGLE_CLIENT).fetch_text():
        host = parseaddr(d.sender)[1].lower().rsplit('@', 1)[-1]
        org = next((r for r in REGISTRARS if host == r or host.endswith('.' + r)), None)
        if not org or sender_ok(d, org): continue
        rows = unclaimed(d.text)
        name = company(d.subject, d.html) or d.subject
        sym = V.match(name, index, aliases) or V.match(d.text[:400], index, aliases)
        if rows and sym and sym not in uc:
            uc[sym] = {'s': sym, 'letter': d.date, 'subject': d.subject, 'items': rows, 'total': round(sum(r['amount'] for r in rows), 2)}

    new = {'payments': sorted(pays, key=lambda p: (p.get('paid') or '', p['s'])), 'unclaimed': list(uc.values()),
           'refused': refused, 'unparsed': unparsed}
    if new != old:                                   # rewrite only on change: the sync's dividends step keys off this file's age
        json.dump(new, open(OUT, 'w'), indent=1)
    print(f"{len(pays)} payments in {len({p['id'] for p in pays})} registrar notices: Rs {round(sum(p['net'] for p in pays)):,} net "
          f"(tax deducted Rs {round(sum(p.get('tds') or 0 for p in pays)):,}); {len(uc)} unclaimed reminder(s) "
          f"Rs {round(sum(u['total'] for u in uc.values())):,}; {len(refused)} refused (sender), {len(unparsed)} not read")
    for u in uc.values():
        print(f"   UNCLAIMED: {u['s']:11} Rs {u['total']:,.2f} " + ', '.join(f"{i['period']} ({i['date']})" for i in u['items']))


if __name__ == '__main__':
    # self-checks on made-up notices, both layouts the registrars use
    row = lambda *c: '<tr>' + ''.join(f'<td>{x}</td>' for x in c) + '</tr>'
    one = '<table>' + row('3.', 'No. of Shares held', '4') + row('Dividend Per Share (₹)', '₹ 20.00') + row('Gross Amount of Dividend (₹)', '80.00') \
        + row('Tax deducted (TDS) (₹)', '0.00') + row('Rate at which tax is deducted (%)', '0.00') + row('Amount of Dividend (₹)', '80.00') \
        + row('Date of Credit', '20.07.2026') + row('Mode of Payment', 'NACH') + '</table>'
    g = parse(one, '')
    assert g == [{'shares': 4.0, 'dps': 20.0, 'gross': 80.0, 'tds': 0.0, 'net': 80.0, 'paid': '2026-07-20', 'mode': 'NACH', 'kind': ''}], g
    two = '<table>' + row('', 'Final Dividend', 'Interim Dividend') + row('Shares held as on Record date', '32', '32') \
        + row('Dividend Per Shares (₹)', '₹ 22.00 per share', '₹ 5.00 per share') + row('Net Dividend (₹)', '704.00', '160.00') + '</table>'
    g = parse(two, '')
    assert [(x['kind'], x['net']) for x in g] == [('Final Dividend', 704.0), ('Interim Dividend', 160.0)], g
    assert day('12th August, 2024') == '2024-08-12' and day('September 25, 2026') == '2026-09-25' and day('13-10-2026 BY X') == '2026-10-13'
    assert company('ACME Industries Limited - Intimation of payment of Interim Dividend', '') == 'ACME Industries Limited'
    assert company('Intimation regarding payment of Final Dividend of ACME Controls Limited', '') == 'ACME Controls Limited'
    main()
