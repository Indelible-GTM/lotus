#!/bin/bash
# Lotus was called Jarvis until Dec 2026: a launchd job installed before that still runs this file. It hands over to
# launchd/lotus.sh; launchd/install.sh replaces the old job with <prefix>.lotus, and then this file isn't used.
exec "$(dirname "$0")/lotus.sh" "$@"
