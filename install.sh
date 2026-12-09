#!/usr/bin/env bash
# Lotus installer. One line:  curl -fsSL <the Lotus website>/install | bash   (the line on the website)
# From a checkout:            ./install.sh
#
# Installs everything without asking anything, then opens the setup page (http://localhost:7862/setup) for the few steps
# only a person can do: signing in with ChatGPT (or Claude), connecting apps, pairing a phone, recording a voice.
# Safe to run again: it only does what's missing, and keeps your settings, data and sign-in.
#
# What it fetches, each pinned to a version and checked by SHA-256 before it's used: Lotus itself (the release tarball,
# when piped from the website), uv (the Python installer; it then fetches Python 3.12 and the packages), Codex (OpenAI's
# CLI, which signs in with ChatGPT), and the speech models (wizard.py models). ffmpeg comes from Homebrew if you have it.
#
#   ./install.sh --terminal      # the setup questions in this terminal instead of the page
#   ./install.sh --no-wizard     # install only
#   ./install.sh --no-open       # don't open the browser (an agent running this reads `wizard.py doctor --json` instead)
#   ./install.sh --sign-in claude|apikey   # not ChatGPT (apikey takes ANTHROPIC_API_KEY from the environment)
#   LOTUS_DIR=~/somewhere        # where the one-liner installs (default ~/lotus)
#   LOTUS_REPO=<git url> LOTUS_REF=main   # developers: a git checkout instead of the release tarball
set -euo pipefail

# Set at release by the website's copy of this file (scripts/release.sh): the tarball and its checksum.
LOTUS_VERSION=${LOTUS_VERSION:-}
LOTUS_TARBALL=${LOTUS_TARBALL:-}
LOTUS_SHA256=${LOTUS_SHA256:-}
LOTUS_REPO=${LOTUS_REPO:-}
LOTUS_REF=${LOTUS_REF:-main}
LOTUS_DIR=${LOTUS_DIR:-$HOME/lotus}

# Pinned tools: version and SHA-256 per platform (from each release's published digests).
UV_VERSION=0.12.19
UV_SHA256_aarch64_apple_darwin=a9a8df1eedeb192f2e47e40e2faabfb387db4b850209118786d42f89dde3e0ba
UV_SHA256_x86_64_apple_darwin=cb5fa57bafe68fc0fb94b17f06bee0b0b9a7feb94ccbd110445afa0696e39273
UV_SHA256_aarch64_unknown_linux_gnu=0804e9b164c64b6914182d5920c08551958a095986f10a3731056df701126436
UV_SHA256_x86_64_unknown_linux_gnu=23bf5552d220e0842b65c862097b2ebaeba0064b74eda5e565e77fd25969d8c8
CODEX_VERSION=0.170.0
CODEX_SHA256_aarch64_apple_darwin=975524bf13aedd1b122d8d0e00c09ee67091b8f688c0b374943dbb3cf22c7893
CODEX_SHA256_x86_64_apple_darwin=2e971524460a570b913dbdc9b49e5e9c14556e44e7f62f00b95b4a8f1e2cdf25
CODEX_SHA256_aarch64_unknown_linux_musl=3f7e1ae38c4fe27322e082b855e8eec936d08fa538d62b71c07e2a53f34e8847
CODEX_SHA256_x86_64_unknown_linux_musl=a77ff87be7ba809d715728270a78f5ce3527dc07529416d1ef8929b90b8475eb

say()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mx\033[0m %s\n' "$*" >&2; exit 1; }

sha256_of() { if command -v shasum >/dev/null; then shasum -a 256 "$1" | cut -d' ' -f1; else sha256sum "$1" | cut -d' ' -f1; fi; }

# fetch URL SHA256 FILE: download, check, keep only if it matches
fetch() {
  local url=$1 want=$2 out=$3
  [ -n "$want" ] || die "no checksum for $url: this installer can't check it, so it won't use it"
  curl -fsSL --retry 3 -o "$out.part" "$url" || die "couldn't download $url"
  local got; got=$(sha256_of "$out.part")
  [ "$got" = "$want" ] || { rm -f "$out.part"; die "$url: checksum $got isn't the expected $want; not installed"; }
  mv "$out.part" "$out"
}

triple() {   # this machine as release files name it: aarch64-apple-darwin, x86_64-unknown-linux-gnu, ...
  local arch; arch=$(uname -m); [ "$arch" = arm64 ] && arch=aarch64
  case $(uname -s) in Darwin) echo "$arch-apple-darwin" ;; Linux) echo "$arch-unknown-linux-$1" ;; esac
}

