#!/usr/bin/env python3
"""A made-up mailbox for test_connect.mjs: locked PDFs and order emails in the shapes the real senders use.

    python3 fixtures_connect.py <dir>     -> <dir>/mailbox.json

Every name, number and password here is invented (ACME, BETA, PAN ABCDE1234F). The mailbox holds what Connect Gmail
must accept (two contract notes, a depository statement, a US order and deposit), what it must refuse (a note whose
sender fails Google's check, a note whose PDF is not locked) and one note locked with a password that is not the PAN.
"""
import base64, io, json, sys
import pikepdf

PAN, OTHER = 'ABCDE1234F', 'ACME1990'
ZERODHA, CDSL, IND = 'no-reply-contract-notes@reportsmailer.zerodha.net', 'eCAS@cdslstatement.com', 'transactions@transactions.indmoney.com'
b64 = lambda b: base64.urlsafe_b64encode(b).decode()


def pdf(lines, password=None):
    """One page of plain text lines, optionally locked."""
    esc = lambda s: s.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
    stream = 'BT /F1 9 Tf 40 800 Td 12 TL ' + ' '.join(f'({esc(l)}) Tj T*' for l in lines) + ' ET'
    doc = pikepdf.new()
    font = doc.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
    doc.pages.append(pikepdf.Page(pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 595, 842],
        Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)), Contents=doc.make_stream(stream.encode()))))
    out = io.BytesIO()
    doc.save(out, encryption=pikepdf.Encryption(user=password, owner='owner-' + password, R=6) if password else False)
    return out.getvalue()


def note(day, fills):
    """A contract note: fills are (order, trade, symbol, isin, side, qty, price). Buys are payable, in brackets."""
    flow = sum(q * p * (1 if side == 'S' else -1) for *_, side, q, p in fills)
    amt = lambda v: f'({abs(v):.2f})' if v < 0 else f'{v:.2f}'
    return ['ACME BROKING LTD', 'CONTRACT NOTE CUM TAX INVOICE', f'Trade date: {day}'] + [
        f'{o} 09:20:11 {t} 09:20:12 {s}-EQ/{isin} {side} NSE {q} {p:.4f} {amt(q * p * (1 if side == "S" else -1))}'
        for o, t, s, isin, side, q, p in fills] + [f'Pay in/Pay out obligation {amt(flow)}', f'Net amount receivable/(payable by client) {amt(flow)}']


def auth(domain):
    return (f'mx.google.com; dkim=pass header.i=@{domain} header.s=k1 header.b=x; spf=pass smtp.mailfrom=bounce@{domain}; '
            f'dmarc=pass (p=REJECT) header.from={domain}')


def mail(mid, sender, subject, date, *, pdf_bytes=None, text=None, results=None):
    dom = sender.split('@')[1]
    m = {'id': mid, 'from': sender.lower(), 'labelIds': ['INBOX'], 'payload': {'mimeType': 'multipart/mixed', 'headers': [
        {'name': 'Authentication-Results', 'value': results or auth(dom)}, {'name': 'From', 'value': f'Sender <{sender}>'},
        {'name': 'Subject', 'value': subject}, {'name': 'Date', 'value': date}], 'parts': []}, 'attachments': {}}
    if pdf_bytes is not None:
        m['payload']['parts'].append({'mimeType': 'application/pdf', 'filename': 'statement.pdf', 'body': {'attachmentId': 'a-' + mid}})
        m['attachments']['a-' + mid] = b64(pdf_bytes)
    if text is not None:
        m['payload']['parts'].append({'mimeType': 'text/plain', 'filename': '', 'body': {'data': b64(text.encode())}})
    return m


ACME, BETA = 'INE000A01018', 'INE000B01016'
buy = note('03/02/2026', [('1000000000000001', '5001', 'ACME', ACME, 'B', 10, 100.0)])
sell = note('10/03/2026', [('1000000000000002', '5002', 'ACME', ACME, 'S', 4, 120.0)])
later = note('01/04/2026', [('1000000000000003', '5003', 'BETA', BETA, 'B', 5, 50.0)])
statement = ['CONSOLIDATED ACCOUNT STATEMENT', 'FOR THE PERIOD FROM 01-03-2026', 'TO 31-03-2026',
             'AMC Name : Acme Mutual Fund', 'Scheme Name : Acme Flexi Fund - Direct Plan Scheme Code : AFDG',
             'Folio No : 123/0 Mode of Holding : Single', 'ISIN : INF000A01011 UCC : 1 RTA : CAMS',
             # the depository counts 12 shares where the trades leave 6: a 1:1 bonus after the sale
             f'{ACME} 12.000 -- -- -- 12.000 60.0000 720.00',
             'Flexi Fund - INF000A01011 123/0 100.5 20.0000 1,500.00 2,010.00 510.00 34.00', 'Grand Total 1,500.00 2,010.00']
BOX = [
    mail('m1', ZERODHA, 'Contract note for 03/02/2026', 'Tue, 03 Feb 2026 18:04:39 +0530', pdf_bytes=pdf(buy, PAN)),
    mail('m2', ZERODHA, 'Contract note for 10/03/2026', 'Tue, 10 Mar 2026 18:04:39 +0530', pdf_bytes=pdf(sell, PAN)),
    mail('m3-forged', ZERODHA, 'Contract note for 11/03/2026', 'Wed, 11 Mar 2026 18:04:39 +0530', pdf_bytes=pdf(buy, PAN),
         results='mx.google.com; dkim=fail header.i=@evil.example; spf=fail smtp.mailfrom=x@evil.example; dmarc=fail header.from=reportsmailer.zerodha.net'),
    mail('m4-open', ZERODHA, 'Contract note for 12/03/2026', 'Thu, 12 Mar 2026 18:04:39 +0530', pdf_bytes=pdf(buy)),
    mail('m5-other-password', ZERODHA, 'Contract note for 01/04/2026', 'Wed, 01 Apr 2026 18:04:39 +0530', pdf_bytes=pdf(later, OTHER)),
    mail('m6', CDSL, 'CDSL Consolidated Account Statement (CAS) for MAR2026', 'Mon, 06 Apr 2026 06:12:13 +0530', pdf_bytes=pdf(statement, PAN)),
    mail('m7', IND, 'BUY order of Apple for $500 is successful', 'Mon, 02 Mar 2026 20:00:00 +0530',
         text='Your BUY order for Apple is successful.\nTicker:\nApple\nAmount:\n$500\nPrice:\n$250\nShares:\n2.000000\nOrder Type:\nLimit\n'),
    mail('m8', IND, 'Your US Stocks a/c XX0000 | Deposit of $500.00 is credited', 'Sun, 01 Mar 2026 20:00:00 +0530',
         text='INR value:\n₹47,500\nDollars:\n$500.00\n'),
]
if __name__ == '__main__':
    json.dump({'pan': PAN, 'other_password': OTHER, 'messages': BOX}, open(sys.argv[1] + '/mailbox.json', 'w'))
    print(len(BOX), 'mails written')
