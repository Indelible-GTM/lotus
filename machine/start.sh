#!/bin/sh
# Starts a company's Lotus on its Fly machine. Everything that must survive a restart or a new image lives on the
# volume at $LOTUS_HOME (/data):
#   company/      the company folder: config.json, CLAUDE.md, whisper-words.txt, spk/voiceprints.npz (synced from the
#                 portal by machine/agent.py), transcripts/ (store.py), and the workers' working directory
#   logs/         lines, the day's session, Lotus's events      recordings/   empty, unless LOTUS_KEEP_AUDIO=1:
#                 then the board's audio, kept 2 days here (and for good in R2 when the machine has R2 keys: archive.py)
#   claude-profiles/, repo-stubs/   machine/cloud_session.py (Claude Code as a person)
#   tools/        what the workers added themselves: bin/ (on the PATH), skills/, TOOLS.md
#   tailscale/    the machine's Tailscale identity (it stays the same device across restarts)   ssh/   its SSH key
# The machine holds no tool tokens: the portal's proxy adds them (LOTUS_PORTAL, LOTUS_COMPANY, LOTUS_PROXY_KEY).
set -e
# Secrets set before the rename (Dec 2026) are called JARVIS_*: each is used as its LOTUS_* name unless that is set too.
for v in $(env | sed -n 's/^JARVIS_\([A-Z0-9_]*\)=.*/\1/p'); do eval "[ -n \"\${LOTUS_$v+x}\" ] || export LOTUS_$v=\"\$JARVIS_$v\""; done
H=${LOTUS_HOME:-/data}
mkdir -p "$H/company/spk" "$H/company/transcripts" "$H/logs" "$H/recordings" "$H/claude-profiles" "$H/repo-stubs"
ln -sfn /opt/spk-models "$H/company/spk/models"
for p in logs recordings; do rm -rf "/app/$p"; ln -s "$H/$p" "/app/$p"; done
# Claude Code keeps its sessions in ~/.claude (and settings in ~/.claude.json). On Fly the root filesystem is reset on
# every restart, so they live on the volume: otherwise the day's session (logs/session-*.txt) can't be resumed after a
# restart and every turn fails with "No conversation found" (2026-11-17, after a machine resize).
mkdir -p "$H/claude-home"; [ -e "$H/claude.json" ] || echo '{}' > "$H/claude.json"
rm -rf "$HOME/.claude" "$HOME/.claude.json"; ln -s "$H/claude-home" "$HOME/.claude"; ln -s "$H/claude.json" "$HOME/.claude.json"
export LOTUS_TRANSCRIPTS_DIR="$H/company/transcripts" LOTUS_CLAUDE_PROFILES="$H/claude-profiles" \
       LOTUS_REPO_STUBS="$H/repo-stubs"

# The tools folder: what the company's workers add to Lotus themselves (partner.py tells them how), kept on the volume
# so a restart or a new image doesn't lose it. bin/ is on the PATH, last (npm -g installs land there too), skills/ is Claude
# Code's skills folder, and TOOLS.md says what's been added and how to use it (the workers read and keep it).
T="$H/tools"; mkdir -p "$T/bin" "$T/skills"
[ -e "$H/claude-home/skills" ] || ln -s "$T/skills" "$H/claude-home/skills"
[ -f "$T/TOOLS.md" ] || cat > "$T/TOOLS.md" <<'EOF'
# Tools added to this Lotus

What Lotus's workers have set up on this machine, beyond the tools connected on the portal. One section per tool:
what it's for, the command to run it, where its key comes from (a Doppler secret's name, never the key itself), who
asked for it and when.
EOF
# Last on the PATH, so nothing added there can stand in for the python3, curl or jq that Lotus's own loops run.
export LOTUS_TOOLS="$T" PATH="$PATH:$T/bin" NPM_CONFIG_PREFIX="$T"

# SSH: the machine's own key, kept on the volume, for reaching the company's devices over Tailscale (each device's owner
# adds the public key, $H/ssh/id_ed25519.pub, to that device). ~/.ssh is reset on every restart, so it points here.
mkdir -p "$H/ssh"; chmod 700 "$H/ssh"
[ -f "$H/ssh/id_ed25519" ] || ssh-keygen -q -t ed25519 -N "" -C "lotus-${LOTUS_COMPANY:-machine}" -f "$H/ssh/id_ed25519"
[ -f "$H/ssh/config" ] || printf 'Host *\n  IdentityFile %s/ssh/id_ed25519\n  StrictHostKeyChecking accept-new\n  ConnectTimeout 15\n  ServerAliveInterval 30\n' "$H" > "$H/ssh/config"
rm -rf "$HOME/.ssh"; ln -s "$H/ssh" "$HOME/.ssh"

