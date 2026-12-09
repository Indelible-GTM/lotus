"""Adds a Wi-Fi network to the board's .env (up to five, tried in turn), for the next build and flash.

    python3 scripts/add_wifi.py [path/to/.env]

Type the network's name roughly: on a Mac it's matched against the networks this laptop remembers, so the exact
spelling (an iPhone's curly apostrophe, capitals) is right. The password is read without echoing and written only to
.env (which git ignores). A network already in .env is updated in place; otherwise it takes the first free slot. The
board hears 2.4 GHz only: for an iPhone hotspot, turn on Maximize Compatibility.
"""
import getpass, json, os, re, subprocess, sys

SLOTS = ["", "_2", "_3", "_4", "_5"]


def known_networks():
    """The Wi-Fi networks this Mac remembers (empty elsewhere)."""
    for dev in ("en0", "en1"):
        try: out = subprocess.run(["networksetup", "-listpreferredwirelessnetworks", dev], capture_output=True, text=True).stdout
        except OSError: return []
        nets = [l.strip() for l in out.splitlines()[1:] if l.strip()]
        if nets: return nets
    return []


def norm(s):
    return re.sub(r"\s+", " ", s.replace("’", "'").replace("‘", "'")).strip().lower()


def pick(typed, nets):
    exact = [n for n in nets if norm(n) == norm(typed)]
    if exact: return exact[0]
    close = [n for n in nets if norm(typed) in norm(n)]
    if not close: return typed
    if len(close) == 1:
        ok = input(f"Use \"{close[0]}\" (a network this Mac knows)? [Y/n] ").strip().lower()
        return close[0] if ok in ("", "y", "yes") else typed
    for i, n in enumerate(close[:9], 1): print(f"  {i}. {n}")
    c = input(f"Which one (1-{min(len(close), 9)}, or Enter to keep \"{typed}\")? ").strip()
    return close[int(c) - 1] if c.isdigit() and 1 <= int(c) <= min(len(close), 9) else typed


def main():
    env = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")
    text = open(env).read()
    val = lambda k: (m.group(1).strip().strip('"') if (m := re.search(rf"^{k}=(.*)$", text, re.M)) else "")
    ssid = pick(input("Wi-Fi name: ").strip(), known_networks())
    if not ssid: sys.exit("no name given")
    slot = next((s for s in SLOTS if val(f"WIFI_SSID{s}") == ssid), None) or next((s for s in SLOTS if not val(f"WIFI_SSID{s}")), None)
    if slot is None:
        sys.exit("all five slots are taken: " + ", ".join(val(f"WIFI_SSID{s}") for s in SLOTS) + ". Empty one in .env first.")
    pw = getpass.getpass(f"Password for \"{ssid}\": ")
    if pw and len(pw) < 8: sys.exit("Wi-Fi passwords are at least 8 characters; nothing saved.")
    for k, v in ((f"WIFI_SSID{slot}", ssid), (f"WIFI_PASSWORD{slot}", pw)):
        line = f"{k}={json.dumps(v, ensure_ascii=False)}"
        text = re.sub(rf"^{k}=.*$", lambda _: line, text, flags=re.M) if re.search(rf"^{k}=", text, re.M) else text.rstrip("\n") + "\n" + line + "\n"
    with open(env, "w") as f: f.write(text)
    print(f"Saved \"{ssid}\" as network {SLOTS.index(slot) + 1} of 5. Tell Claude to build and flash.")


if __name__ == "__main__":
    main()