get_lotus() {   # piped from curl: no checkout around us, so download one, then run its installer
  if [ -n "$LOTUS_TARBALL" ]; then
    local tmp; tmp=$(mktemp -d)
    say "Downloading Lotus ${LOTUS_VERSION:-} into $LOTUS_DIR"
    fetch "$LOTUS_TARBALL" "$LOTUS_SHA256" "$tmp/lotus.tar.gz"
    mkdir -p "$LOTUS_DIR"
    # over what's there: code files are replaced; settings, data, voices, logs and the sign-in aren't in the tarball
    tar -xzf "$tmp/lotus.tar.gz" -C "$LOTUS_DIR" --strip-components 1
    rm -rf "$tmp"
  elif [ -n "$LOTUS_REPO" ]; then
    command -v git >/dev/null || die "git is needed for LOTUS_REPO (Mac: xcode-select --install)"
    if [ -d "$LOTUS_DIR/.git" ]; then say "Updating $LOTUS_DIR"; git -C "$LOTUS_DIR" pull --ff-only || warn "couldn't update $LOTUS_DIR; using it as it is"
    else say "Downloading Lotus into $LOTUS_DIR"; git clone --branch "$LOTUS_REF" "$LOTUS_REPO" "$LOTUS_DIR"; fi
  else
    die "this copy of the installer doesn't say where Lotus is: use the line on the Lotus website, or set LOTUS_REPO=<git URL>"
  fi
  exec bash "$LOTUS_DIR/install.sh" "$@"
}

install_uv() {
  export PATH="$PWD/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
  command -v uv >/dev/null && return 0
  local t; t=$(triple gnu); local var="UV_SHA256_${t//-/_}"
  say "Installing uv $UV_VERSION (the Python installer)"
  local tmp; tmp=$(mktemp -d)
  fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$t.tar.gz" "${!var:-}" "$tmp/uv.tar.gz"
  mkdir -p bin && tar -xzf "$tmp/uv.tar.gz" -C "$tmp" && cp "$tmp/uv-$t/uv" bin/uv && chmod +x bin/uv
  rm -rf "$tmp"
}

install_codex() {   # Lotus's own copy in bin/ (codex_worker.codex_bin finds it there): the version this release was tested with
  if [ -x bin/codex ] && bin/codex --version 2>/dev/null | grep -q " $CODEX_VERSION\$"; then return 0; fi
  local t; t=$(triple musl); local var="CODEX_SHA256_${t//-/_}"
  [ -n "${!var:-}" ] || { warn "no Codex build for $t: install it yourself (https://github.com/openai/codex) to sign in with ChatGPT"; return 0; }
  say "Installing Codex $CODEX_VERSION (signs in with ChatGPT)"
  local tmp; tmp=$(mktemp -d)
  fetch "https://github.com/openai/codex/releases/download/rust-v$CODEX_VERSION/codex-package-$t.tar.gz" "${!var}" "$tmp/codex.tar.gz"
  rm -rf "bin/codex-$CODEX_VERSION" && mkdir -p "bin/codex-$CODEX_VERSION"
  tar -xzf "$tmp/codex.tar.gz" -C "bin/codex-$CODEX_VERSION"
  ln -sfn "codex-$CODEX_VERSION/bin/codex" bin/codex
  rm -rf "$tmp"
  bin/codex --version >/dev/null || die "the Codex just installed doesn't run"
}

