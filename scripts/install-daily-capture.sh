#!/bin/bash
# Install (or remove) the daily free-data capture as a macOS LaunchAgent.
#
# The free routine - availability, box scores, game context - costs nothing and
# needs to run every day for availability history to accumulate. Relying on
# remembering to run it is why the history was empty for six weeks. This makes it
# happen on its own.
#
# The bare command installs ONLY the free routine and spends nothing. The paid
# T-60 capture is opt-in behind --with-paid-auto, because it bills your own Odds
# API key on a timer. Before enabling it, read docs/model-evaluation-findings.md:
# the model whose evidence it collects was measured to have no edge.
#
#   ./scripts/install-daily-capture.sh            install the free routine only
#   ./scripts/install-daily-capture.sh --with-paid-auto   also install paid capture
#   ./scripts/install-daily-capture.sh --at 16:30 install at a different time
#   ./scripts/install-daily-capture.sh --status   is it loaded, when did it last run
#   ./scripts/install-daily-capture.sh --remove   unload and delete it

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.propcommander.daily-capture"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$REPO/logs/daily-capture.log"
# Second agent: the capped paid capture. Separate so the free routine keeps
# running untouched if the paid one is ever removed.
AUTO_LABEL="com.propcommander.auto-capture"
AUTO_PLIST="$HOME/Library/LaunchAgents/$AUTO_LABEL.plist"
AUTO_LOG="$REPO/logs/auto-capture.log"
AUTO_INTERVAL=1800
HOUR=10
MINUTE=0
# Opt-in. The bare command used to install the paid agent too, while this file's
# own header and its console output both promised it spent nothing. Anyone who
# cloned the repo, believed either statement, and ran the documented command got
# a job billing their own Odds API key every thirty minutes.
WITH_PAID_AUTO=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-paid-auto)
      WITH_PAID_AUTO=1
      shift
      ;;
    --remove)
      launchctl unload "$PLIST" 2>/dev/null || true
      launchctl unload "$AUTO_PLIST" 2>/dev/null || true
      rm -f "$PLIST" "$AUTO_PLIST"
      echo "Removed $LABEL and $AUTO_LABEL."
      exit 0
      ;;
    --remove-auto)
      launchctl unload "$AUTO_PLIST" 2>/dev/null || true
      rm -f "$AUTO_PLIST"
      echo "Removed $AUTO_LABEL. The free daily run is untouched."
      exit 0
      ;;
    --status)
      if launchctl list | grep -q "$AUTO_LABEL"; then
        echo "auto capture: loaded (every $((AUTO_INTERVAL/60)) min, capped)"
      else
        echo "auto capture: not loaded"
      fi
      [[ -f "$AUTO_LOG" ]] && { echo "--- last auto run ---"; tail -n 14 "$AUTO_LOG"; echo; }
      if launchctl list | grep -q "$LABEL"; then
        echo "loaded:   yes"
        launchctl list "$LABEL" 2>/dev/null | grep -E '"(LastExitStatus|PID)"' || true
      else
        echo "loaded:   no"
      fi
      echo "plist:    $PLIST"
      echo "log:      $LOG"
      [[ -f "$LOG" ]] && { echo "--- last run ---"; tail -n 20 "$LOG"; }
      exit 0
      ;;
    --at)
      HOUR="${2%%:*}"; MINUTE="${2##*:}"
      HOUR=$((10#$HOUR)); MINUTE=$((10#$MINUTE))
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2; exit 2
      ;;
  esac
done

if [[ ! -x "$REPO/.venv/bin/python" ]]; then
  echo "No virtualenv at $REPO/.venv - run 'pnpm setup' first." >&2
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents" "$REPO/logs"

cat > "$PLIST" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$REPO/.venv/bin/python</string>
        <string>$REPO/scripts/capture.py</string>
        <string>free</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$REPO</string>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>$HOUR</integer>
        <key>Minute</key>
        <integer>$MINUTE</integer>
    </dict>
    <!-- If the machine is asleep at the scheduled time, launchd runs the job
         once it wakes rather than skipping the day entirely. -->
    <key>RunAtLoad</key>
    <false/>
    <key>StandardOutPath</key>
    <string>$LOG</string>
    <key>StandardErrorPath</key>
    <string>$LOG</string>
    <!-- launchd gives a job 256 descriptors; an interactive shell here gets
         1048576. That 4096x gap hid a connection leak for weeks, because every
         manual run and all 350 tests had headroom the agent did not. The leak
         itself is fixed in apps/api/app/db.py - this is only a seatbelt, sized
         well above the ~400 descriptors a single game's ingest once peaked at. -->
    <key>SoftResourceLimits</key>
    <dict>
        <key>NumberOfFiles</key>
        <integer>8192</integer>
    </dict>
    <key>ProcessType</key>
    <string>Background</string>
</dict>
</plist>
PLIST_EOF

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"

printf 'Installed %s\n' "$LABEL"
printf '  runs      daily at %02d:%02d\n' "$HOUR" "$MINUTE"
printf '  command   .venv/bin/python scripts/capture.py free\n'
printf '  log       %s\n' "$LOG"
printf '  spends    nothing - paid capture stays manual\n\n'

if [[ "$WITH_PAID_AUTO" -ne 1 ]]; then
  printf 'Paid capture was NOT installed. It spends Odds API credits against your own key.\n'
  printf 'Add --with-paid-auto if you want it, and read docs/model-evaluation-findings.md first:\n'
  printf 'the model it collects evidence for was measured to have no edge over the market.\n\n'
  printf 'Check it:      ./scripts/install-daily-capture.sh --status\n'
  printf 'Remove it:     ./scripts/install-daily-capture.sh --remove\n'
  exit 0
fi

cat > "$AUTO_PLIST" <<AUTO_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$AUTO_LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$REPO/.venv/bin/python</string>
        <string>$REPO/scripts/capture.py</string>
        <string>auto</string>
        <string>--skip-free</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$REPO</string>
    <!-- Games sit in the capture band for 3.5 hours, so a half-hourly tick has
         several chances at each one. The first capture marks it done and the rest
         skip, so a short interval costs nothing extra. -->
    <key>StartInterval</key>
    <integer>$AUTO_INTERVAL</integer>
    <key>RunAtLoad</key>
    <false/>
    <key>StandardOutPath</key>
    <string>$AUTO_LOG</string>
    <!-- Errors go to their own file. When both streams shared one log, ten
         crashed captures were buried inside routine "nothing to capture" output
         and nobody noticed for a full day of spending. -->
    <key>StandardErrorPath</key>
    <string>${AUTO_LOG%.log}.err</string>
    <!-- See the note on the free agent above: 256 descriptors is launchd's
         default and it is what killed this job. -->
    <key>SoftResourceLimits</key>
    <dict>
        <key>NumberOfFiles</key>
        <integer>8192</integer>
    </dict>
    <key>ProcessType</key>
    <string>Background</string>
</dict>
</plist>
AUTO_EOF

launchctl unload "$AUTO_PLIST" 2>/dev/null || true
launchctl load "$AUTO_PLIST"

printf '\nInstalled %s\n' "$AUTO_LABEL"
printf '  runs      every %d minutes\n' "$((AUTO_INTERVAL/60))"
printf '  command   .venv/bin/python scripts/capture.py auto --skip-free\n'
printf '  log       %s\n' "$AUTO_LOG"
printf '  caps      400/month, 40/day, 100 reserve, stops at 20 game dates\n\n'
printf 'Check it:      ./scripts/install-daily-capture.sh --status\n'
printf 'Remove both:   ./scripts/install-daily-capture.sh --remove\n'
printf 'Remove paid:   ./scripts/install-daily-capture.sh --remove-auto\n'
