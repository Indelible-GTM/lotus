# Sourced by launchd/install.sh, restart.sh and board-mode.sh, from the repo root: sets P, the launchd jobs' name prefix
# (<P>.lotus, <P>.lotus-dashboard, ...). LOTUS_LAUNCHD_PREFIX from the environment or lotus.env, else the
# deployment's own (private/launchd-jobs.sh sets LAUNCHD_PREFIX), else com.lotus.
sh launchd/migrate-env.sh   # jarvis.env, before the rename (Dec 2026)
P=$(sed -n 's/^LAUNCHD_PREFIX=\([^ #]*\).*/\1/p' private/launchd-jobs.sh 2>/dev/null | tail -1 | tr -d "'\"")
_v=$(sed -n 's/^LOTUS_LAUNCHD_PREFIX=\([^ #]*\).*/\1/p' lotus.env 2>/dev/null | tail -1 | tr -d "'\"")
P=${LOTUS_LAUNCHD_PREFIX:-${_v:-${P:-com.lotus}}}
unset _v
