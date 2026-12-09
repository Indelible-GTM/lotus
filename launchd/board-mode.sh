#!/bin/bash
# Switches the board between plugged in (USB: the mini hears and plays through it as a sound card) and standalone
# (Wi-Fi: its ESP32 streams to board.py through Tailscale Funnel). Run on the always-on Mac as the user Lotus runs as:
#
#   launchd/board-mode.sh usb     # the board stays at the mini
#   launchd/board-mode.sh wifi    # the board travels (office, car, on the go)
#
# Each mode needs its own firmware on the board's sound chip, flashed through the chip's own USB-C port (the one next
# to the headphone jack). From the USB firmware that just works. The Wi-Fi firmware hides that port, so going to USB
# needs safe mode first: unplug the board, hold BUT A (Mute; not RST), plug that port into the mini, keep holding ~10 s.
# Then it sets LOTUS_BOARD in lotus.env and restarts Lotus, unless a worker is still running.
set -e
cd "$(dirname "$0")/.."
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
command -v dfu-util >/dev/null || { echo "needs dfu-util: brew install dfu-util"; exit 1; }
MODE=$1; FW=firmware/xmos
# The sound chip's firmware is XMOS's, published by Seeed; Lotus doesn't ship it (its terms don't allow passing it on).
# It's fetched from Seeed's repository at a pinned commit and checked against the sha256 recorded here.
SEEED=https://raw.githubusercontent.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY/ecc4309c3236c15d0862be249e59968e3debddaa/xmos_firmwares
case $MODE in
  usb)  NAME=respeaker_xvf3800_usb_dfu_firmware_v2.1.1_16k6ch.bin; URL=$SEEED/usb/$NAME
        SHA=5e81a961ff65734e59860a2f64dc29cbda7ab7e14d545441a09a4cf15a8c4999 ;;
  wifi) NAME=respeaker_xvf3800_i2s_master_dfu_firmware_v1.0.5_48k.bin; URL=$SEEED/i2s/old_firmwares/$NAME
        SHA=469d28a3c40fcf776be18c7e23c33deebbd4c86b5e63eab320c371132b3ee43b ;;
  *) echo "usage: $0 usb|wifi"; exit 1 ;;
esac
BIN=$FW/$NAME
if [ ! -f "$BIN" ]; then
  echo "Downloading the sound chip's $MODE firmware from Seeed..."
  mkdir -p "$FW"; curl -fsSL "$URL" -o "$BIN.part" && mv "$BIN.part" "$BIN"
fi
[ "$(shasum -a 256 "$BIN" | cut -d' ' -f1)" = "$SHA" ] || { echo "$BIN isn't the firmware expected (sha256 differs): not flashing it. Delete it and run this again."; rm -f "$BIN.part"; exit 1; }

# Lotus's restart kills running workers: not while one is running
launchd/restart.sh --check

echo "Looking for the sound chip (if it's on Wi-Fi firmware: unplug, hold BUT A, plug the port by the headphone jack into the mini)..."
until dfu-util -l 2>/dev/null | grep -q "reSpeaker DFU Upgrade"; do sleep 1; done
dfu-util -R -e -a 1 -D "$BIN"

E=lotus.env
touch "$E"; sed -i '' '/^#* *LOTUS_BOARD=/d' "$E"
[ "$MODE" = wifi ] && echo "LOTUS_BOARD=wifi" >> "$E"
[ "$MODE" = wifi ] && ! grep -q '^LOTUS_BOARD_KEY=' "$E" && echo "LOTUS_BOARD_KEY=$(openssl rand -hex 16)" >> "$E"
launchd/restart.sh --now
echo "Board is in $MODE mode; Lotus restarted."
[ "$MODE" = wifi ] && echo "Now flash our ESP32 firmware from a machine with firmware/.env (scripts/flash.sh flash)."
[ "$MODE" = usb ] && echo "The ESP32 needs Seeed's factory program in USB mode: write back the backup you made before flashing ours (docs/architecture.md)."
exit 0
