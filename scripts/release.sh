#!/bin/bash
# Builds what the website serves for one version of Lotus: the tarball, the one-line installer pinned to it, and
# setup.md pinned to that installer. Everything comes from the public export (scripts/export_public.sh), so nothing
# private ships.
#
#   scripts/release.sh VERSION OUT_DIR [REF]     # e.g. scripts/release.sh 1.0.0 /tmp/lotus-release
#
# OUT_DIR then holds, to upload to the website as they are:
#   lotus-VERSION.tar.gz       the code (served at BASE/releases/lotus-VERSION.tar.gz)
#   install.sh                 install.sh with LOTUS_VERSION, LOTUS_TARBALL and LOTUS_SHA256 filled in: served at BASE/install
#                              (the one line) and at BASE/install/VERSION.sh (what setup.md pins)
#   setup.md                   docs/setup.md with the version, the installer's URL and its SHA-256 filled in: BASE/setup.md
#   SHA256SUMS
# BASE is LOTUS_SITE_URL (required: the website's address). The tarball carries it as lotus-site.txt, which is how a
# managed install finds Lotus ID, the voice recording and the room page. Nothing is uploaded.
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=${1:?usage: scripts/release.sh VERSION OUT_DIR [REF]}; OUT=${2:?usage: scripts/release.sh VERSION OUT_DIR [REF]}; REF=${3:-HEAD}
BASE=${LOTUS_SITE_URL:?set LOTUS_SITE_URL to the website, e.g. https://lotus.example.com}; BASE=${BASE%/}
[ -e "$OUT" ] && { echo "$OUT already exists; give a new folder"; exit 1; }
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
scripts/export_public.sh "$TMP/lotus-$VERSION" "$REF" > "$TMP/export.log" 2>&1 || { cat "$TMP/export.log"; echo "release stopped: the public export isn't clean"; exit 1; }
echo "$BASE" > "$TMP/lotus-$VERSION/lotus-site.txt"
mkdir -p "$OUT"
# a fixed order, owner and time, so the same tree gives the same tarball
tar -C "$TMP" --uid 0 --gid 0 --uname root --gname root -czf "$OUT/lotus-$VERSION.tar.gz" "lotus-$VERSION"
sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
TAR_SHA=$(sha "$OUT/lotus-$VERSION.tar.gz")
sed -e "s|^LOTUS_VERSION=\${LOTUS_VERSION:-}|LOTUS_VERSION=\${LOTUS_VERSION:-$VERSION}|" \
    -e "s|^LOTUS_TARBALL=\${LOTUS_TARBALL:-}|LOTUS_TARBALL=\${LOTUS_TARBALL:-$BASE/releases/lotus-$VERSION.tar.gz}|" \
    -e "s|^LOTUS_SHA256=\${LOTUS_SHA256:-}|LOTUS_SHA256=\${LOTUS_SHA256:-$TAR_SHA}|" "$TMP/lotus-$VERSION/install.sh" > "$OUT/install.sh"
grep -q "LOTUS_SHA256=\${LOTUS_SHA256:-$TAR_SHA}" "$OUT/install.sh" || { echo "install.sh's pins didn't take"; exit 1; }
INSTALL_SHA=$(sha "$OUT/install.sh")
sed -e "s|{{VERSION}}|$VERSION|g" -e "s|{{INSTALL_URL}}|$BASE/install/$VERSION.sh|g" -e "s|{{INSTALL_SHA256}}|$INSTALL_SHA|g" \
    -e "s|{{SITE}}|$BASE|g" "$TMP/lotus-$VERSION/docs/setup.md" > "$OUT/setup.md"
grep -q "{{" "$OUT/setup.md" && { echo "setup.md still has a {{placeholder}}"; exit 1; }
(cd "$OUT" && shasum -a 256 lotus-*.tar.gz install.sh setup.md > SHA256SUMS)
cat "$OUT/SHA256SUMS"
echo "Upload $OUT: tarball to $BASE/releases/, install.sh to $BASE/install and $BASE/install/$VERSION.sh, setup.md to $BASE/setup.md"
