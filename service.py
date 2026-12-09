"""Lotus's background service on a Mac (launchd job <prefix>.lotus-service, installed by `wizard.py start`).

    .venv/bin/python service.py run      # what launchd runs: everything below, kept alive
    .venv/bin/python service.py sync     # sync the voiceprints from Lotus ID once, now

What it does:
- The local setup page, http://localhost:7862/setup (LOTUS_SETUP_PORT): sign-in (ChatGPT through Codex, Claude Code's
  own login, or an Anthropic API key), the apps the workers may use (codex_worker.py's allowlist, each kind ticked or with
  a button to the account's own connector settings, checked again when the person comes back to the page), pairing with
  Lotus ID by QR code, the voiceprints synced, the phone's room, and doctor's checks. install.sh opens it at the end.
- Pairing (docs/managed.md, Contract 1): POST /devices/pair/start, the QR is its url, the phone claims it signed in to
  Lotus ID, and /devices/pair/poll hands this Mac its device token once. Kept in data/device.json (mode 600), never shown.
- Voiceprints: GET /device/voiceprints?format=npz with the device token, written as spk/voiceprints.npz (listen.py
  reloads it when it changes). At start, every hour, and when the relay bridge says Lotus ID changed something
  (LOTUS_SYNC_URL). A person missing from the answer is deleted from the file; a revoked device deletes the synced file.
  A voiceprints.npz built on this Mac before pairing is kept as spk/voiceprints.local.npz.
- On a hosted Lotus whose person agreed (Lotus ID's voice_learn): after each sync, the vectors of lines it named them
  with high confidence go to Lotus ID, which improves their voiceprint (refresh.send_lines; spk/owner.json). No audio.
- The relay bridge (relay_bridge.py, session C's): started once this Mac is paired and listens as a Wi-Fi board, with
  LOTUS_DEVICE_TOKEN, LOTUS_BOARD_KEY, LOTUS_BOARD_PORT, LOTUS_TASK_URL and LOTUS_SYNC_URL; restarted if it stops.
- A teammate's task (from another person's room, through the relay and the bridge): run here with this person's own
  sign-in and apps (a Codex worker), answered as {"text"} or {"error"}.
- Keeps the Mac awake on power (caffeinate -s) so its rooms stay reachable; LOTUS_KEEP_AWAKE=0 turns that off. After
  a sleep everything carries on: the sync catches up within a minute and the bridge is restarted if it died.
- Signals for whatever puts the machine to sleep (a hosted Lotus's cloud/sleep.py): SIGUSR1 takes the bridge down and
  keeps it down, so the relay sees this Lotus leave; SIGUSR2 brings it up at once, with a fresh socket and no backoff.

Only on 127.0.0.1 and ::1. A browser page from anywhere else can't drive it: every POST needs the X-Lotus-Setup header
(which a cross-site page can't send without a CORS preflight this server never answers), the Host must be this Mac's
own, and the bridge's two URLs carry a random key (LOTUS_SERVICE_KEY in lotus.env).

Standard library only (numpy only to list the names in a synced file, when it's there).
"""
import argparse, asyncio, contextlib, glob, http.server, io, json, os, secrets, shutil, signal, socket, socketserver, subprocess
import re, sys, threading, time, urllib.error, urllib.request, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import claude_worker, codex_worker, keys, team, voiceuse, wizard

DATA, LOGS = os.path.join(HERE, "data"), os.path.join(HERE, "logs")
DEVICE = os.path.join(DATA, "device.json")
STATE = os.path.join(LOGS, "service.json")
VOICEPRINTS = wizard.voiceprints_path()   # speaker.VOICEPRINTS
SPK = os.path.dirname(VOICEPRINTS)
LOCAL_COPY = os.path.join(SPK, "voiceprints.local.npz")
SYNC_S = 3600
ROOM_SYNC_S = 60   # a room opening syncs the voiceprints, at most this often
POLL_S = 2         # Lotus ID asks for a poll every 2 s while a code waits to be claimed
SITE = wizard.site()   # the managed website (LOTUS_SITE_URL, or lotus-site.txt from the release); None: no Lotus ID here
LOTUS_ID = (os.environ.get("LOTUS_ID_URL") or SITE or "").rstrip("/")
ROOM_URL = SITE + "/room" if SITE else None
RECORD_URL = SITE + "/voice" if SITE else None
UA = "lotus-mac/1"


def log(*a):
    print(time.strftime("%H:%M:%S"), "service:", *a, flush=True)   # the shape diagnostics.py keeps in a bundle


def env():
    return wizard.read_env()


def port(e=None):
    return wizard.setup_port(e or env())


def service_key():
    """The random key in the bridge's two URLs, made once and kept in lotus.env."""
    e = env()
    if e.get("LOTUS_SERVICE_KEY"): return e["LOTUS_SERVICE_KEY"]
    k = secrets.token_urlsafe(24); wizard.write_env({"LOTUS_SERVICE_KEY": k}); return k