# Tailscale, when the company gave the machine an auth key (Fly secret TS_AUTHKEY, made for a tag such as tag:lotus so
# the tailnet's access rules decide what Lotus may reach). Its state is on the volume: the key is only used to join the
# first time. MagicDNS is left off so Lotus's own lookups (Groq, the portal) never depend on the tailnet: workers use
# the devices' Tailscale addresses (`tailscale status`). Lotus starts either way.
if [ -n "$TS_AUTHKEY" ] || [ -f "$H/tailscale/tailscaled.state" ]; then
  mkdir -p "$H/tailscale" /var/run/tailscale
  ( set +e; while true; do tailscaled --statedir="$H/tailscale" --socket=/var/run/tailscale/tailscaled.sock >> "$H/logs/tailscale.log" 2>&1; sleep 10; done ) &
  # In the background, so Lotus never waits on it; the key only matters the first time (after that the state is enough).
  ( set +e; i=0; until [ -S /var/run/tailscale/tailscaled.sock ] || [ $i -ge 30 ]; do sleep 1; i=$((i + 1)); done
    tailscale up ${TS_AUTHKEY:+--authkey="$TS_AUTHKEY"} --hostname="lotus-${LOTUS_COMPANY:-machine}" --accept-dns=false --timeout=120s \
      >> "$H/logs/tailscale.log" 2>&1 && echo "on the tailnet as $(tailscale ip -4 2>/dev/null)" \
      || echo "Tailscale didn't come up (see logs/tailscale.log); Lotus runs without it" ) &
  export LOTUS_TAILNET=1   # workers check `tailscale status` themselves
fi
unset TS_AUTHKEY   # Lotus and its workers never see it

# Workers' programs get a limited part of the memory, so a heavy one is stopped and not Lotus (roomy.py). Everything
# started from here on is told how (LOTUS_JOBS, CLAUDE_CODE_SHELL_PREFIX).
eval "$(python3 roomy.py)"
[ -z "${LOTUS_JOBS:-}" ] || ( set +e; while true; do python3 -u roomy.py watch >> "$H/logs/roomy.log" 2>&1; sleep 10; done ) &

# Audio: none is kept by default (listen.py holds it only until it's transcribed; archive.py deletes WAVs left from
# before). With LOTUS_KEEP_AUDIO=1 (an install that archives on purpose) recordings (16 kHz stereo WAV, ~230 MB an hour) are
# written, and archive.py, hourly, at the lowest priority like refresh.py:
# - with R2 keys (Fly secrets R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET, CLOUDFLARE_ACCOUNT_ID set on the
#   machine): every finished hour goes to R2 as FLAC, and a WAV is deleted, after LOTUS_RECORDINGS_KEEP_H (48) or
#   sooner when under LOTUS_RECORDINGS_FREE_MB (1500) is free, only once R2 confirms it holds it. All audio is kept.
# - without them (a design partner's machine: its audio stays here): the same two rules, and nothing is uploaded.
# Nothing else deletes recordings. The keys are for this loop only: they aren't in Lotus's or its workers' environment
# (like any Fly secret, a root process could still read them from /proc/1/environ).
( set +e; sleep 60; while true; do nice -n 19 python3 archive.py >> "$H/logs/archive.log" 2>&1; sleep 3600; done ) &
unset R2_ACCESS_KEY_ID R2_SECRET_ACCESS_KEY R2_BUCKET CLOUDFLARE_ACCOUNT_ID

# The portal's machine agent: syncs the company folder and runs the portal's jobs. Lotus waits for its first sync
# (the whole folder), so it starts with the company's people, voiceprints and words; after a minute it starts anyway.
# set +e in these loops: `set -e` above is inherited, and one failed run would end the loop for good.
# A portal machine has its machine key (LOTUS_PROXY_KEY; agent.py defaults LOTUS_PORTAL to the hosted portal). Self-hosted
# (Docker Compose, or Fly without the portal): no agent, and the team comes from team.json on the volume.
if { [ -n "${LOTUS_PROXY_KEY:-}" ] || [ -n "${LOTUS_PORTAL:-}" ]; } && [ -f machine/agent.py ]; then
  ( set +e; while true; do python3 machine/agent.py >> "$H/logs/agent.log" 2>&1; sleep 10; done ) &
  # .stamps.json is written at the end of a sync, after config.json, CLAUDE.md, the words and the voiceprints.
  i=0; while [ ! -f "$H/company/.stamps.json" ] && [ $i -lt 60 ]; do sleep 1; i=$((i + 1)); done
  [ -f "$H/company/.stamps.json" ] || echo "no company folder from the portal yet (see logs/agent.log); starting anyway"
else
  # Self-hosted: the team is team.json on the volume (team.py), not a portal's company config, so LOTUS_HOME is cleared
  # for everything started from here on (partner.py, speaker.py and listen.py would otherwise look for that config).
  # Voiceprints (spk/voiceprints.npz) live on the volume too.
  export LOTUS_HOME="" LOTUS_TEAM="${LOTUS_TEAM:-$H/team.json}" LOTUS_KB="${LOTUS_KB:-$H/workspace}" \
         LOTUS_TRANSCRIPTS_DIR="$H/transcripts"
  mkdir -p "$H/spk" "$LOTUS_KB" "$LOTUS_TRANSCRIPTS_DIR"; ln -sfn /opt/spk-models "$H/spk/models"
  rm -rf /app/spk; ln -s "$H/spk" /app/spk
  # The team from the environment (LOTUS_TEAM_NAME="Acme" LOTUS_PEOPLE="Ana:CEO,Ben"), added to what's there
  [ -n "${LOTUS_TEAM_NAME:-}" ] && python3 wizard.py team --name "$LOTUS_TEAM_NAME" --people "${LOTUS_PEOPLE:-}"
  [ -f "$LOTUS_TEAM" ] || {
    echo "no $LOTUS_TEAM: set LOTUS_TEAM_NAME and LOTUS_PEOPLE, or copy in a team.json (docs/install.md)"; exit 1; }
