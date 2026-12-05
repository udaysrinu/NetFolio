# Netfolio

What you own and owe, priced and reconciled, for Indian investors. It starts with stocks and smallcase
baskets: every trade FIFO-matched the way Zerodha does it, cost basis that equals Kite's own average, and
daily performance against Nifty since your first trade. Mutual funds, US stocks and the NPS pension account
are counted too; FDs, loans and bank balances come next, adding up to net worth.

Trades arrive by themselves: Netfolio reads your broker's contract notes from Gmail, proves each one
was signed by the broker, and checks its sums before using it. No exports to download.

Netfolio runs on your own machine. Your trades, holdings and statements never leave it: this repo
is code only. Every file of personal data is git-ignored by an allowlist, so an accidental `git add .`
can't publish it.

Part of a small family:
- **[inboxkit](https://github.com/udaysrinu/inboxkit):** gets the documents out of Gmail: contract notes,
  CAS statements, loan/FD/NPS statements, unlocked and parsed.
- **[sharecase](https://github.com/udaysrinu/sharecase):** build and share stock baskets, sized to whole
  shares.
- **[StatementLens](https://github.com/udaysrinu/StatementLens):** spending, from bank and card statements.

> **Early and personal.** This was built for one account first. The core (FIFO, daily performance,
> attribution, the invariant checks) is generic, but expect rough edges.

How it fits together, with diagrams: **[ARCHITECTURE.md](ARCHITECTURE.md)**.

## Try it without your data

    python3 demo.py               a made-up portfolio, run through the real pipeline, served on :8901

It invents three baskets of large caps traded since 2023 at real NSE closes, then runs the same scripts
on them as on your own data, test gate included. It works in a temporary folder and on its own port, so it
never touches your files or your saved pages. Every screenshot below comes from it.

## Screenshots

![The Dashboard on the demo portfolio: combined profit with realised, unrealised and worth-now tiles, and the start of the basket list](docs/img/dashboard.png)

![Each basket opens to its stocks, biggest fall first, above the best and worst holdings across all baskets](docs/img/dashboard-baskets.png)

![Portfolio vs Nifty 50, time-weighted and cash-flow adjusted since the first trade, above realised profit by month](docs/img/dashboard-performance.png)

![Realised by month, with a month opened to show each stock sold, its buy and sell prices and the profit booked](docs/img/dashboard-months.png)

![A stock's sheet: its price history with the buys and sells marked, what was booked, and what keeping the shares would be worth today](docs/img/stock-sheet.png)

![The same sheet further down: each sale against holding to today, with a total, then every trade](docs/img/stock-sheet-sales.png)

![The Tracker: each basket's invested, value, unrealised, return, realised and total, one basket opened to its holdings](docs/img/tracker.png)

## Run

The daily refresh, in this order:

    python3 contract_notes.py     new contract notes from Gmail -> _contract_notes.json (--check: vs tradebooks)
    python3 _snapshot.py          last price + previous close for every holding -> _holdings_<date>.json
    python3 us_stocks.py          US stocks from the broker's order and deposit emails, in dollars and rupees
    python3 mutual_funds.py       mutual funds from the depository's monthly statement, valued at AMFI's daily NAV
    python3 _daily.py [start]     daily value, P&L and time-weighted return vs Nifty -> _daily_perf.csv
    python3 build_live.py <snap>  reconcile the basket map, embed the daily curve, funds, US stocks and NPS -> live.json for the pages
    python3 test_money.py         the gate: every invariant on your data
    ./sync.sh                     all of the above in order, stopping at the first failure (--install: weekdays 21:00)
    node _devserver.mjs           serve the pages on http://localhost:8899 with your data injected

The first `contract_notes.py` run reads the whole mailbox; backfill long histories in windows with
`--since YYYY-MM-DD --until YYYY-MM-DD`. It needs your PAN in the keychain (it unlocks the PDFs):

    security add-generic-password -s netfolio -a pan -w

Gmail access needs a Google OAuth client of type *Desktop app* (Google Cloud console, APIs & Services,
Credentials, with the Gmail API enabled). Save its JSON as `~/.netfolio/gmail_client_secret.json`, or set
`NETFOLIO_GOOGLE_CLIENT_ID` and `NETFOLIO_GOOGLE_CLIENT_SECRET`. The first run opens Google's sign-in for read-only
Gmail access; the token stays in your keychain and nothing goes to the developer.

Reports:

    python3 tradebook.py          every trade: count, date range, coverage gaps
    python3 attribute_sells.py    realised P&L per basket, dated by who held the stock on the sale day
    python3 realised.py           realised per symbol, with uncosted sells flagged
    python3 dividends.py          dividends per stock and basket, matched from bank credits (StatementLens's store)

Needs Python 3.10+ (`pip install -r requirements.txt`) and Node 18+ for the page checks.

## Your data (stays on your machine, next to the code)

    _contract_notes.json    every fill and the day's charges, from the broker's signed contract notes.
    tradebook*.xlsx         optional Zerodha Console exports: older history and a cross-check. Merged
                            with the notes and deduped on (date, exchange, trade id), so overlaps are safe.
    _smallcase_map.json     which basket owns which shares, at what cost, and the account facts the
                            code must not hardcode: symbol aliases, price aliases for renamed tickers,
                            corporate actions, known quiet months, uncosted allotments.
    live.json               built by build_live.py; what the pages read.

## Rules, each from a real bug

1. **Never invent a cost.** A sale whose buy isn't in the data is reported as uncosted, never as profit.
2. **Derive or abstain.** A price that can't be observed is never 0, and an aliased price history is
   checked against your own trade prices before it is used.
3. **Membership is dated.** A sale belongs to whoever held the stock on the day it was sold.
4. **A check that can't fail teaches nothing.** Every invariant states what it would catch.

## Tests

    python3 tests/run.py      public tests on made-up trades (no data needed)
    python3 test_money.py     private invariants on YOUR data; skips cleanly when there is none

`test_money.py` also runs the sharecase pages' own JavaScript (`parity.mjs`) to prove the browser and
Python agree to the rupee, and feeds hostile input through them (`xss_test.mjs`). Set `SHARECASE_REPO`
if sharecase isn't checked out beside this repo.

MIT licensed.