def save_json(path, obj, private=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"   # threads write at the same time
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644), "w") as f: json.dump(obj, f, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------- Lotus ID

def lotus_id(method, path, body=None, token=None, accept="application/json", timeout=20):
    """(status, bytes) from Lotus ID; status 0 when it couldn't be reached."""
    if not LOTUS_ID: return 0, b"no Lotus ID configured"
    h = {"Accept": accept, "User-Agent": UA}
    if body is not None: h["Content-Type"] = "application/json"
    if token: h["Authorization"] = "Bearer " + token
    return wizard._http(LOTUS_ID + path, h, None if body is None else json.dumps(body).encode(), method, timeout=timeout, raw=True)


class Pairing:
    """One pairing at a time: start() asks Lotus ID for a code, a thread polls until the phone claims it."""
    def __init__(self, svc): self.svc, self.cur, self.lock = svc, None, threading.Lock()

    def start(self):
        if not LOTUS_ID: return {"status": "error", "error": "This copy of Lotus isn't connected to a Lotus ID (set LOTUS_SITE_URL)."}
        with self.lock:
            if self.cur and self.cur.get("status") == "waiting" and time.time() < self.cur["until"]: return self.public()
            s, b = lotus_id("POST", "/devices/pair/start", {"kind": "mac", "name": socket.gethostname().split(".")[0]})
            if s != 200:
                self.cur = {"status": "error", "error": f"Lotus ID didn't answer ({s or b.decode()[:80]})"}; return self.public()
            r = json.loads(b)
            self.cur = {"status": "waiting", "code": r["code"], "url": r["url"], "poll": r["poll"], "until": time.time() + 600}
            threading.Thread(target=self.wait, args=(self.cur,), daemon=True).start()
            return self.public()

    def wait(self, cur):
        while cur is self.cur and time.time() < cur["until"]:
            time.sleep(POLL_S)
            s, b = lotus_id("POST", "/devices/pair/poll", {"poll": cur["poll"]})
            if s == 202: continue
            if s == 200:
                r = json.loads(b)
                save_device(r["token"], r.get("device"), r.get("person"))
                cur.update(status="paired"); log(f"paired with Lotus ID as {(r.get('person') or {}).get('name')}")
                self.svc.on_paired(); return
            if s == 410: break
            if s in (400, 404): cur.update(status="error", error=f"Lotus ID refused the code ({s})"); return
        if cur.get("status") == "waiting": cur.update(status="expired")

    def public(self):
        c = self.cur or {}
        return {k: c[k] for k in ("status", "code", "url", "error") if k in c}


def save_device(token, device=None, person=None, paired_at=None):
    """data/device.json (mode 600): this Lotus's Lotus ID device token and who it is. Written by pairing, and by a hosted
    Lotus's start-up from the token its machine was made with."""
    save_json(DEVICE, {"token": token, "device": device or {}, "person": person or {}, "lotus_id": LOTUS_ID,
                       "paired_at": paired_at or time.strftime("%Y-%m-%dT%H:%M:%S")}, private=True)


def valid_npz(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z: have = set(z.namelist())
    except zipfile.BadZipFile: return False
    return {"names.npy", "who.npy", "emb_resnet34.npy", "emb_campp.npy"} <= have


def save_speech(sp):
    """team.SPEECH from GET /device's "speech" (how to say names and words, the words to hear); None removes it. Written
    only when it changed, so the voice and the ears don't read it again for nothing."""
    import team
    if sp is None:
        with contextlib.suppress(OSError): os.remove(team.SPEECH)
        return
    if team.speech() != sp: save_json(team.SPEECH, sp)


def sync_improve(token):
    """From Lotus ID's GET /device: the "help improve Lotus" opt-in (improve.py), who this Lotus is for and whether they
    opted in (anything but a clear yes counts as no, and no deletes what was given); and the names and words its
    account pages set (save_speech)."""
    import improve
    s, b = lotus_id("GET", "/device", token=token)
    if s == 200:
        try: d = json.loads(b)
        except ValueError: d = {}
        if not isinstance(d, dict): d = {}
        p = d.get("person") or {}
        improve.set_consent(p.get("name") or (p.get("email") or "").split("@")[0], p.get("improve") is True, pid=p.get("id"))
        if isinstance(d.get("speech"), dict): save_speech(d["speech"])
        return p
    elif s in (401, 403, 404): improve.set_consent("", False); save_speech(None); return {}
    # otherwise (Lotus ID away) the last answer stands until improve.STALE_S, then it counts as off


def set_owner(person, npz):
    """spk/owner.json, on a hosted Lotus whose person agreed to their voiceprint improving from use (Lotus ID's GET
    /device says voice_learn, for their hosted machine only): their person id, if the synced voiceprints have them, so
    speaker.save_vector keeps their lines, and theirs only, for refresh.send_lines. Anything else removes it, and the
    line vectors waiting with it. `person` None: Lotus ID didn't answer, so nothing changes."""
    if person is None: return
    owner, name = os.path.join(SPK, "owner.json"), None
    if person.get("voice_learn") is True and npz:
        try:
            import numpy as np
            with np.load(io.BytesIO(npz), allow_pickle=False) as d:
                ids, names = [str(x) for x in d["person_ids"]], [str(x) for x in d["names"]]
            if person.get("id") in ids: name = names[ids.index(person["id"])]
        except Exception: name = None
    if name:
        save_json(owner, {"name": name, "person_id": person["id"]}); return
    with contextlib.suppress(OSError): os.remove(owner)
    if not os.path.exists(os.path.join(SPK, "voiceprints-v1.npz")):   # an office machine's are refresh.py's own
        for f in glob.glob(os.path.join(SPK, "line-vectors", "*.jsonl*")):
            with contextlib.suppress(OSError): os.remove(f)


def send_lines(token):
    """The owner's confident lines' vectors to Lotus ID (refresh.send_lines), when owner.json says so."""
    if not os.path.exists(os.path.join(SPK, "owner.json")): return 0
    import refresh
    return refresh.send_lines(lambda body: lotus_id("POST", "/device/voiceprint/lines", body, token=token, timeout=60)[0])


def named(dev, person):
    """The person's name as Lotus ID has it now, into device.json and, where a hosted machine's files still say "Me", those
    (wizard.name_owner): they may have typed it after the machine was made, and a hosted one is suspended, seldom started again."""
    if not (name := (person or {}).get("name")): return
    if name != (dev.get("person") or {}).get("name") and wizard.device().get("token") == dev["token"]:   # not paired anew meanwhile
        save_device(dev["token"], dev.get("device"), person, dev.get("paired_at"))
    if wizard.name_owner(name): log("the team file has its person's name now")


JAM = []   # the relay's tickets for the guests in this machine's room now (relay_bridge: someone joined with its code)


def sync():
    """Voiceprints from Lotus ID into spk/voiceprints.npz: this person's, their teams', and the guests in the room now
    (JAM). Returns what happened, for the page and logs/service.json."""
    dev = wizard.device()
    if not dev.get("token"): return {"ok": None, "message": "not paired with Lotus ID"}
    person = None
    try: person = sync_improve(dev["token"])
    except Exception as e: log(f"improve consent not synced ({type(e).__name__}: {e})")
    try: named(dev, person)
    except Exception as e: log(f"the person's name not updated ({type(e).__name__}: {e})")
    jam = ",".join(t for t in JAM if isinstance(t, str) and re.fullmatch(r"[0-9a-f-]{36}\.\d+\.[0-9a-f]{32}", t))
    heard = voiceuse.waiting(SPK)   # whom this Lotus recognised since the last sync, a day each: their voiceprint is in use
    if heard and lotus_id("POST", "/device/heard", {"heard": heard}, token=dev["token"])[0] == 200: voiceuse.told(SPK, heard)
    s, b = lotus_id("GET", "/device/voiceprints?format=npz" + (f"&jam={jam}" if jam else "") + voiceuse.SAYS, token=dev["token"],
                    accept="application/octet-stream", timeout=60)
    os.makedirs(SPK, exist_ok=True)
    mark = os.path.join(DATA, "voiceprints-sync.json")   # the file there came from Lotus ID: the sync may delete it
    def drop_synced():
        if os.path.exists(mark) and os.path.exists(VOICEPRINTS): os.remove(VOICEPRINTS)
    if s == 401:   # this Mac was unpaired (or the person deleted): it keeps nobody's voice from Lotus ID
        set_owner({}, None); voiceuse.forget(SPK)
        drop_synced()
        with contextlib.suppress(OSError): os.remove(mark)
        with contextlib.suppress(OSError): os.remove(DEVICE)
        return {"ok": False, "unpaired": True, "message": "Lotus ID no longer knows this Mac: pair it again on this page"}
    if s == 204 or (s == 200 and not b):
        set_owner(person, None)
        drop_synced()
        save_json(mark, {"at": time.time(), "people": []})
        return {"ok": True, "message": "nobody on your team has recorded a voice yet", "people": []}
    # read in full, pickles refused, before it replaces anything: speaker.py loads this file with allow_pickle=True
    people = wizard.voiceprint_names(b) if s == 200 and valid_npz(b) else None
    if people is None:
        return {"ok": False, "message": f"couldn't sync (Lotus ID: {s or b.decode()[:80]}); keeping what's here"}
    set_owner(person, b)
    if os.path.exists(mark) and os.path.exists(VOICEPRINTS):
        with open(VOICEPRINTS, "rb") as f:
            if f.read() == b:   # unchanged: no write, so listen.py's speaker ID doesn't reload for nothing
                return {"ok": True, "message": f"up to date: {', '.join(people)}" if people else "up to date", "people": people}
    if os.path.exists(VOICEPRINTS) and not os.path.exists(mark) and not os.path.exists(LOCAL_COPY):
        shutil.copy2(VOICEPRINTS, LOCAL_COPY)   # built on this Mac before it was paired: kept, not lost
    tmp = VOICEPRINTS + ".sync.tmp"
    with open(tmp, "wb") as f: f.write(b)
    os.replace(tmp, VOICEPRINTS)
    save_json(mark, {"at": time.time(), "people": people})
    return {"ok": True, "message": f"synced: {', '.join(people)}" if people else "synced", "people": people}


# ---------------------------------------------------------------- the service

class Service:
    def __init__(self):
        self.pairing, self.wake, self.stop = Pairing(self), threading.Event(), threading.Event()
        self.held, self.kick = threading.Event(), threading.Event()   # the bridge held down; the bridge loop told to look again
        self.bridge, self.bridge_state, self.vp, self.login_proc = None, "off", {}, None
        self.lock = threading.Lock()
        self.key = service_key()

    def state(self):
        st = {"pid": os.getpid(), "at": time.time(), "bridge": self.bridge_state, "voiceprints": self.vp, "setup": setup_url()}
        with self.lock:
            try: save_json(STATE, st)
            except OSError as e: log(f"couldn't write {STATE}: {e}")
        return st

    def sync_soon(self, why=None, jam=None):
        """The bridge asks: a push from Lotus ID ("changed") or someone joining or leaving the room ("jam") always syncs; a
        room opening or the bridge reconnecting ("room", "connect") only if the last sync is over ROOM_SYNC_S old. Every
        ask carries the guests' tickets as the bridge has them now."""
        global JAM
        if isinstance(jam, list): JAM = [str(t) for t in jam[:8]]
        if why in ("room", "connect") and time.time() - self.vp.get("at", 0) < ROOM_SYNC_S:   # only the hints; a push (or a
            return {"ok": True, "skipped": "synced just now"}                                   # bridge that gives no reason) syncs
        self.wake.set()
        return {"ok": True}

    def sync_now(self):
        try: self.vp = {**sync(), "at": time.time()}
        except Exception as e: self.vp = {"ok": False, "message": f"{type(e).__name__}: {e}", "at": time.time()}
        try: send_lines(wizard.device().get("token"))   # a hosted Lotus: its owner's lines, toward a better voiceprint
        except Exception as e: log(f"line vectors not sent ({type(e).__name__}: {e})")
        if self.vp.get("ok") is not None: log("voiceprints:", self.vp["message"])
        if self.vp.get("unpaired"): self.restart_bridge()   # its token is revoked; bridge_loop sees "not paired" and waits
        self.state()
        return self.vp

    def on_paired(self):
        self.wake.set(); self.restart_bridge()   # Lotus learns it's paired at its next turn (listener.room_change)

    # the hourly sync, and on demand
    def sync_loop(self):
        last = 0.0
        while not self.stop.is_set():
            # wall clock: after a sleep it catches up at once. Someone's first line of the day: told now, before this machine may sleep
            if self.wake.is_set() or time.time() - last >= SYNC_S or voiceuse.waiting(SPK, since=last):
                self.wake.clear(); last = time.time()
                self.sync_now()
            self.wake.wait(60)

    # the relay bridge
    def bridge_cmd(self):
        e, dev = env(), wizard.device()
        script = os.path.join(HERE, "relay_bridge.py")
        if not os.path.exists(script): return None, "missing"
        if not dev.get("token"): return None, "not paired"
        if e.get("LOTUS_BOARD") != "wifi": return None, "off (Lotus isn't listening as a Wi-Fi board)"
        p = port(e)
        # a clean base plus lotus.env as it is now: the service's own environment is lotus.env as it was at its start
        base = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LANG", "TZ", "TMPDIR") if k in os.environ}
        envs = {**base, **{k: v for k, v in e.items() if v}, "LOTUS_DEVICE_TOKEN": dev["token"],
                "LOTUS_BOARD_PORT": str(wizard.board_port(e)), "LOTUS_TASK_URL": f"http://127.0.0.1:{p}/task/{self.key}",
                "LOTUS_SYNC_URL": f"http://127.0.0.1:{p}/sync/{self.key}"}
        return ([sys.executable, "-u", script], envs), "starting"

    def pause(self, s):
        """Waits s seconds, or until stopped, held or brought back (hold_bridge)."""
        self.kick.wait(s); self.kick.clear()

    def bridge_loop(self):
        wait = 5
        while not self.stop.is_set():
            cmd, why = (None, "held") if self.held.is_set() else self.bridge_cmd()
            if cmd is None:
                if why != self.bridge_state: self.bridge_state = why; self.state()   # written when it changes, not every 30 s
                self.pause(30); continue
            out = open(os.path.join(LOGS, "relay_bridge.log"), "a")
            t0 = time.time()
            self.bridge = subprocess.Popen(cmd[0], env=cmd[1], cwd=HERE, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            self.bridge_state = "running"; self.state(); log("relay bridge started")
            self.bridge.wait(); out.close()
            if self.stop.is_set(): return
            if self.kick.is_set(): self.kick.clear(); continue   # held, or brought back on purpose: no backoff
            self.bridge_state = f"stopped (exit {self.bridge.returncode}); restarting"; self.state()
            wait = 5 if time.time() - t0 > 300 else min(wait * 2, 60)
            log(f"relay bridge stopped ({self.bridge.returncode}); again in {wait} s")
            self.pause(wait)

    def restart_bridge(self):
        if self.bridge and self.bridge.poll() is None: self.bridge.terminate()

    def hold_bridge(self, held):
        """SIGUSR1 (held): the bridge down until SIGUSR2 (not held), which brings it straight back up."""
        (self.held.set if held else self.held.clear)()
        log("relay bridge held down" if held else "relay bridge back up")
        self.kick.set(); self.restart_bridge()

    # sign-in
    def sign_in(self, how):
        """Starts the browser sign-in. lotus.env changes only once it worked (after_login): a click on the other choice
        that goes nowhere mustn't drop the key or the sign-in Lotus is using."""
        e = env()
        vals = wizard.signin_values(how, e)
        if how == "codex":
            home = vals["LOTUS_CODEX_HOME"]; os.makedirs(home, exist_ok=True)
            cli = codex_worker.codex_bin()
            if not cli: return {"ok": False, "message": "Codex isn't installed: run the install line again"}
            cmd, envs = [cli, "login"], codex_worker.env(home)
        elif how == "claude":
            cli = wizard.claude_cli()
            if not cli: return {"ok": False, "message": "Claude Code isn't installed"}
            cmd, envs = [cli, "auth", "login"], {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")}
        else: return {"ok": False, "message": "unknown sign-in"}
        if self.login_proc and self.login_proc.poll() is None: self.login_proc.terminate()
        out = open(os.path.join(LOGS, "signin.log"), "a")
        p = subprocess.Popen(cmd, env=envs, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=HERE)
        self.login_proc = p
        threading.Thread(target=self.after_login, args=(p, how, vals, out), daemon=True).start()
        return {"ok": True, "message": "Your browser opens a sign-in page: sign in there, then come back here."}

    def after_login(self, p, how, vals, out):
        try: p.wait(timeout=900)
        except subprocess.TimeoutExpired: p.terminate(); return
        finally: out.close()
        ok = wizard.codex_signed_in(vals["LOTUS_CODEX_HOME"])[0] if how == "codex" else bool(wizard.claude_login())
        log(f"sign-in ({how}): {'done' if ok else 'not finished'}")
        if not ok: return
        wizard.write_env(vals)
        Apps.refresh(how, vals.get("LOTUS_CODEX_HOME"), force=True)
        restart_listener()

    def api_key(self, key):
        ok, msg = wizard.check_anthropic(key, env())
        if ok is False: return {"ok": False, "message": "That key was refused: check you copied all of it."}
        wizard.write_env({**wizard.signin_values("apikey", env()), "ANTHROPIC_API_KEY": key})
        restart_listener()
        return {"ok": True, "message": "Saved. Lotus restarts with it."}

    # a teammate's task, through the relay
    def task(self, body):
        e = env()
        brief = (body.get("brief") or "").strip()
        if not brief: return {"error": "no brief"}
        kb = wizard.workspace(e)
        brief = ("Someone on your team asked for this in a Lotus room they share with you; it was heard as your request "
                 f"(you are {(wizard.device().get('person') or {}).get('name') or 'this Mac’s owner'}). Do it as you would for them "
                 "in person, then report back in a sentence or two the room can hear.\n\n" + brief)
        how = (f"You do one task for the people in a Lotus room, working in {kb}; read its CLAUDE.md first. Report back in a "
               "sentence or two that can be read aloud. " + team.WORKER_RULES)
        sign_in = wizard.signin_of(e)
        if sign_in == "codex":
            r = asyncio.run(codex_worker.run(brief, kb, effort="medium", h=e.get("LOTUS_CODEX_HOME"), instructions=how))
        elif sign_in in ("claude", "token"):   # the claude program, with the person's allowed claude.ai connectors
            r = asyncio.run(claude_worker.run(brief, kb, model="opus", instructions=how))
        else: return {"error": "tasks from other rooms run with a ChatGPT or Claude sign-in, not an API key"}
        log(f"teammate task from room {body.get('room')}: {r['status']}")
        return {"text": r["summary"]} if r["status"] == "completed" else {"error": r["summary"]}

    def forever(self, loop):
        """A loop that fails is logged and started again a minute later, not lost until the next restart."""
        while not self.stop.is_set():
            try: loop(); return
            except Exception as e:
                log(f"{loop.__name__} failed: {type(e).__name__}: {e}; again in 60 s"); self.stop.wait(60)

    def run(self):
        os.makedirs(LOGS, exist_ok=True)
        log(f"Lotus service: setup page {setup_url()}")
        servers = []
        def bye(*_):
            self.stop.set(); self.wake.set(); self.kick.set(); self.restart_bridge()
            for s in servers: threading.Thread(target=s.shutdown, daemon=True).start()
        # before this pid is written anywhere (logs/service.json), so a signal can't arrive to its default action
        signal.signal(signal.SIGTERM, bye); signal.signal(signal.SIGINT, bye)
        signal.signal(signal.SIGUSR1, lambda *_: self.hold_bridge(True))
        signal.signal(signal.SIGUSR2, lambda *_: self.hold_bridge(False))
        servers += serve(self)
        if wizard.MAC and env().get("LOTUS_KEEP_AWAKE", "1") != "0" and shutil.which("caffeinate"):
            subprocess.Popen(["caffeinate", "-s", "-w", str(os.getpid())])
        threading.Thread(target=self.forever, args=(self.sync_loop,), daemon=True).start()
        threading.Thread(target=self.forever, args=(self.bridge_loop,), daemon=True).start()
        self.state()
        self.stop.wait()
        time.sleep(0.5)


def restart_listener():
    """Restarts listen.py so it picks up a new sign-in: launchd/restart.sh, which waits until no worker is running (a
    restart kills them mid-task). In the background; a no-op off a Mac."""
    if not wizard.MAC: return
    # no workers list: listen.py hasn't started its Room (a USB board not plugged in yet), so nothing can be cut off,
    # and restart.sh would wait for a list that never comes
    now = [] if os.path.exists(os.path.join(LOGS, "workers.json")) else ["--now"]
    out = open(os.path.join(LOGS, "restart.log"), "a")
    subprocess.Popen(["/bin/bash", os.path.join(HERE, "launchd", "restart.sh"), *now], cwd=HERE, stdout=out,
                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)


def setup_url():
    return f"http://localhost:{port()}/setup"


# ---------------------------------------------------------------- the page and its API

def status(svc):
    e = env()
    a = argparse.Namespace(offline=True, quiet=True, json=True, fast=True)
    checks = wizard.checks(a)
    dev = wizard.device()
    how = wizard.signin_of(e)
    signed = next((c for c in checks if c["id"] == "signin"), {})
    return {"signin": {"how": how, "ok": signed.get("ok"), "message": signed.get("message"),
                       "busy": bool(svc.login_proc and svc.login_proc.poll() is None)},
            "pairing": svc.pairing.public(), "person": dev.get("person"), "voiceprints": svc.vp, "bridge": svc.bridge_state,
            "room": ROOM_URL, "record": RECORD_URL, "checks": checks, "diagnostics": diagnostics_available()}


class Apps:
    """The account's apps for the page: the last answer at once, a new one asked for in the background (it can take a
    minute), never two at a time."""
    lock, busy, error = threading.Lock(), False, None

    @classmethod
    def refresh(cls, how, home=None, force=False):
        """how: "codex" (ChatGPT's apps, in the install's Codex home) or a Claude sign-in (claude.ai's connectors)."""
        with cls.lock:
            if cls.busy: return
            cls.busy = True
        def run():
            try:
                if how == "codex": codex_worker.configure(h=home, force=force)
                else: claude_worker.configure()
                cls.error = None
            except Exception as ex:
                cls.error = f"Couldn't ask {'ChatGPT' if how == 'codex' else 'Claude'} for your apps: {str(ex)[:120] or type(ex).__name__}"
            finally: cls.busy = False
        threading.Thread(target=run, daemon=True).start()


def connectors(refresh=False):
    e = env()
    how = wizard.signin_of(e)
    if how not in ("codex", "claude", "token"): return {"how": how, "groups": None, "message": "With an API key, Lotus has no connected apps."}
    home = e.get("LOTUS_CODEX_HOME")
    codex = how == "codex"
    seen = codex_worker.configured(home) if codex else claude_worker.configured()
    if refresh or seen is None: Apps.refresh(how, home, force=bool(refresh))
    out = {"how": how, "settings": codex_worker.SETTINGS["chatgpt"] if codex else claude_worker.SETTINGS, "checking": Apps.busy, "error": Apps.error}
    if seen is None:
        return {**out, "groups": None, "message": Apps.error or f"Asking {'ChatGPT' if codex else 'Claude'} which apps you've connected (up to a minute)…"}
    name = (lambda n: n) if codex else claude_worker.bare
    groups = [{"kind": k, "label": label, "apps": [name(a["name"]) for a in seen["apps"] if a["kind"] == k]} for k, (label, _) in codex_worker.GROUPS.items()]
    other = seen.get("other") if codex else [claude_worker.bare(n) for n in seen.get("denied") or [] if n.startswith("claude.ai ")]
    return {**out, "groups": groups, "other": other or [], "at": seen.get("at")}


def diagnostics_available():
    """diagnostics.py (the bundle builder and scrubber) is in this build, and there's a support service to send to."""
    try: import diagnostics  # noqa: F401
    except ImportError: return False
    return bool(SITE)


def diagnostics(svc):
    import diagnostics
    e = env()
    lines = []
    for f in ("lotus.log", "service.log"):
        with contextlib.suppress(OSError):
            with open(os.path.join(LOGS, f), errors="replace") as fh: lines += fh.readlines()[-300:]
    checks = wizard.checks(argparse.Namespace(offline=True, quiet=True, json=True))
    seen = codex_worker.configured(e.get("LOTUS_CODEX_HOME")) or {}
    b = diagnostics.make(doctor=checks, log_lines=lines, known_secrets=[v for v in e.values() if v] + [wizard.device().get("token") or ""] + keys.secrets(),
                            lotus_version=e.get("LOTUS_VERSION") or "dev", signin=wizard.SIGN_IN_NAMES.get(wizard.signin_of(e), "none"),
                            connectors=[{"name": a["name"], "present": True} for a in seen.get("apps", [])],
                            service={"setup_url": setup_url(), "bridge": svc.bridge_state})
    req = urllib.request.Request((SITE or "") + "/help/api/diagnostics", data=json.dumps(b).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": UA}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read())


class Handler(http.server.BaseHTTPRequestHandler):
    svc = None
    server_version = "lotus"

    def log_message(self, fmt, *a): pass

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text") or ctype.endswith("json") else ""))
        self.send_header("Content-Length", str(len(data))); self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY"); self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers(); self.wfile.write(data)

    def ours(self):
        host = (self.headers.get("Host") or "").lower()
        p = port()
        return host in (f"localhost:{p}", f"127.0.0.1:{p}", f"[::1]:{p}")

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1 << 20: return {}
        try: b = json.loads(self.rfile.read(n) or b"{}")
        except ValueError: return {}
        return b if isinstance(b, dict) else {}   # every caller reads fields

    def do_GET(self):
        if not self.ours(): return self.send(403, {"error": "not this Mac"})
        path = self.path.split("?")[0]
        if path != "/healthz" and keys.hosted(): return self.send(404, {"error": "no setup page on a hosted Lotus"})
        if path in ("/", "/setup"): return self.send(200, PAGE, "text/html")
        if path == "/api/status": return self.send(200, status(self.svc))
        if path == "/api/connectors": return self.send(200, connectors())   # read-only: asking again is a POST
        if path == "/healthz": return self.send(200, {"ok": True})
        self.send(404, {"error": "no such page"})

    def do_POST(self):
        path = self.path.split("?")[0]
        if path.startswith(("/task/", "/sync/")):   # the relay bridge: the key, not the header
            if not secrets.compare_digest(path.split("/", 2)[2], self.svc.key): return self.send(403, {"error": "bad key"})
            if path.startswith("/sync/"):
                b = self.body(); return self.send(200, self.svc.sync_soon(b.get("why"), b.get("jam")))
            return self.send(200, self.svc.task(self.body()))
        if not self.ours() or self.headers.get("X-Lotus-Setup") != "1": return self.send(403, {"error": "not from the setup page"})
        # a hosted Lotus is set up from its account page (signin.py); here only its own workers could ask, and one mustn't
        # change how Lotus signs in (an API key would turn the brain into the Agent SDK's, which runs the workspace's hooks)
        if keys.hosted(): return self.send(403, {"error": "no setup page on a hosted Lotus"})
        b = self.body()
        if path == "/api/signin": return self.send(200, self.svc.sign_in(b.get("how")))
        if path == "/api/apikey": return self.send(200, self.svc.api_key((b.get("key") or "").strip()))
        if path == "/api/pair": return self.send(200, self.svc.pairing.start())
        if path == "/api/connectors": return self.send(200, connectors(refresh=True))
        if path == "/api/sync": return self.send(200, self.svc.sync_now())
        if path == "/api/restart": restart_listener(); return self.send(200, {"ok": True})
        if path == "/api/diagnostics":
            try: return self.send(200, diagnostics(self.svc))
            except Exception as e: return self.send(200, {"error": f"{type(e).__name__}: {str(e)[:200]}"})
        self.send(404, {"error": "no such action"})


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads, allow_reuse_address = True, True


class Server6(Server):
    address_family = socket.AF_INET6


def serve(svc):
    Handler.svc = svc
    out, p = [], port()
    for cls, host in ((Server, "127.0.0.1"), (Server6, "::1")):
        try: s = cls((host, p), Handler)
        except OSError as e:
            if host == "127.0.0.1": raise SystemExit(f"port {p} is taken ({e}): set LOTUS_SETUP_PORT in lotus.env")
            continue
        threading.Thread(target=s.serve_forever, daemon=True).start(); out.append(s)
    return out


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lotus setup</title>
<style>
:root{--bg:#faf9f7;--card:#fff;--ink:#1c1b1a;--mute:#6b6862;--line:#e6e2dc;--ok:#1f7a4d;--warn:#a86400;--bad:#b3261e;--accent:#3b4cca}
@media (prefers-color-scheme:dark){:root{--bg:#161514;--card:#1f1e1c;--ink:#f1eee9;--mute:#a19d96;--line:#34322e;--ok:#5bc48f;--warn:#e0a54a;--bad:#f2766d;--accent:#8f9cff}}
*{box-sizing:border-box}[hidden]{display:none!important}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
main{max-width:720px;margin:0 auto;padding:32px 16px 64px}h1{font-size:28px;margin:0 0 4px}p.lead{color:var(--mute);margin:0 0 24px}
section{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;margin:0 0 16px}
h2{font-size:18px;margin:0 0 8px;display:flex;gap:10px;align-items:center}.n{display:inline-grid;place-items:center;width:26px;height:26px;border-radius:50%;background:var(--line);font-size:14px}
.done .n{background:var(--ok);color:#fff}.mute{color:var(--mute)}button,.btn{font:inherit;border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:10px;padding:8px 14px;cursor:pointer;text-decoration:none;display:inline-block}
button.primary,.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}button:disabled{opacity:.5;cursor:default}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:10px}ul{list-style:none;padding:0;margin:8px 0 0}li{padding:6px 0;border-top:1px solid var(--line);display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
li:first-child{border-top:0}.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}.you{font-size:12px;border:1px solid var(--warn);color:var(--warn);border-radius:6px;padding:0 6px}
input{font:inherit;padding:8px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);min-width:0;flex:1}
#qr,#roomqr{background:#fff;padding:10px;border-radius:10px;display:inline-block;margin-top:10px}.small{font-size:14px}details summary{cursor:pointer;color:var(--mute)}code{word-break:break-all}
</style></head><body><main>
<h1>Set up Lotus</h1><p class="lead">A few steps only you can do. This page checks each one by itself; leave it open.</p>

<section id="s-signin"><h2><span class="n">1</span>Sign in</h2>
<p class="mute" id="signin-msg">Checking…</p>
<div class="row" id="signin-buttons">
<button class="primary" onclick="signin('codex')">Sign in with ChatGPT</button>
<button onclick="signin('claude')">Use Claude instead</button>
<button onclick="document.getElementById('key').hidden=false">Use an API key</button></div>
<div class="row"><button id="signin-change" hidden onclick="changing=true;refresh()">Change how Lotus signs in</button></div>
<div class="row" id="key" hidden><input id="keyval" type="password" placeholder="sk-ant-api…" autocomplete="off"><button onclick="apikey()">Save key</button></div>
</section>

<section id="s-apps"><h2><span class="n">2</span>Your apps</h2>
<p class="mute" id="apps-msg">Lotus's helpers use the apps you've connected in ChatGPT: email, calendar, documents, chat, notes, CRM, tasks. Nothing else (no payments).</p>
<ul id="apps"></ul><div class="row"><a class="btn" id="apps-settings" target="_blank" rel="noopener" onclick="visited=true">Open connector settings</a><button onclick="apps(true)">Check again</button></div>
</section>

<section id="s-id"><h2><span class="n">3</span>Lotus ID and your phone</h2>
<p class="mute" id="id-msg">Pair this Mac with your Lotus ID: scan the code with your phone's camera and sign in there.</p>
<div class="row"><button class="primary" id="pair" onclick="pair()">Show the code</button></div>
<div id="pairbox" hidden><div id="qr"></div><p class="small mute">Or open on this Mac: <a id="pairlink" target="_blank" rel="noopener"></a></p></div>
</section>

<section id="s-voice"><h2><span class="n">4</span>Your voice</h2>
<p class="mute" id="voice-msg">Lotus knows who's talking from a minute of each person reading aloud, recorded on the Lotus website. You tick the consent box yourself.</p>
<div class="row"><a class="btn primary" id="record" target="_blank" rel="noopener">Record my voice</a><button onclick="syncnow()">Sync now</button></div>
</section>

<section id="s-room"><h2><span class="n">5</span>Talk to Lotus from your phone</h2>
<p class="mute">Scan this with your phone and add the page to your home screen (Share, then Add to Home Screen). Allow the microphone when it asks.</p>
<div id="roomqr"></div><p class="small"><a id="roomlink" target="_blank" rel="noopener"></a></p>
</section>

<section><h2>Everything else</h2><ul id="checks"></ul>
<div class="row"><button id="diag" onclick="diag()" hidden>Send diagnostics to support</button><span id="diag-msg" class="small mute"></span></div></section>
</main>
<script src="https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js"></script>
<script>
const H={"X-Lotus-Setup":"1","Content-Type":"application/json"};
const $=id=>document.getElementById(id);
async function post(p,b){const r=await fetch(p,{method:"POST",headers:H,body:JSON.stringify(b||{})});return r.json()}
function qr(el,text){el.innerHTML="";try{new QRCode(el,{text,width:180,height:180})}catch(e){el.textContent=text}}
function mark(id,done){$(id).classList.toggle("done",!!done)}
let roomShown=false, last=null, changing=false, visited=false;
const appsIntro=document.getElementById("apps-msg").textContent;
async function refresh(){
  const s=await (await fetch("/api/status")).json(); last=s;
  const si=s.signin;
  $("signin-msg").textContent = si.busy ? "Waiting for you to finish signing in, in your browser…" : (si.message||"Not signed in yet.");
  $("signin-msg").className = si.ok ? "ok" : "mute"; mark("s-signin", si.ok);
  $("signin-buttons").hidden = !!si.ok && !changing; $("signin-change").hidden = !si.ok || changing;
  const p=s.pairing||{};
  if(s.person){ $("id-msg").textContent="Paired as "+(s.person.name||s.person.email)+"."; $("id-msg").className="ok"; $("pair").hidden=true; $("pairbox").hidden=true; mark("s-id",true);}
  else if(p.status==="waiting"){ $("pairbox").hidden=false; if($("pairlink").textContent!==p.url){qr($("qr"),p.url); $("pairlink").textContent=p.url; $("pairlink").href=p.url;} }
  else if(p.status==="expired"){ $("id-msg").textContent="That code expired. Show a new one."; $("pairbox").hidden=true; }
  else if(p.status==="error"){ $("id-msg").textContent=p.error; }
  const v=s.voiceprints||{}; const me=s.person&&s.person.name; const have=(v.people||[]);
  $("voice-msg").textContent = !s.person ? "Pair with Lotus ID first (step 3)." : have.length ? "Lotus knows: "+have.join(", ")+"." + (me&&!have.includes(me)?" Not you yet: record your voice.":"") : (v.message||"No voices yet: record yours.");
  mark("s-voice", me && have.includes(me)); $("record").href=s.record;
  if(!s.room){["s-id","s-voice","s-room"].forEach(i=>$(i).hidden=true)}
  else if(!roomShown){qr($("roomqr"),s.room); $("roomlink").textContent=s.room; $("roomlink").href=s.room; roomShown=true;}
  $("checks").innerHTML = s.checks.map(c=>`<li><span class="${c.ok?'ok':c.ok===false?'bad':'warn'}">${c.ok?'✓':c.ok===false?'✗':'!'}</span><span><b>${esc(c.id)}</b>: ${esc(c.message)}${c.fix?`<br><span class="small mute">${c.person?'<span class="you">you</span> ':''}${esc(c.fix)}</span>`:''}</span></li>`).join("");
  $("diag").hidden=!s.diagnostics;
}
function esc(t){return String(t||"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]))}
let appsTimer=null;
async function apps(refresh){
  clearTimeout(appsTimer);
  const a=refresh ? await post("/api/connectors") : await (await fetch("/api/connectors")).json();
  if(a.checking) appsTimer=setTimeout(()=>apps(false),3000);
  $("apps-msg").textContent = a.checking ? "Checking with ChatGPT (this can take a minute)…" : (a.error || appsIntro);
  if(a.settings){$("apps-settings").href=a.settings; $("apps-settings").hidden=false} else $("apps-settings").hidden=true;
  if(!a.groups){$("apps").innerHTML=`<li class="mute">${esc(a.message)}</li>`; mark("s-apps", a.how==="claude"); return}
  $("apps").innerHTML=a.groups.map(g=>`<li><span class="${g.apps.length?'ok':'warn'}">${g.apps.length?'✓':'○'}</span><span><b>${esc(g.label)}</b>: ${g.apps.length?esc(g.apps.join(", ")):'<span class="mute">nothing connected</span>'}</span></li>`).join("")
    + (a.other&&a.other.length?`<li class="small mute">Not used by Lotus: ${esc(a.other.join(", "))}</li>`:"");
  mark("s-apps", a.groups.some(g=>g.kind==="mail"&&g.apps.length));
}
async function signin(how){const r=await post("/api/signin",{how}); $("signin-msg").textContent=r.message; poll(3000,60)}
async function apikey(){const r=await post("/api/apikey",{key:$("keyval").value}); $("signin-msg").textContent=r.message; $("keyval").value=""; refresh()}
async function pair(){const r=await post("/api/pair"); if(r.error){$("id-msg").textContent=r.error} refresh(); poll(2500,250)}
async function syncnow(){const r=await post("/api/sync"); $("voice-msg").textContent=r.message; refresh()}
async function diag(){if(!confirm("Send support a check of this Mac and its recent logs? What people said and your keys are taken out first.")) return;
  const r=await post("/api/diagnostics"); $("diag-msg").textContent = r.code ? "Sent. Your code: "+r.code : (r.error||"Couldn't send"); if(r.url) window.open(r.url,"_blank")}
let timer=null; function poll(ms,n){clearInterval(timer); let i=0; timer=setInterval(async()=>{await refresh(); if(++i>=n) clearInterval(timer); if(last&&last.signin.ok&&i===1) apps(true)},ms)}
document.addEventListener("visibilitychange",()=>{if(!document.hidden){refresh();apps(visited);visited=false}});   // back from ChatGPT's settings: ask ChatGPT afresh
refresh().then(()=>apps(false)); setInterval(refresh,15000);
</script></body></html>"""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run", "sync"])
    a = ap.parse_args(argv)
    if a.cmd == "sync": print(json.dumps(sync(), indent=1))
    else: Service().run()


if __name__ == "__main__":
    main()
