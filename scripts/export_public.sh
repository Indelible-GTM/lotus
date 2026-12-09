#!/bin/bash
# Builds the public repo from this one: the committed tree at REF (default HEAD), minus private/export-exclude.txt, checked
# by scripts/publish_check.py against private/forbidden.txt, then (with --commit) a fresh git repo with one commit.
#
#   scripts/export_public.sh OUT_DIR [REF] [--commit]
#
# The commit's author is Lotus, not whoever runs this: a commit's name and email are public too.
# Nothing is pushed. Without private/ (in the public repo itself) it exports everything and checks secrets and addresses
# only. With private/, both of its lists must be there, and --commit needs gitleaks: a check that can't run stops the export.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=${1:?usage: scripts/export_public.sh OUT_DIR [REF] [--commit]}; REF=HEAD; COMMIT=
for a in "${@:2}"; do case "$a" in --commit) COMMIT=1 ;; *) REF=$a ;; esac; done
if [ -d private ] || [ -n "$(git ls-tree "$REF" private)" ]; then   # (a REF with private/ needs the lists too, whatever is checked out)
  for f in private/export-exclude.txt private/forbidden.txt; do [ -s "$f" ] || { echo "$f is missing or empty: nothing exported"; exit 1; }; done
fi
[ -z "$COMMIT" ] || command -v gitleaks >/dev/null || { echo "--commit needs gitleaks: brew install gitleaks"; exit 1; }
[ -e "$OUT" ] && { echo "$OUT already exists; give a new folder"; exit 1; }
mkdir -p "$OUT"
git archive "$REF" | tar -x -C "$OUT"
if [ -f private/export-exclude.txt ]; then
  grep -vE '^\s*(#|$)' private/export-exclude.txt | while read -r p; do rm -rf "${OUT:?}/${p%/}"; done
fi
TERMS=(); [ -f private/forbidden.txt ] && TERMS=(--terms private/forbidden.txt)
if ! python3 -I scripts/publish_check.py "$OUT" ${TERMS[@]+"${TERMS[@]}"}; then   # (macOS's bash: an empty list is "unbound")
  echo "Not publishable yet: fix the lines above (or exclude the file) and export again. $OUT is left for a look."; exit 1
fi
if command -v gitleaks >/dev/null; then gitleaks dir "$OUT" --no-banner; else echo "(gitleaks not installed: brew install gitleaks for a second scan)"; fi
if [ -n "$COMMIT" ]; then   # none of this machine's git settings (filters, ignores, hooks, signing), and no time of day: what was checked is what is committed
  export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1 XDG_CONFIG_HOME=/dev/null GIT_AUTHOR_DATE="$(date -u +%F)T00:00:00Z" GIT_COMMITTER_DATE="$(date -u +%F)T00:00:00Z"
  git -C "$OUT" init -q -b main --template= && git -C "$OUT" add -Af && GIT_AUTHOR_NAME=Lotus GIT_AUTHOR_EMAIL=lotus@noreply.invalid GIT_COMMITTER_NAME=Lotus GIT_COMMITTER_EMAIL=lotus@noreply.invalid \
    git -C "$OUT" commit -q -m "Initial public release" && echo "One commit in $OUT; nothing pushed."
fi