fi

# Voiceprints: the portal's copy (v1, from Fireflies) syncs to spk/voiceprints-v1.npz; refresh.py owns spk/voiceprints.npz,
# which speaker.py reads (and reloads within a minute when refresh swaps in a better set). Until refresh has run once,
# Lotus starts from v1. Then refresh runs hourly over the voice vectors listen.py saved (never audio).
V="$H/company/spk"
if [ ! -f "$V/voiceprints.npz" ] && [ -f "$V/voiceprints-v1.npz" ]; then cp "$V/voiceprints-v1.npz" "$V/voiceprints.npz"; fi
# At the lowest priority: it shares 2 CPUs with the ears and the voice.
( set +e; sleep 600; while true; do [ -f refresh.py ] && nice -n 19 python3 refresh.py >> "$H/logs/refresh.log" 2>&1; sleep 3600; done ) &

# The portal's changes (voiceprints, CLAUDE.md, words, or someone connecting a tool: workers are built from config.json)
# are read at start, so Lotus restarts to pick them up: when the
# agent touches company/.changed, once Lotus is idle (machine/idle.py: no worker or turn, not muted, the room quiet for
# 2 minutes). The day's session resumes.
idle() { python3 machine/idle.py "$H"; }
touch "$H/.started"
# Lotus's output goes to logs/lotus.log, as on the mini (LotusOS reads it), and is followed onto Fly's logs.
touch "$H/logs/lotus.log"; tail -n 0 -F "$H/logs/lotus.log" &
python3 -u listen.py >> "$H/logs/lotus.log" 2>&1 &
LOTUS=$!

# LotusOS (dashboard.py) on Fly's private network only (no public service): the transcripts are private. See it with
#   fly proxy 7861 --app <app>   then http://localhost:7861   (Fly's private WireGuard tunnel, org members only)
( set +e; while true; do LOTUS_DASHBOARD_HOST=:: python3 -u dashboard.py >> "$H/logs/dashboard.log" 2>&1; sleep 10; done ) &
# Recall.ai's worker (recall.py): takes the webhooks board.py verified into logs/recall/inbox/ (bot status, transcripts, and
# a bot for every call on the connected calendars), when the machine has RECALL_API_KEY and RECALL_WEBHOOK_VERIFICATION_SECRET (Fly secrets).
if [ -n "$RECALL_API_KEY" ]; then
  ( set +e; while true; do python3 -u recall.py work >> "$H/logs/recall.log" 2>&1; sleep 10; done ) &
  # Lotus itself in a call (call.py): the live bots' realtime socket and page, behind the board's /call/* (recall.call_proxy)
  ( set +e; while true; do python3 -u call.py serve >> "$H/logs/call.log" 2>&1; sleep 10; done ) &
fi
# The watchdog (machine/fly_watchdog.py), every minute: alerts to LOTUS_ALERT_CHANNEL through the company's Slack bot.
( set +e; sleep 120; while true; do python3 machine/fly_watchdog.py >> "$H/logs/watchdog.log" 2>&1; sleep 60; done ) &
# Once a week, Opus reads what the workers couldn't do (logs/gaps.jsonl, machine/gap.py) and the week's conversations,
# and posts tools worth connecting (machine/suggest.py). It checks hourly whether a week has passed.
( set +e; sleep 900; while true; do python3 machine/suggest.py >> "$H/logs/suggest.log" 2>&1; sleep 3600; done ) &
# Lotus shuts down cleanly on SIGINT (closes the hour's WAV, wraps up an open conversation); plain SIGTERM would kill
# it mid-write. Fly's stop signal (fly.toml kill_signal) and the restart below both arrive as SIGINT.
trap 'kill -INT "$LOTUS" 2>/dev/null' TERM INT
( set +e; while kill -0 "$LOTUS" 2>/dev/null; do
    if [ "$H/company/.changed" -nt "$H/.started" ] && idle; then
      echo "the portal changed the company folder: restarting Lotus to load it"; kill -INT "$LOTUS"; break
    fi
    sleep 60
  done ) &
# Lotus's exit (a crash, or the restart above) ends this script, and Fly restarts the machine (fly.toml). A signal
# interrupts the first wait, so wait again for Lotus to finish shutting down before this script (PID 1) ends.
set +e
wait "$LOTUS"; status=$?
kill -0 "$LOTUS" 2>/dev/null && { wait "$LOTUS"; status=$?; }
exit $status
