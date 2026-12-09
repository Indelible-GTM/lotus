"""Lotus's machine agent: does, on this machine, the few things the portal asks for that must happen here.

    LOTUS_PORTAL=https://portal.example.com LOTUS_COMPANY=acme LOTUS_PROXY_KEY=jpx_... python3 machine/agent.py

Today that is one thing: Claude Code's sign-in for a person, so Lotus can start Claude Code cloud sessions on their own
account (machine/cloud_session.py). The person clicks "Sign in" on their portal page; the portal queues a job; this agent
runs `claude auth login --claudeai` in that person's own profile (CLAUDE_CONFIG_DIR=<profiles>/<person>) under a
pseudo-terminal and hands back Anthropic's sign-in link. The person approves on Anthropic's own page and pastes the code
Anthropic shows them; the portal queues it and this agent types it into Claude Code. The sign-in is stored by Claude Code
in that profile on this machine: never in the portal, never by us. The code itself is single-use and expires in minutes.

The agent always calls out to the portal (long-polling /machine/<company>/jobs with the machine's key), so nothing has
to reach into the machine.
"""
from __future__ import annotations

import json, os, pty, re, select, signal, subprocess, sys, time, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cloud_session import ANSI, DOT, profile, ready, stop  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import team  # noqa: E402

PORTAL = team.PORTAL   # LOTUS_PORTAL, or team.json's portal
COMPANY, KEY = os.environ.get("LOTUS_COMPANY", ""), os.environ.get("LOTUS_PROXY_KEY", "")
LOGIN_URL = re.compile(r"https://claude\.(?:com|ai)/[^\s\x07\x1b]*oauth/authorize\?[^\s\x07\x1b]+")
SIGNIN_TTL_S = 900
SYNC_S = 300           # how often the company's config and files are fetched again
HOME = os.environ.get("LOTUS_HOME", DOT)
COMPANY_DIR = os.path.join(HOME, "company")
signins: dict[str, dict] = {}   # person -> {"pid", "fd", "at"}: Claude Code waiting at "Paste code here"


def call(method, path, body=None, timeout=40):
    req = urllib.request.Request(f"{PORTAL}{path}", method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def read(fd, seconds, until=None):
    out, t0 = b"", time.time()
    while time.time() - t0 < seconds:
        r, _, _ = select.select([fd], [], [], 0.3)
        if r:
            try: chunk = os.read(fd, 65536)
            except OSError: break
            if not chunk: break
            out += chunk
            if until and until(ANSI.sub(b"", out).decode(errors="replace")): break
    return ANSI.sub(b"", out).decode(errors="replace")


def env_for(person):
    prof = profile(person)
    os.makedirs(prof, mode=0o700, exist_ok=True)
    env = {**os.environ, "CLAUDE_CONFIG_DIR": prof, "BROWSER": "/usr/bin/false"}
    for k in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"): env.pop(k, None)   # their sign-in only
    return env


def _atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "wb") as f: f.write(data)
    os.replace(tmp, path)


def sync():
    """Fetches the company's config and step-4 files from the portal into $LOTUS_HOME/company/: config.json (people,
    each person's tools through the proxy, company-wide tools, how Lotus reaches Claude), CLAUDE.md, whisper-words.txt
    and spk/voiceprints-v1.npz (refresh.py takes it from there). Only what changed is downloaded; .changed is touched when anything did. Returns what changed."""
    req = urllib.request.Request(f"{PORTAL}/machine/{COMPANY}/config", headers={"Authorization": f"Bearer {KEY}"})
    with urllib.request.urlopen(req, timeout=40) as r:
        raw = r.read()
    cfg = json.loads(raw)
    changed = []
    path = os.path.join(COMPANY_DIR, "config.json")
    old = open(path, "rb").read() if os.path.exists(path) else None
    body = json.dumps({k: v for k, v in cfg.items() if k != "files"}, indent=1, sort_keys=True).encode()
    if body != old: _atomic(path, body); changed.append("config.json")
    stamps_path = os.path.join(COMPANY_DIR, ".stamps.json")
    try:
        stamps = json.load(open(stamps_path)) if os.path.exists(stamps_path) else {}
    except ValueError:
        stamps = {}   # a damaged record: fetch everything again
    for name, f in (cfg.get("files") or {}).items():   # the portal says which files and where they go
        rel = os.path.normpath(f.get("path") or "")
        if rel.startswith("..") or os.path.isabs(rel): continue
        dest = os.path.join(COMPANY_DIR, rel)
        if not f.get("stamp"):   # gone from the portal: gone here too, so a removed file stops being used
            if os.path.exists(dest): os.remove(dest); changed.append(name)
            stamps.pop(name, None); continue
        if stamps.get(name) == f["stamp"] and os.path.exists(dest): continue
        req = urllib.request.Request(f"{PORTAL}/machine/{COMPANY}/files/{name}", headers={"Authorization": f"Bearer {KEY}"})
        with urllib.request.urlopen(req, timeout=120) as r:
            _atomic(dest, r.read())
        stamps[name] = f["stamp"]; changed.append(name)
    if changed:
        _atomic(stamps_path, json.dumps(stamps).encode())
        _atomic(os.path.join(COMPANY_DIR, ".changed"), str(time.time()).encode())
    return changed


