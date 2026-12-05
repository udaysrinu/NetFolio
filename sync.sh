#!/bin/bash
# The daily run, unattended: contract notes -> prices -> dividends -> company facts -> daily curve -> rebalance watch
# -> live.json -> the test gate.
#
#   ./sync.sh               run it now (what the scheduled job runs)
#   ./sync.sh --install     schedule it: weekdays at 21:00, after the day's contract note has arrived
#   ./sync.sh --uninstall   remove the schedule
#
# Steps run in order and stop at the first failure, because each one reads what the one before wrote.
# Output goes to _sync.log (private, git-ignored by the allowlist). A Mac notification appears only when
# something needs you: a step failed, a note was refused, or new trades arrived. It never says amounts.
# If the Mac is asleep at 21:00, launchd runs the job when it wakes, and the Gmail search looks back 45
# days, so a missed evening is caught up.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="${NETFOLIO_PYTHON:-python3}"
LOG="$HERE/_sync.log"
LABEL="com.netfolio.sync"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

notify() {   # title, message: plain words only, nothing personal (it can show on the lock screen)
  /usr/bin/osascript -e "display notification \"$2\" with title \"Netfolio\" subtitle \"$1\"" >/dev/null 2>&1 || true
}

case "${1:-}" in
  --install)
    py="$(command -v "$PY")"; node="$(command -v node)"
    [ -n "$py" ] && [ -n "$node" ] || { echo "need python3 and node on PATH to install" >&2; exit 1; }
    "$py" -c "import inboxkit, pikepdf, openpyxl, yfinance" || { echo "$py lacks the requirements (pip install -r requirements.txt)" >&2; exit 1; }
    mkdir -p "$(dirname "$PLIST")"
    {
      echo '<?xml version="1.0" encoding="UTF-8"?>'
      echo '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
      echo '<plist version="1.0"><dict>'
      echo "  <key>Label</key><string>$LABEL</string>"
      echo "  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$HERE/sync.sh</string></array>"
      echo '  <key>EnvironmentVariables</key><dict>'
      echo "    <key>PATH</key><string>$(dirname "$py"):$(dirname "$node"):/usr/bin:/bin:/usr/sbin:/sbin</string>"
      echo "    <key>NETFOLIO_PYTHON</key><string>$py</string>"
      echo '  </dict>'
      echo '  <key>StartCalendarInterval</key><array>'
      for d in 1 2 3 4 5; do echo "    <dict><key>Weekday</key><integer>$d</integer><key>Hour</key><integer>21</integer><key>Minute</key><integer>0</integer></dict>"; done
      echo '  </array>'
      echo "  <key>StandardOutPath</key><string>$HERE/_sync.launchd.log</string>"
      echo "  <key>StandardErrorPath</key><string>$HERE/_sync.launchd.log</string>"
      echo '</dict></plist>'
    } > "$PLIST"
    plutil -lint "$PLIST" >/dev/null || exit 1
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
    launchctl bootstrap "gui/$(id -u)" "$PLIST" && echo "scheduled: weekdays 21:00 ($PLIST)"
    exit $? ;;
  --uninstall)
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null; rm -f "$PLIST"; echo "unscheduled"; exit 0 ;;
esac

cd "$HERE" || exit 1
started="$(date '+%Y-%m-%d %H:%M:%S')"
echo "=== $started" >> "$LOG"
step() {   # name, command...: run it, keep its output in the log, stop the run if it fails
  local name="$1"; shift
  local out; out="$("$@" 2>&1)"; local rc=$?
  { echo "--- $name (exit $rc)"; echo "$out"; } >> "$LOG"
  if [ $rc -ne 0 ]; then
    notify "$name failed" "The daily sync stopped. Details: _sync.log"
    echo "=== FAILED at $name" >> "$LOG"; exit $rc
  fi
  LAST="$out"
}

# --check exits 1 on a refused note or a fill that disagrees with a tradebook, which is worth a stop
step "contract notes" "$PY" -u contract_notes.py --check
new="$(printf '%s\n' "$LAST" | sed -nE 's/^([0-9]+) new note\(s\).*/\1/p' | head -1)"
step "prices" "$PY" -u _snapshot.py
snap="$(ls -t _holdings_*.json 2>/dev/null | head -1)"
[ -n "$snap" ] || { notify "prices failed" "No price snapshot was written."; exit 1; }
# dividends change only with new bank credits, new trades or a map edit: skip the step otherwise
SLDB="${STATEMENTLENS_DB:-$HOME/.statementlens/store.db}"
step "dividend notices" "$PY" -u dividend_mails.py   # registrars' payment emails (only new ones are read)
if [ ! -f _dividends.json ] || [ "$SLDB" -nt _dividends.json ] || [ _contract_notes.json -nt _dividends.json ] || [ _smallcase_map.json -nt _dividends.json ] || [ _dividend_mails.json -nt _dividends.json ]; then
  step "dividends" "$PY" -u dividends.py        # bank credits from StatementLens, before build_live embeds them
else
  echo "--- dividends (skipped: no new credits, trades or map changes)" >> "$LOG"
fi
step "company facts" "$PY" -u fundamentals.py  # sector, P/E, beta...; a week old before refetch; never fails
step "US stocks" "$PY" -u us_stocks.py           # INDmoney's US account, from its order and deposit emails
step "Mutual funds" "$PY" -u mutual_funds.py     # fund folios from the depository's monthly statement, NAV from AMFI
step "daily curve" "$PY" -u _daily.py            # before build_live, which embeds its output
step "rebalance watch" "$PY" -u rebalance_watch.py  # what not following each manager rebalance has cost; never fails
step "build" "$PY" -u build_live.py "$snap"
step "test gate" "$PY" -u test_money.py
[ "${new:-0}" -gt 0 ] && notify "$new new contract note(s)" "Synced; every check passes."
echo "=== ok, ${new:-0} new note(s)" >> "$LOG"
tail -n 5000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"   # keep the log bounded
