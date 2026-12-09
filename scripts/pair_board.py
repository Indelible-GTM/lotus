"""Pairs a Lotus board with its owner's Lotus ID and points it at the relay, ready to build and flash. docs/room.md,
"A board", has the steps around it.

    LOTUS_ID_URL=https://<Lotus ID> python3 scripts/pair_board.py [--name "Kitchen board"] [--env firmware/.env]

1. Asks Lotus ID for a pairing code for a board.
2. Shows the code and its link (and, on a Mac, opens a page with the link as a QR code). The board's owner opens the
   link on their phone, signed in to Lotus, and presses Pair, or types the code on Lotus ID's /pair page.
3. Waits for that (up to 10 minutes), then writes the board's address into the firmware's .env:
   PIPECAT_SMALLWEBRTC_URL=<relay>/board?key=<the board's device token>. The token is never printed.

The board then reaches its owner's Lotus through the relay wherever it is plugged in (LOTUS_RELAY, by default
wss://lotus-relay.fly.dev). Removing the board on the website unpairs it; pairing again needs a new build.
Standard library only, like scripts/add_wifi.py.
"""
import argparse, html, json, os, shutil, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import wizard   # standard library only too: its .env writer and HTTP helper

RELAY = os.environ.get("LOTUS_RELAY", "wss://lotus-relay.fly.dev")
KEY = "PIPECAT_SMALLWEBRTC_URL"


def post(url, body):
    """(status, JSON answer) for a JSON POST; status 0 when Lotus ID couldn't be reached."""
    st, raw = wizard._http(url, {"Content-Type": "application/json"}, json.dumps(body).encode(), "POST", timeout=20, raw=True)
    try: return st, json.loads(raw or b"{}")
    except ValueError: return st, {}


def pair(id_url, name, show, every=2.0):
    """Starts a board pairing at Lotus ID, calls show(code, link), and waits for the owner to claim it: the board's
    device token. Raises SystemExit with a plain reason if it can't."""
    st, s = post(id_url.rstrip("/") + "/devices/pair/start", {"kind": "board", "name": name})
    if st != 200: sys.exit(f"Lotus ID wouldn't start a pairing ({st}): {s.get('error', '')}")
    show(s["code"], s["url"])
    while True:
        time.sleep(every)
        st, p = post(id_url.rstrip("/") + "/devices/pair/poll", {"poll": s["poll"]})
        if st == 202 or st == 0 or st >= 500: continue   # waiting, or a moment's trouble reaching Lotus ID
        if st == 200 and p.get("token"): return p["token"], p.get("person") or {}
        sys.exit(f"Pairing stopped ({st}): {p.get('error', '')} Run this again for a new code.")


def write_url(env, url):
    """Sets PIPECAT_SMALLWEBRTC_URL in the firmware's .env (made from .env.example if it isn't there), mode 600."""
    example = os.path.join(os.path.dirname(env), ".env.example")
    if not os.path.exists(env) and os.path.exists(example): shutil.copyfile(example, env)
    wizard.write_env({KEY: url}, env)


def show_qr(code, link):
    print(f"\nOn the board owner's phone, signed in to Lotus, open:\n\n    {link}\n\nand press Pair. Or type the code "
          f"{code} on the website's pairing page. Waiting (up to 10 minutes)...\n", flush=True)
    if sys.platform != "darwin": return
    text = json.dumps(link).replace("<", "\\u003c")   # inside <script>
    page = ("<!doctype html><meta charset=utf-8><title>Pair a Lotus board</title><body style='font:20px system-ui;text-align:center'>"
            "<p>Scan with the phone's camera, then press Pair</p><div id=q style='display:inline-block'></div>"
            f"<p>or type <b>{html.escape(code)}</b></p><script src='https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js'></script>"
            f"<script>new QRCode(document.getElementById('q'),{{text:{text},width:280,height:280}})</script>")
    path = os.path.join(tempfile.mkdtemp(), "pair-board.html")
    with open(path, "w") as f: f.write(page)
    subprocess.run(["open", path], check=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--name", default="Lotus board", help="what the website calls this board")
    ap.add_argument("--env", default=os.path.join(HERE, "..", "firmware", ".env"), help="the firmware's .env")
    ap.add_argument("--id", default=os.environ.get("LOTUS_ID_URL", ""), help="Lotus ID's address (or LOTUS_ID_URL)")
    a = ap.parse_args()
    if not a.id: sys.exit("Set LOTUS_ID_URL (Lotus ID's address) or pass --id.")
    token, person = pair(a.id, a.name, show_qr)
    write_url(a.env, f"{RELAY.rstrip('/')}/board?key={token}")
    who = person.get("name") or "its owner"
    print(f"Paired to {who}. Saved the board's address in {os.path.normpath(a.env)}.\n"
          "Next: add the Wi-Fi it will use (python3 scripts/add_wifi.py in firmware/), then build and flash.")


if __name__ == "__main__":
    main()
