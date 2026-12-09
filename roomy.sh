#!/bin/bash
# Runs a worker's command where it can't take the memory Lotus needs (roomy.py makes the group at boot).
#   roomy.sh 'a command line'     a command of Claude's (CLAUDE_CODE_SHELL_PREFIX). Stopped for memory, it says so.
#   roomy.sh -- program args...   becomes that program (keys.lowest)
# Without the group (a Mac, a container that may not make one) it only goes first when memory runs out, where it can.
G="${LOTUS_JOBS:-}"
kills() {   # how many Linux has stopped for memory, and the watcher
  [ -z "$G" ] || { cat "$G/memory.oom_control" "$G/memory.events" /run/lotus-jobs-stopped; } 2>/dev/null | awk '$1 == "oom_kill" {n += $2} NF == 1 {n++} END {print n + 0}'
}
join() { { echo "$1" > /proc/self/oom_score_adj; [ -z "$G" ] || echo $$ > "$G/cgroup.procs"; } 2>/dev/null; }
if [ "$1" = -- ]; then shift; join 500; exec "$@"; fi
case "$1" in "env LOTUS_HOOK=1 "*) exec /bin/bash -c "$1";; esac   # a hook of Lotus's own (roomy.hook), not a job
join 1000; before=$(kills)
/bin/bash -c "$1"; rc=$?
if [ $rc -ne 0 ] && [ "$(kills)" != "$before" ]; then
  echo "[Stopped: this needed more memory than Lotus's computer can give a job. Running it again here will end the same way. Use a smaller way, or say in your report that it has to run somewhere else.]" >&2
fi
exit $rc
