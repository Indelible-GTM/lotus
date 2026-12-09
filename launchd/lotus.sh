#!/bin/bash
# Runs Lotus: launchd's job on a Mac (kept alive), systemd's lotus.service on Linux, or by hand. Settings and keys go in
# lotus.env next to the repo's README (KEY=value lines, git-ignored; `python3 wizard.py init` writes it, .env.example
# documents it): CLAUDE_CODE_OAUTH_TOKEN (a setup token) or ANTHROPIC_API_KEY for Claude, and optionally TYPESAFE_API_KEY
# (the Jev gate), GROQ_API_KEY with LOTUS_WHISPER=groq, FIREFLIES_API_KEY, and LOTUS_TEAM / LOTUS_KB.
# A deployment that keeps its own launcher in private/launch-mini.sh (its secrets from a vault, say) runs that instead.
cd "$(dirname "$0")/.." || exit 1
[ -x private/launch-mini.sh ] && exec private/launch-mini.sh
export HF_HUB_DISABLE_PROGRESS_BARS=1   # PATH and TZ come from the launchd job
sh launchd/migrate-env.sh   # jarvis.env, before the rename (Dec 2026)
[ -f lotus.env ] && { set -a; . ./lotus.env; set +a; }
for v in $(compgen -e); do [ -n "${!v}" ] || unset "$v"; done   # KEY= left empty means unset, not ""
exec .venv/bin/python -u listen.py
