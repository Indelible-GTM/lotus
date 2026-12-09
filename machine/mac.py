"""Computer use on a company Mac over Tailscale: a worker on Lotus's machine sees the Mac's screen and clicks and types
on it, the way Anthropic's computer use works (screenshot, look, act, screenshot again). Everything goes over SSH with
the machine's own key; on the Mac it uses only what macOS has built in (screencapture, sips, open, and mouse and
keyboard events through JavaScript for Automation), so nothing is installed there.

    python3 machine/mac.py ana@100.64.0.10 shot             # a JPEG of the main screen; prints its path and size
    python3 machine/mac.py HOST click 640 410 [--right|--double]       # in screenshot pixels (= the Mac's points)
    python3 machine/mac.py HOST type "hello there"                     # through the clipboard; text on it is put back after (an image or file on it is not)
    python3 machine/mac.py HOST key cmd+t | return | escape | down ...
    python3 machine/mac.py HOST open https://example.com | Safari       # a URL, a file on the Mac, or an app by name

Screenshots are deleted after an hour. Every action takes a fresh screenshot afterwards and prints its path (--no-shot to skip), so the worker sees what
happened. The screenshot is scaled to the screen's size in points, so its pixels are the coordinates click takes.

One-time setup on the Mac (its owner, in System Settings > Privacy & Security): Remote Login on with the machine's key in
~/.ssh/authorized_keys; Screen & System Audio Recording and Accessibility both allowed for "sshd-keygen-wrapper" (the
process Remote Login runs as). Without Screen Recording a screenshot shows only the wallpaper; without Accessibility
clicks and keys do nothing.
"""
import argparse, json, os, shlex, subprocess, sys, tempfile, time

SHOTS = os.path.join(tempfile.gettempdir(), "mac-shots")
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]

# macOS virtual key codes (ANSI layout) for named keys and the characters a shortcut uses.
KEYS = {"return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
        "left": 123, "right": 124, "down": 125, "up": 126, "pageup": 116, "pagedown": 121, "home": 115, "end": 119,
        "forwarddelete": 117, "f5": 96}
KEYS.update({c: k for c, k in zip("asdfhgzxcv", [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])})
KEYS.update({"b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22,
             "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34,
             "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47,
             "`": 50})
MODS = {"cmd": 0x100000, "command": 0x100000, "shift": 0x20000, "opt": 0x80000, "option": 0x80000, "alt": 0x80000,
        "ctrl": 0x40000, "control": 0x40000}


def ssh(host, cmd, stdin=None, timeout=60):
    r = subprocess.run(SSH + [host, cmd], input=stdin, capture_output=True, timeout=timeout)
    if r.returncode != 0:
        raise SystemExit(f"on {host}: {(r.stderr or r.stdout).decode(errors='replace').strip()[-400:] or 'ssh failed'}")
    return r.stdout


def jxa(host, script):
    """Runs JavaScript for Automation on the Mac (osascript -l JavaScript), from stdin so nothing needs quoting."""
    return ssh(host, "osascript -l JavaScript -", stdin=script.encode()).decode().strip()


def shot(host):
    """The main screen as a JPEG scaled to its size in points (so its pixels are click coordinates). Wakes the display
    first; a locked Mac shows its login window, and without Screen Recording only the wallpaper shows."""
    os.makedirs(SHOTS, exist_ok=True)
    for old in os.listdir(SHOTS):   # someone's screen: kept only as long as a task needs it
        p = os.path.join(SHOTS, old)
        if time.time() - os.path.getmtime(p) > 3600: os.remove(p)
    remote = ("set -e; f=$(mktemp -t lotus).png; j=${f%.png}.jpg; caffeinate -u -t 1 >/dev/null 2>&1 || true; "
              "screencapture -x -m -C -t png \"$f\"; "
              "w=$(osascript -l JavaScript -e 'ObjC.import(\"AppKit\"); $.NSScreen.mainScreen.frame.size.width'); "
              "sips -s format jpeg -s formatOptions 70 --resampleWidth \"$w\" \"$f\" --out \"$j\" >/dev/null; "
              "cat \"$j\"; rm -f \"$f\" \"$j\"")
    try:
        data = ssh(host, remote, timeout=90)
    except SystemExit as e:
        if "could not create image" in str(e):
            raise SystemExit(f"{host} won't share its screen: on that Mac, System Settings > Privacy & Security > Screen & System "
                             "Audio Recording must allow sshd-keygen-wrapper (its owner turns it on once)")
        raise
    if not data.startswith(b"\xff\xd8"): raise SystemExit(f"no screenshot from {host}: {data[:200]!r}")
    path = os.path.join(SHOTS, f"{host.split('@')[-1]}-{time.strftime('%H%M%S')}-{int(time.time() * 1000) % 1000:03d}.jpg")
    with open(path, "wb") as f: f.write(data)
    w, h = jpeg_size(data)
    return path, w, h