def login_start(person):
    """Starts Claude Code's sign-in for the person; returns Anthropic's sign-in link."""
    old = signins.pop(person, None)
    if old: stop(old["pid"])
    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe("claude", ["claude", "auth", "login", "--claudeai"], env_for(person))
    text = read(fd, 30, until=lambda t: "paste code" in t.lower() and LOGIN_URL.search(t))
    m = LOGIN_URL.search(text)
    if not m:
        stop(pid)
        raise RuntimeError("Claude Code didn't show a sign-in link: " + " ".join(text.split())[-200:])
    signins[person] = {"pid": pid, "fd": fd, "at": time.time()}
    return m.group(0)


def login_code(person, code):
    """Types the code from Anthropic's page into the waiting sign-in; returns the account it signed in as."""
    s = signins.pop(person, None)
    if not s: raise RuntimeError("that sign-in timed out on Lotus's machine: start again")
    os.write(s["fd"], code.strip().encode() + b"\r")
    text = read(s["fd"], 60)
    stop(s["pid"])
    r = subprocess.run(["claude", "auth", "status"], env=env_for(person), capture_output=True, text=True, timeout=30)
    try:
        st = json.loads(r.stdout)
    except ValueError:
        st = {}
    if not st.get("loggedIn") or st.get("authMethod") != "claude.ai":
        raise RuntimeError("the sign-in didn't complete: " + (" ".join(text.split())[-200:] or r.stderr.strip()[-200:]))
    ready(profile(person))   # first-run setup done once, now, so starts never stop at the theme picker
    return st.get("email") or st.get("account", {}).get("email") or "your Claude account"


def logout(person):
    """Signs the person out of Claude Code on this machine and removes their profile."""
    import shutil
    subprocess.run(["claude", "auth", "logout"], env=env_for(person), capture_output=True, timeout=30)
    shutil.rmtree(profile(person), ignore_errors=True)
    return {}


def handle(job):
    kind, person = job.get("kind"), job.get("person", "")
    if kind == "claude-login": return {"url": login_start(person)}
    if kind == "claude-code": return {"email": login_code(person, job.get("code", ""))}
    if kind == "claude-logout": return logout(person)
    if kind == "sync": return {"changed": sync()}   # the portal asks when something it serves changed
    raise RuntimeError(f"unknown job {kind}")


def main():
    if not (COMPANY and KEY): sys.exit("set LOTUS_COMPANY and LOTUS_PROXY_KEY")
    print(f"machine agent for {COMPANY} -> {PORTAL}, company files in {COMPANY_DIR}", flush=True)
    synced = 0
    while True:
        if time.time() - synced > SYNC_S:
            try:
                ch = sync(); synced = time.time()
                if ch: print(f"synced: {', '.join(ch)}", flush=True)
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
                print(f"sync failed: {e}", flush=True); synced = time.time() - SYNC_S + 15   # retry in 15 s
        for p, s in list(signins.items()):   # abandoned sign-ins
            if time.time() - s["at"] > SIGNIN_TTL_S: stop(s["pid"]); signins.pop(p, None)
        try:
            jobs = call("GET", f"/machine/{COMPANY}/jobs?wait=20").get("jobs", [])
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            print(f"portal unreachable: {e}", flush=True); time.sleep(5); continue
        for job in jobs:
            try:
                result = {"ok": True, **handle(job)}
            except Exception as e:   # every failure goes back to the person's page, in words
                result = {"ok": False, "error": str(e)[:300]}
            try:
                call("POST", f"/machine/{COMPANY}/result/{job['id']}", result)
            except (urllib.error.URLError, TimeoutError) as e:
                print(f"couldn't report job {job.get('id')}: {e}", flush=True)


if __name__ == "__main__":
    main()
