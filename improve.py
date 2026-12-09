""""Help improve Lotus": off unless the person opts in, with a consent of its own in Lotus ID (separate from the voiceprint
consent). When on, this Lotus keeps that person's own recognised lines, text only, in a separate encrypted store for
KEEP_DAYS, and nothing else: never a guest's line, never a teammate's, never a muted line, never audio. Withdrawing
deletes everything given. No training uses it yet.

- Consent: service.py's sync reads person.improve from Lotus ID's GET /device and writes data/improve.json with
  set_consent(). It fails closed: no file, an old one (STALE_S, a machine that slept and hasn't synced) or "on": false
  and nothing is saved. Seeing "on": false deletes the store at once.
- Store: improve/YYYYMMDD.enc beside logs/ (on a hosted machine, on its volume), one line per kept line, each sealed with
  AES-GCM under LOTUS_IMPROVE_KEY (32 bytes, base64; a Fly secret, never written beside the store). No key: nothing saved.
- Expiry: files past KEEP_DAYS go on every keep() (at most hourly) and at Lotus's start, so a sleeping machine catches up.

    .venv/bin/python improve.py status            # consent, files, oldest day
    .venv/bin/python improve.py forget CONV       # drop one conversation's lines
"""
import base64, datetime, glob, json, os, sys, threading, time
from speaker import SPREAD_W, voice_key

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get("LOTUS_HOME")
STORE = os.path.join(HOME or HERE, "improve")
CONSENT = os.path.join(HOME or HERE, "data", "improve.json")
KEEP_DAYS = 90
STALE_S = 3 * 86400     # a consent not re-read from Lotus ID in this long counts as off
BAR = 1.40              # refresh.STRICT: the line must be its speaker's beyond reasonable doubt
_lock, _pruned = threading.Lock(), [0.0]


def _key():
    k = os.environ.get("LOTUS_IMPROVE_KEY")
    if not k: return None
    try: k = base64.b64decode(k)
    except ValueError: return None
    return k if len(k) == 32 else None


def consent(now=None):
    """{"person", "id", "on"} if the opt-in is current, else None (off, unknown or stale)."""
    try:
        with open(CONSENT) as f: c = json.load(f)
    except (OSError, ValueError): return None
    now = time.time() if now is None else now
    if c.get("on") is not True or not c.get("person") or now - float(c.get("checked") or 0) > STALE_S: return None
    return c


def set_consent(person, on, now=None, pid=None):
    """From service.py's sync: who this Lotus is for (name, Lotus ID person id) and whether they opted in. Off deletes
    everything given."""
    os.makedirs(os.path.dirname(CONSENT), exist_ok=True)
    tmp = CONSENT + ".tmp"
    with open(tmp, "w") as f: json.dump({"person": person, "id": pid, "on": bool(on), "checked": time.time() if now is None else now}, f)
    os.replace(tmp, CONSENT)
    if not on: wipe()


def wipe():
    """Deletes the whole store. Returns how many files went."""
    with _lock:
        files = glob.glob(os.path.join(STORE, "*.enc"))
        for f in files: os.remove(f)
        return len(files)


def prune(now=None):
    """Off or unknown: everything goes. On: files older than KEEP_DAYS go."""
    if consent(now) is None: return wipe()
    old = f"{(datetime.datetime.now() if now is None else datetime.datetime.fromtimestamp(now)) - datetime.timedelta(days=KEEP_DAYS):%Y%m%d}"
    n = 0
    with _lock:
        for f in glob.glob(os.path.join(STORE, "*.enc")):
            if os.path.basename(f)[:8] < old: os.remove(f); n += 1
    return n


def confident(rec):
    top = rec.get("top")
    if top is None: return False
    other = rec.get("spread") if len(rec.get("scores") or {}) >= 3 else rec.get("lead")
    return other is not None and top + SPREAD_W * other >= BAR


def keep(rec, now=None):
    """Called by listen.py for every line it writes. Saves it only if it's the opted-in person's own confident line.
    True if saved."""
    if rec.get("muted") or rec.get("guest") or not voice_key(rec): return False   # the cheap checks first: most lines
    now = time.time() if now is None else now
    if now - _pruned[0] > 3600: _pruned[0] = now; prune(now)
    c = consent(now)
    if c is None: return False
    mine = rec["pid"] == c.get("id") if rec.get("pid") else rec["who"].strip().lower() == str(c["person"]).strip().lower()
    if not mine or not confident(rec): return False
    key = _key()
    if key is None: return False
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    body = json.dumps({k: rec.get(k) for k in ("t", "conv", "who", "text", "dur")}).encode()
    nonce = os.urandom(12)
    sealed = base64.b64encode(nonce + AESGCM(key).encrypt(nonce, body, b"lotus-improve-v1")).decode()
    day = (rec.get("t") or "")[:10].replace("-", "") or f"{datetime.datetime.now():%Y%m%d}"
    with _lock:
        os.makedirs(STORE, mode=0o700, exist_ok=True)
        with open(os.path.join(STORE, f"{day}.enc"), "a") as f: f.write(sealed + "\n")
    return True


def read(path):
    """A store file's lines, opened. Lines that don't open (another key, torn) are skipped."""
    with open(path) as f: return [r for r in map(read_one, f) if r is not None]


def forget(conv):
    """Drops one conversation's lines from the store (deleting a conversation deletes what it gave). Returns how many."""
    n = 0
    with _lock:
        for f in glob.glob(os.path.join(STORE, "*.enc")):
            with open(f) as i: lines = i.read().splitlines()
            kept = []
            for l in lines:
                r = read_one(l)
                if r is not None and r.get("conv") == conv: n += 1
                else: kept.append(l)
            if len(kept) != len(lines):
                if kept:
                    with open(f + ".tmp", "w") as o: o.write("".join(x + "\n" for x in kept))
                    os.replace(f + ".tmp", f)
                else: os.remove(f)
    return n


def read_one(line):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.exceptions import InvalidTag
    key = _key()
    if key is None: return None
    try: raw = base64.b64decode(line.strip()); return json.loads(AESGCM(key).decrypt(raw[:12], raw[12:], b"lotus-improve-v1"))
    except (ValueError, InvalidTag): return None


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["forget"] and len(a) == 2: print(f"{forget(a[1])} lines dropped")
    else:
        files = sorted(glob.glob(os.path.join(STORE, "*.enc")))
        print(json.dumps({"consent": consent(), "key": _key() is not None, "files": len(files),
                          "oldest": os.path.basename(files[0])[:8] if files else None}, indent=1))
