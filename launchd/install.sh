#!/bin/bash
# Install Lotus's launchd jobs for the logged-in user (run from the repo; `python3 wizard.py start` runs it for you):
#   <prefix>.lotus            listen.py (launchd/lotus.sh), kept alive, in the GUI session so macOS lets it use the mic
#   <prefix>.lotus-dashboard  dashboard.py, kept alive, on 127.0.0.1:$LOTUS_DASHBOARD_PORT (default 7861)
#   <prefix>.lotus-archive    archive.py every hour. No audio is kept by default; with LOTUS_KEEP_AUDIO=1, recordings are
#                              kept 48 h, or all of them in R2 when lotus.env has R2 keys
#   <prefix>.lotus-service     service.py, kept alive: the setup page (localhost:$LOTUS_SETUP_PORT, default 7862), the relay
#                              bridge to phone and browser rooms, and the hourly voiceprint sync from Lotus ID
# <prefix> is com.lotus unless LOTUS_LAUNCHD_PREFIX (lotus.env) says otherwise (launchd/prefix.sh). Each job reads
# lotus.env. A deployment can add or replace jobs in private/launchd-jobs.sh: it sets LAUNCHD_PREFIX and EXTRA_JOBS and
# defines extra_plists, which calls plist() like the jobs below (a job it writes again replaces the one here).
# Re-running reinstalls them. `launchd/install.sh remove` unloads and deletes them. Name one job to (re)install only it:
# `launchd/install.sh com.lotus.lotus-dashboard`. Reinstalling the lotus job restarts Lotus, which kills its running
# workers.
set -e
R="$(cd "$(dirname "$0")/.." && pwd)"; LA="$HOME/Library/LaunchAgents"
cd "$R"
PATHS="$R/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
. launchd/prefix.sh
EXTRA_JOBS=""; HOOK=private/launchd-jobs.sh
SERVICE_JOB="$P.lotus-service"   # a deployment's hook runs without it unless the hook sets SERVICE_JOB itself
[ -f "$HOOK" ] && { SERVICE_JOB=""; . "$HOOK"; }
# The jobs' time zone: LOTUS_TZ, else the deployment's (the hook's TZNAME), else this Mac's own
T=$(sed -n 's/^LOTUS_TZ=//p' lotus.env 2>/dev/null | tail -1 | tr -d "'\"")
TZNAME=${LOTUS_TZ:-${T:-${TZNAME:-$(readlink /etc/localtime 2>/dev/null | sed 's|.*/zoneinfo/||')}}}; TZNAME=${TZNAME:-UTC}
JOBS="$P.lotus $P.lotus-dashboard $P.lotus-archive $SERVICE_JOB $EXTRA_JOBS"
case "$1" in "$P".*) JOBS="$1" ;; esac
mkdir -p "$R/logs" "$LA"

plist() {   # label, schedule xml, log name, program arguments...
  case " $JOBS " in *" $1 "*) ;; *) return 0 ;; esac   # installing one job: leave the others' plists alone
  local label=$1 when=$2 log=$3; shift 3
  local args=""; for a in "$@"; do args+="<string>$a</string>"; done
  cat > "$LA/$label.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array>$args</array>
  <key>WorkingDirectory</key><string>$R</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$PATHS</string><key>TZ</key><string>$TZNAME</string></dict>
  <key>StandardOutPath</key><string>$R/logs/$log</string>
  <key>StandardErrorPath</key><string>$R/logs/$log</string>
  $when
</dict></plist>
PLIST
}

# Before the rename (Dec 2026) the jobs were <prefix>.jarvis*: stopped and removed, or both would run
for l in $JOBS; do
  o="$P.$(echo "${l#"$P".}" | sed 's/^lotus/jarvis/')"   # com.lotus.lotus-dashboard -> com.lotus.jarvis-dashboard
  [ "$o" = "$l" ] && continue
  launchctl bootout "gui/$(id -u)/$o" 2>/dev/null || true; rm -f "$LA/$o.plist"
done
for l in $JOBS; do
  launchctl bootout "gui/$(id -u)/$l" 2>/dev/null || true
  [ "$1" = remove ] && rm -f "$LA/$l.plist"
done
[ "$1" = remove ] && { echo "removed"; exit 0; }

KEEP="<key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>10</integer>"
# lotus.env's settings for the dashboard and archive too. No & in it: it goes into XML.
WITH_ENV='if [ -f lotus.env ]; then set -a; . ./lotus.env; set +a; fi; for v in $(compgen -e); do [ -n "${!v}" ] || unset "$v"; done; exec "$@"'
plist $P.lotus "$KEEP
  <key>LimitLoadToSessionType</key><string>Aqua</string><key>ProcessType</key><string>Interactive</string>" \
  lotus.log /bin/bash "$R/launchd/lotus.sh"
plist $P.lotus-dashboard "$KEEP
  <key>Nice</key><integer>10</integer>" \
  dashboard.log /bin/bash -c "$WITH_ENV" env "$R/.venv/bin/python" -u "$R/dashboard.py"
plist $P.lotus-archive "<key>StartInterval</key><integer>3600</integer><key>Nice</key><integer>15</integer>
  <key>LowPriorityIO</key><true/>" \
  archive.log /bin/bash -c "$WITH_ENV" env "$R/.venv/bin/python" -u "$R/archive.py"
plist $P.lotus-service "$KEEP
  <key>Nice</key><integer>5</integer>" \
  service.log /bin/bash -c "$WITH_ENV" env "$R/.venv/bin/python" -u "$R/service.py" run
if type extra_plists >/dev/null 2>&1; then extra_plists; fi

for l in $JOBS; do
  [ -f "$LA/$l.plist" ] || { echo "no job $l"; exit 1; }
  launchctl bootstrap "gui/$(id -u)" "$LA/$l.plist"
done
launchctl list | grep "$P\.lotus" || true