main() {
  local mode=page args=() open=1
  for a in "$@"; do
    case $a in
      --no-wizard) mode=none ;;
      --terminal) mode=terminal ;;
      --yes|-y) ;;   # the default now: nothing is asked
      --no-open) open= ; args+=(--no-open) ;;
      -h|--help) sed -n '2,19p' "${BASH_SOURCE[0]:-/dev/null}" 2>/dev/null | sed 's/^# \{0,1\}//'; exit 0 ;;
      *) args+=("$a") ;;
    esac
  done

  local here=""
  if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; fi
  if [ -z "$here" ] || [ ! -f "$here/listen.py" ]; then get_lotus "$@"; fi
  cd "$here"

  local os arch; os=$(uname -s); arch=$(uname -m)
  case $os in Darwin|Linux) ;; *) die "Lotus runs on macOS or Linux (this is $os). On Windows, use Docker: docs/install.md" ;; esac
  command -v curl >/dev/null || die "curl is needed"

  # uv's cache and Python live inside the install, not in ~/.cache and ~/.local: deleting the folder removes Lotus, and an
  # agent whose sandbox lets it write only there (Codex, by default) can install it
  export UV_CACHE_DIR=${UV_CACHE_DIR:-$PWD/.cache/uv} UV_PYTHON_INSTALL_DIR=${UV_PYTHON_INSTALL_DIR:-$PWD/.python}
  install_uv

  # ---- ffmpeg (packs recordings for keeping; Lotus runs without it) and PortAudio on Linux, for sounddevice
  local SUDO=""; [ "$(id -u)" = 0 ] || SUDO=sudo   # root (a container) has no sudo
  if ! command -v ffmpeg >/dev/null; then
    if [ "$os" = Darwin ] && command -v brew >/dev/null; then say "Installing ffmpeg"; brew install ffmpeg || warn "ffmpeg didn't install; Lotus runs without it"
    elif [ "$os" = Linux ] && command -v apt-get >/dev/null; then say "Installing ffmpeg"; $SUDO apt-get update -qq && $SUDO apt-get install -y ffmpeg
    else warn "no ffmpeg: Lotus runs without it, but can't pack recordings if you keep them (LOTUS_KEEP_AUDIO=1). With Homebrew (https://brew.sh): brew install ffmpeg"; fi
  fi
  if [ "$os" = Linux ] && ! { ldconfig -p 2>/dev/null || true; } | grep libportaudio >/dev/null; then
    if command -v apt-get >/dev/null; then say "Installing PortAudio"; $SUDO apt-get install -y libportaudio2
    else warn "install PortAudio (libportaudio2) with your package manager for the board on USB"; fi
  fi

  # ---- the venv
  if [ -x .venv/bin/python ] && ! .venv/bin/python -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' 2>/dev/null; then
    warn ".venv isn't Python 3.12; making a new one"; rm -rf .venv
  fi
  [ -x .venv/bin/python ] || { say "Making .venv (Python 3.12)"; uv venv -q --python 3.12 .venv; }
  if [ "$os" = Linux ]; then   # pocket-tts needs torch; the default wheel pulls CUDA (GBs). The CPU one is enough.
    .venv/bin/python -c 'import torch' 2>/dev/null || { say "Installing torch (CPU)"; uv pip install -q --python .venv/bin/python torch --index-url https://download.pytorch.org/whl/cpu; }
  fi
  say "Installing Python packages"
  uv pip install -q --python .venv/bin/python -r requirements.txt
  [ "$os" = Darwin ] && [ "$arch" != arm64 ] && warn "Intel Mac: speech-to-text will need a Groq key (the setup page says where)"

  install_codex

  say "Speech models"
  .venv/bin/python wizard.py models

  case $mode in
    none) say "Installed. Set it up with: .venv/bin/python wizard.py init"; exit 0 ;;
    terminal)   # the questions in this terminal, even when this script came in through a pipe
      if [ -t 0 ]; then exec .venv/bin/python wizard.py init ${args[@]+"${args[@]}"}
      elif [ -r /dev/tty ] && { : </dev/tty; } 2>/dev/null; then exec .venv/bin/python wizard.py init ${args[@]+"${args[@]}"} </dev/tty
      else die "--terminal needs a terminal"; fi ;;
  esac
  say "Setting up (no questions: the setup page has the steps only you can do)"
  .venv/bin/python wizard.py init --yes ${args[@]+"${args[@]}"} </dev/null
  say "Done. Next: the setup page, http://localhost:$(sed -n 's/^LOTUS_SETUP_PORT=//p' lotus.env 2>/dev/null | tail -1 | tr -d "'\"" | grep . || echo 7862)/setup"
  [ -n "$open" ] || say "Check what's left with: .venv/bin/python wizard.py doctor --json"
}

main "$@"