def jpeg_size(data):
    i = 2
    while i < len(data) - 9:
        if data[i] != 0xFF: i += 1; continue
        marker, n = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2): return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
        i += 2 + n
    return 0, 0


def click(host, x, y, button="left", count=1):
    down, up, b = (3, 4, 1) if button == "right" else (1, 2, 0)
    return jxa(host, f"""ObjC.import('CoreGraphics');
const p = {{x: {float(x)}, y: {float(y)}}};
$.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, 5, p, 0));
delay(0.05);
for (let i = 1; i <= {int(count)}; i++) {{
  for (const t of [{down}, {up}]) {{
    const e = $.CGEventCreateMouseEvent(null, t, p, {b});
    $.CGEventSetIntegerValueField(e, 1, i);
    $.CGEventPost($.kCGHIDEventTap, e);
    delay(0.03);
  }}
}}
'clicked'""")


def key(host, combo):
    """A key or shortcut: "return", "cmd+t", "cmd+shift+4"."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts: raise SystemExit("no key given")
    *mods, name = parts
    if name not in KEYS: raise SystemExit(f"unknown key {name!r}; known: {', '.join(sorted(KEYS))}")
    bad = [m for m in mods if m not in MODS]
    if bad: raise SystemExit(f"unknown modifier {bad[0]!r}; use cmd, shift, option or ctrl")
    flags = sum({MODS[m] for m in mods})
    return jxa(host, f"""ObjC.import('CoreGraphics');
for (const down of [true, false]) {{
  const e = $.CGEventCreateKeyboardEvent(null, {KEYS[name]}, down);
  $.CGEventSetFlags(e, {flags});
  $.CGEventPost($.kCGHIDEventTap, e);
  delay(0.03);
}}
'pressed'""")


def type_text(host, text):
    """Pastes the text (any characters, any layout) and puts the person's clipboard back afterwards."""
    script = f"""ObjC.import('AppKit'); ObjC.import('CoreGraphics');
const pb = $.NSPasteboard.generalPasteboard;
const old = pb.stringForType($.NSPasteboardTypeString);
pb.clearContents; pb.setStringForType({json.dumps(text)}, $.NSPasteboardTypeString);
for (const down of [true, false]) {{
  const e = $.CGEventCreateKeyboardEvent(null, 9, down);
  $.CGEventSetFlags(e, 0x100000);
  $.CGEventPost($.kCGHIDEventTap, e);
  delay(0.03);
}}
delay(0.4);
pb.clearContents;
if (old && !old.isNil()) pb.setStringForType(old, $.NSPasteboardTypeString);
'typed'"""
    return jxa(host, script)


def open_(host, what):
    if what.startswith("~/"): cmd = f"open \"$HOME\"/{shlex.quote(what[2:])}"   # the Mac's home, not this machine's
    elif "://" in what or what.startswith("/"): cmd = f"open {shlex.quote(what)}"
    else: cmd = f"open -a {shlex.quote(what)}"
    ssh(host, cmd)
    return "opened"


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    a.add_argument("host", help="user@address of the Mac on the tailnet")
    a.add_argument("action", choices=["shot", "click", "type", "key", "open"])
    a.add_argument("args", nargs="*")
    a.add_argument("--right", action="store_true"); a.add_argument("--double", action="store_true")
    a.add_argument("--no-shot", action="store_true", help="don't take a screenshot after the action")
    a.add_argument("--wait", type=float, default=0.8, help="seconds to wait before the screenshot after an action")
    o = a.parse_args(argv)
    if o.action == "shot":
        path, w, h = shot(o.host); print(f"{path} ({w}x{h}; click takes these pixel coordinates)"); return
    if o.action == "click":
        if len(o.args) != 2: raise SystemExit("click X Y")
        print(click(o.host, o.args[0], o.args[1], "right" if o.right else "left", 2 if o.double else 1))
    elif o.action == "type":
        print(type_text(o.host, " ".join(o.args)))
    elif o.action == "key":
        if len(o.args) != 1: raise SystemExit("key COMBO, e.g. key cmd+t")
        print(key(o.host, o.args[0]))
    elif o.action == "open":
        print(open_(o.host, " ".join(o.args)))
    if not o.no_shot:
        time.sleep(o.wait)
        path, w, h = shot(o.host); print(f"after: {path} ({w}x{h})")


if __name__ == "__main__":
    main()
