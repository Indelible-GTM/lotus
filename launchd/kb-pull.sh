#!/bin/bash
# Hourly (launchd's <prefix>.lotus-kb job, where a deployment adds one): keep this box's copy of the KB current, so workers read today's state pages.
# Fast-forward only; if the copy has local changes the pull fails, says why, and is tried again next hour.
cd "$(dirname "$0")/.." || exit 1
sh launchd/migrate-env.sh   # jarvis.env, before the rename (Dec 2026)
[ -f lotus.env ] && { set -a; . ./lotus.env; set +a; }
KB="${LOTUS_KB:-$(.venv/bin/python -c "import team; print(team.FOLDER)")}"   # team.json's folder unless lotus.env says
echo "$(date '+%F %T') $(git -C "$KB" pull --ff-only 2>&1 | tail -1)"
