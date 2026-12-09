#!/bin/sh
# Lotus was called Jarvis until Dec 2026: its settings were in jarvis.env and listen.py's log was logs/jarvis.log. The
# first time anything starts after that, jarvis.env becomes lotus.env with its JARVIS_ keys renamed LOTUS_, and
# jarvis.env is left as a link to it, so a launchd job installed before the rename (it reads jarvis.env) keeps working
# until launchd/install.sh replaces it. With --keep, jarvis.env is left as it was instead (a hosted Lotus: an older
# image, if it is ever rolled back to, still finds its settings). logs/jarvis.log becomes logs/lotus.log the same way
# (a process still writing to it carries on, into the renamed file).
# Run from every launcher before it reads lotus.env; wizard.migrate_env runs it from Python. Several jobs start at once
# after an update, so one of them moves the files and the others wait for it. Does nothing once moved.
#
#   sh launchd/migrate-env.sh [DIR] [--keep]   # DIR: the folder holding them (the repo, or a hosted Lotus's volume)
d=${1:-.}; keep=${2:-}
[ -f "$d/jarvis.env" ] && [ ! -L "$d/jarvis.env" ] && [ ! -e "$d/lotus.env" ] && [ ! -L "$d/lotus.env" ] || exit 0
lock="$d/.lotus-migrating"
i=0; until mkdir "$lock" 2>/dev/null; do                      # another start is moving them: wait for it (or a stale lock)
  i=$((i + 1)); [ $i -ge 50 ] && { rmdir "$lock" 2>/dev/null; i=0; continue; }; sleep 0.1
  [ -e "$d/lotus.env" ] && exit 0
done
trap 'rmdir "$lock" 2>/dev/null' EXIT
[ -e "$d/lotus.env" ] && exit 0                               # it finished while this one waited
umask 077
sed -E 's/^([[:space:]]*(export[[:space:]]+)?)JARVIS_/\1LOTUS_/' "$d/jarvis.env" > "$d/lotus.env.$$" &&
  mv "$d/lotus.env.$$" "$d/lotus.env" || { rm -f "$d/lotus.env.$$"; exit 1; }
[ "$keep" = --keep ] || { rm -f "$d/jarvis.env" && ln -s lotus.env "$d/jarvis.env"; }
if [ -f "$d/logs/jarvis.log" ] && [ ! -L "$d/logs/jarvis.log" ] && [ ! -e "$d/logs/lotus.log" ]; then
  mv "$d/logs/jarvis.log" "$d/logs/lotus.log" && ln -s lotus.log "$d/logs/jarvis.log"
fi
echo "settings: $d/jarvis.env is now $d/lotus.env (Jarvis was renamed Lotus)"
