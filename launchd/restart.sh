#!/bin/bash
# Restarts Lotus on a Mac (as the user it runs as), but never while a worker is running: a restart kills Lotus's
# workers mid-task. Lotus keeps the workers it's running in logs/workers.json (listener.save_workers).
#
#   launchd/restart.sh           # restart once no worker is running, checking every 30 s (Ctrl-C to give up)
#   launchd/restart.sh --check   # exit 1, listing them, if a worker is running; 0 if Lotus is free to restart
#   launchd/restart.sh --now     # restart without checking (used after --check, as board-mode.sh does)
#
# The old check counted workers delegated against reports delivered in the day's log. It went wrong when a worker
# ended any other way (stopped, killed, hit its turn limit) or the session resumed: on 2026-11-10 it said -2 while two
# were running, and the restart cut them off.
set -e
cd "$(dirname "$0")/.."
. launchd/prefix.sh   # P: the launchd jobs' prefix (<P>.lotus)
running() {
  python3 - <<'PY'
import json, os, subprocess, sys
try: d = json.load(open("logs/workers.json"))
except (OSError, ValueError):
    # no list: free if Lotus isn't running; if it is, it's a version from before the list, so it can't be told
    if subprocess.run(["pgrep", "-f", "listen.py"], capture_output=True).returncode: sys.exit(0)
    print("  (this Lotus doesn't keep a list of its workers; check LotusOS, then use --now)"); sys.exit(1)
try: os.kill(d["pid"], 0)
except (OSError, KeyError, TypeError): sys.exit(0)            # the Lotus that wrote it is gone, and its workers with it
w = d.get("workers") or {}
for desc in w.values(): print("  " + desc)
sys.exit(1 if w else 0)
PY
}
# the job is <prefix>.lotus, or <prefix>.jarvis on a Mac updated without rerunning launchd/install.sh (Dec 2026 rename)
J="$P.lotus"; launchctl print "gui/$(id -u)/$J" >/dev/null 2>&1 || ! launchctl print "gui/$(id -u)/$P.jarvis" >/dev/null 2>&1 || J="$P.jarvis"
case "$1" in
  --check) out=$(running) || { echo "Not restarting: Lotus has workers running (try again when they've reported back):"; echo "$out"; exit 1; } ;;
  --now) launchctl kickstart -k "gui/$(id -u)/$J"; echo "Lotus restarted." ;;
  "") until out=$(running); do echo "$(date +%H:%M) waiting for:"; echo "$out"; sleep 30; done
      launchctl kickstart -k "gui/$(id -u)/$J"; echo "Lotus restarted." ;;
  *) echo "usage: $0 [--check|--now]"; exit 2 ;;
esac
