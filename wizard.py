"""Lotus setup: the onboarding wizard, the doctor, and the speech models. install.sh runs `models` then `init`.

    python3 wizard.py init       # keys, audio mode, the team's folder, voiceprints, then start it and open the dashboard
    python3 wizard.py doctor     # what's missing or broken, in plain words (--offline skips checking keys online)
    python3 wizard.py models     # download the speech models into spk/models, checked by SHA-256
    python3 wizard.py start      # (re)start it: launchd on a Mac, a systemd user service on Linux

Standard library only, so the doctor still runs when the venv is half-installed (any python3 will do).

What it writes (all git-ignored):
- lotus.env: every setting and key, KEY=value (.env.example documents them). launchd/lotus.sh reads it.
- data/team.json: the team (team.py reads it through LOTUS_TEAM): the company's name, its people, the folder.
- data/workspace/: the team's folder, Lotus's working directory (LOTUS_KB): CLAUDE.md (what Lotus knows about the team,
  yours to edit), people.json and recordings/ (onboard.py). data/transcripts/: the conversations, as Markdown.
- spk/voiceprints.npz (voiceprints.py) and spk/models/ (the speech models).
"""
import argparse, contextlib, functools, getpass, hashlib, json, os, platform, re, secrets, shlex, shutil, socket, subprocess, sys, tempfile, time
import urllib.error, urllib.request
import codex_worker   # standard library only, like this file
import keys           # link-safe reads and writes in the workspace (hosted: a worker user can write it)

# A launchd job installed before the rename (Dec 2026) passes its settings as JARVIS_*: each is read as its LOTUS_* name
for _k, _v in list(os.environ.items()):
    if _k.startswith("JARVIS_"): os.environ.setdefault("LOTUS_" + _k[7:], _v)

HERE = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(HERE, "lotus.env")
EXAMPLE = os.path.join(HERE, ".env.example")
VENV_PY = os.path.join(HERE, ".venv", "bin", "python")
MODELS_DIR = os.path.join(HERE, "spk", "models")
BOARD_PORT = 7860
DASHBOARD_PORT = 7861
SETUP_PORT = 7862      # service.py's setup page (relay_bridge.py takes 7863 for the room's tasks)
APPLE = sys.platform == "darwin" and platform.machine() == "arm64"
MAC, LINUX = sys.platform == "darwin", sys.platform.startswith("linux")
LAUNCHD_PREFIX = "com.lotus"   # launchd job names: <prefix>.lotus, ... (LOTUS_LAUNCHD_PREFIX overrides it)

# The speech models (not in git), the same files and checksums as machine/Dockerfile. Hugging Face files are pinned to a
# revision: the repo's main replaced the CAM++ model on 2026-11-19 and its checksum stopped matching.
HF = "https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/0743f301363dec56491a490f6d6cbc9d67f9a3bf/"
MODELS = [
    ("silero_vad.onnx", "https://github.com/snakers4/silero-vad/raw/v5.1.2/src/silero_vad/data/silero_vad.onnx",
     "2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f"),
    ("wespeaker_en_voxceleb_resnet34_LM.onnx", HF + "wespeaker_en_voxceleb_resnet34_LM.onnx",
     "e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012"),
    ("wespeaker_en_voxceleb_CAM++_LM.onnx", HF + "wespeaker_en_voxceleb_CAM%2B%2B_LM.onnx",
     "e197af7e9d473030cf486b3124149a19bf37014d0e4485e4c70c483b0ec10cb2"),
]


# ---------------------------------------------------------------- keys

class Key:
    def __init__(self, name, label, unlocks, where, check=None, required=False, secret=True, advanced=False):
        self.name, self.label, self.unlocks, self.where = name, label, unlocks, where
        self.check, self.required, self.secret, self.advanced = check, required, secret, advanced


def _http(url, headers=None, data=None, method=None, opener=None, timeout=10, raw=False):
    """(status, body) for a request; status 0 and the error when the network itself failed. raw: the body as bytes."""
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    body = (lambda b: b) if raw else (lambda b: b.decode("utf-8", "replace"))
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
            return r.status, body(r.read())
    except urllib.error.HTTPError as e:
        return e.code, body(e.read() if e.fp else b"")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return 0, body(str(getattr(e, "reason", e)).encode())


def _verdict(status, body, ok=lambda s, b: s == 200):
    """(True, msg) the key works, (False, msg) it was refused, (None, msg) couldn't tell (offline, the service down)."""
    if status == 0: return None, f"couldn't reach the service ({body[:80]})"
    if ok(status, body): return True, "works"
    if status in (401, 403): return False, "refused: check you copied the whole key"
    if status == 429: return True, "works (rate-limited right now)"
    return None, f"unexpected answer (HTTP {status})"


def check_anthropic(v, env, opener=None):
    return _verdict(*_http("https://api.anthropic.com/v1/models?limit=1", {"x-api-key": v, "anthropic-version": "2023-06-01"}, opener=opener))


def check_setup_token(v, env, opener=None):
    """A Claude setup token (`claude setup-token`, sk-ant-oat01-...) is an OAuth token: the API takes it as a Bearer."""
    if not v.startswith("sk-ant-oat"): return False, "that isn't a setup token (they start sk-ant-oat): run `claude setup-token` and paste what it prints"
    return _verdict(*_http("https://api.anthropic.com/v1/models?limit=1", {"Authorization": "Bearer " + v, "anthropic-version": "2023-06-01",
                                                                           "anthropic-beta": "oauth-2025-04-20"}, opener=opener))


def check_groq(v, env, opener=None):
    return _verdict(*_http("https://api.groq.com/openai/v1/models", {"Authorization": "Bearer " + v}, opener=opener))


def check_typesafe(v, env, opener=None):
    return _verdict(*_http("https://api.typesafe.ai/v1/models", {"Authorization": "Bearer " + v}, opener=opener))


def check_fireflies(v, env, opener=None):
    s, b = _http("https://api.fireflies.ai/graphql", {"Authorization": "Bearer " + v, "Content-Type": "application/json"},
                 data=json.dumps({"query": "{ user { email } }"}).encode(), opener=opener)
    # GraphQL: a bad key comes back as a 200 or a 500 with errors in the body (2026-12-01: 500, code auth_failed)
    if '"errors"' in b:
        return (False, "refused: check you copied the whole key") if "auth" in b.lower() else (None, f"unexpected answer (HTTP {s})")
    return _verdict(s, b)


def check_recall(v, env, opener=None):
    region = env.get("RECALL_REGION") or "us-west-2"
    return _verdict(*_http(f"https://{region}.recall.ai/api/v1/bot/?page_size=1", {"Authorization": "Token " + v}, opener=opener))


def check_slack(v, env, opener=None):
    s, b = _http("https://slack.com/api/auth.test", {"Authorization": "Bearer " + v}, data=b"", method="POST", opener=opener)
    if s == 200:
        try: return (True, "works") if json.loads(b).get("ok") else (False, "refused: " + json.loads(b).get("error", "?"))
        except ValueError: pass
    return _verdict(s, b)


def check_supabase(v, env, opener=None):
    url = (env.get("TRANSCRIPTS_SUPABASE_URL") or "").rstrip("/")
    if not url: return None, "needs TRANSCRIPTS_SUPABASE_URL too"
    return _verdict(*_http(url + "/rest/v1/", {"apikey": v, "Authorization": "Bearer " + v}, opener=opener))


KEYS = [
    Key("CLAUDE_CODE_OAUTH_TOKEN", "Claude setup token", "Lotus's brain (Claude's own `claude` program), on your Claude "
        "subscription: a long-lived token for this machine that `claude setup-token` prints (needs a Pro or Max plan). Claude "
        "Code's normal login is better: it brings your claude.ai connectors.",
        "run `claude setup-token` in a terminal, sign in, copy the token it prints", check_setup_token),
    Key("ANTHROPIC_API_KEY", "Anthropic API key", "Lotus's brain (Claude), billed to an API account: the alternative if you "
        "don't have a Claude subscription.", "https://console.anthropic.com/settings/keys", check_anthropic),
    Key("GROQ_API_KEY", "Groq API key", "fast speech-to-text in Groq's cloud (free plan works). Required off Apple silicon; "
        "on an Apple-silicon Mac Whisper runs locally without it.", "https://console.groq.com/keys", check_groq),
    Key("TYPESAFE_API_KEY", "TypeSafe API key", "the cheap gate (Jev) that decides which lines are worth waking Claude for. "
        "Without it every line goes to Claude: it works, it just costs more.", "https://typesafe.ai", check_typesafe),
    Key("FIREFLIES_API_KEY", "Fireflies API key", "voiceprints from your past meetings, and knowing when you're on a call.",
        "https://app.fireflies.ai/integrations/custom/fireflies", check_fireflies),
    Key("RECALL_API_KEY", "Recall.ai API key", "Lotus joining your video calls.", "https://www.recall.ai", check_recall, advanced=True),
    Key("RECALL_WEBHOOK_VERIFICATION_SECRET", "Recall.ai webhook secret", "checks Recall's webhooks are really from Recall.",
        "Recall dashboard > Webhooks", advanced=True),
    Key("RECALL_REGION", "Recall.ai region", "where your Recall workspace lives (default us-west-2).", "Recall dashboard",
        secret=False, advanced=True),
    Key("PUBLIC_API_BASE_URL", "Public URL of this Lotus", "where Recall sends webhooks (https://...).", "your tunnel or host",
        secret=False, advanced=True),
    Key("SLACK_BOT_TOKEN", "Slack bot token (xoxb-...)", "Lotus posting alerts to Slack.", "https://api.slack.com/apps",
        check_slack, advanced=True),
    Key("LOTUS_ALERT_CHANNEL", "Slack channel ID for alerts", "where those alerts go (C0...).", "Slack > channel details",
        secret=False, advanced=True),
    Key("TRANSCRIPTS_SUPABASE_URL", "Supabase URL", "keeping transcripts in Supabase instead of Markdown files.",
        "Supabase > Project settings > API", secret=False, advanced=True),
    Key("TRANSCRIPTS_SUPABASE_KEY", "Supabase service key", "(with the URL above).", "Supabase > Project settings > API",
        check_supabase, advanced=True),
    Key("R2_ACCESS_KEY_ID", "Cloudflare R2 access key", "keeping recordings in R2, only with LOTUS_KEEP_AUDIO=1 (Lotus keeps no room audio otherwise).",
        "Cloudflare > R2 > API tokens", advanced=True),
    Key("R2_SECRET_ACCESS_KEY", "Cloudflare R2 secret", "(with the access key).", "Cloudflare > R2 > API tokens", advanced=True),
    Key("R2_BUCKET", "R2 bucket name", "(with the access key).", "Cloudflare > R2", secret=False, advanced=True),
    Key("CLOUDFLARE_ACCOUNT_ID", "Cloudflare account ID", "(with the access key).", "Cloudflare dashboard", secret=False, advanced=True),
]
KEY = {k.name: k for k in KEYS}


# ---------------------------------------------------------------- lotus.env

def _read(path):
    with open(path) as f: return f.read()


def _write(path, text):
    with open(path, "w") as f: f.write(text)


def migrate_env(folder=HERE):
    """jarvis.env (its name before the rename, Dec 2026) becomes lotus.env, by launchd/migrate-env.sh as the launchers
    do. Only stats when there's nothing to move. Returns whether lotus.env is there now."""
    old, new = os.path.join(folder, "jarvis.env"), os.path.join(folder, "lotus.env")
    if not os.path.isfile(old) or os.path.islink(old) or os.path.lexists(new): return os.path.lexists(new)
    try: r = subprocess.run(["sh", os.path.join(HERE, "launchd", "migrate-env.sh"), folder], stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e: r = None; err = str(e)
    else: err = r.stderr.strip()
    if r is None or r.returncode: print(f"couldn't move jarvis.env to lotus.env ({err[:200]}): reading what's there", file=sys.stderr)
    return os.path.lexists(new)


def read_env(path=None):
    if path is None and not migrate_env(HERE) and os.path.isfile(os.path.join(HERE, "jarvis.env")):
        path = os.path.join(HERE, "jarvis.env")   # couldn't be moved: still read, its JARVIS_ keys as LOTUS_ below
    out, path = {}, path or ENV
    try:
        for line in _read(path).splitlines():
            m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
            if m:
                v = m.group(2).strip()
                if v[:1] in ("'", '"'):   # as bash reads it (write_env quotes with '...' and '\'' for a quote)
                    try: v = "".join(shlex.split(v))
                    except ValueError: v = v.strip("'\"")
                out[re.sub(r"^JARVIS_", "LOTUS_", m.group(1))] = v
    except FileNotFoundError: pass
    return out


def _quote(v):
    return v if re.fullmatch(r"[A-Za-z0-9_./:@+,=-]*", v) else "'" + v.replace("'", "'\\''") + "'"


def write_env(values, path=None):
    """Sets each KEY=value in the file, in place where the key already is (comments and order kept), new keys at the end.
    A value of None removes the key. Running it twice with the same values changes nothing. Mode 600: it holds keys.
    A lotus.env that is a symlink stays one (a hosted Lotus keeps the file on its volume): the write goes to its target."""
    path = os.path.realpath(path or ENV)
    lines = _read(path).splitlines() if os.path.exists(path) else [
        "# Lotus settings and keys, written by `python3 wizard.py init`. .env.example says what each one does.", ""]
    left, out = dict(values), []
    for line in lines:
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=", line)
        if m and m.group(1) in left:
            v = left.pop(m.group(1))
            if v is not None: out.append(f"{m.group(1)}={_quote(str(v))}")
        else: out.append(line)
    out += [f"{k}={_quote(str(v))}" for k, v in left.items() if v is not None]
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f: f.write("\n".join(out) + "\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- models

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def models_status(d=None):
    """[(file, 'ok' | 'missing' | 'bad')]"""
    out, d = [], d or MODELS_DIR
    for name, _, want in MODELS:
        p = os.path.join(d, name)
        out.append((name, "missing" if not os.path.exists(p) else "ok" if sha256(p) == want else "bad"))
    return out


def ensure_models(d=None, opener=None, say=print):
    """Downloads each model that's missing or wrong; a download that doesn't match its checksum is deleted, not kept."""
    d = d or MODELS_DIR
    os.makedirs(d, exist_ok=True)
    for (name, url, want), (_, st) in zip(MODELS, models_status(d)):
        if st == "ok": continue
        say(f"  downloading {name}")
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f, (opener or urllib.request.urlopen)(url, timeout=120) as r: shutil.copyfileobj(r, f)
            os.chmod(tmp, 0o644)
            got = sha256(tmp)
            if got != want: raise RuntimeError(f"{name}: checksum {got[:12]}... isn't the expected {want[:12]}...; not installed")
            os.replace(tmp, os.path.join(d, name))
        finally:
            if os.path.exists(tmp): os.remove(tmp)
    return models_status(d)


# ---------------------------------------------------------------- Claude

@functools.lru_cache(maxsize=1)   # the venv's python, run only to find a path that doesn't change
def claude_cli():
    """The `claude` the Agent SDK runs (its bundled copy in the venv), else one on the PATH."""
    try:
        out = subprocess.run([VENV_PY, "-c", "import claude_agent_sdk, os; print(os.path.join(os.path.dirname("
                              "claude_agent_sdk.__file__), '_bundled', 'claude'))"], capture_output=True, text=True, timeout=30)
        if out.returncode == 0 and os.path.exists(out.stdout.strip()): return out.stdout.strip()
    except (OSError, subprocess.SubprocessError): pass
    return shutil.which("claude")


def claude_login(env=None):
    """How this machine's Claude Code is signed in ('claude.ai', 'console', ...), or None. Only reads its status: the
    wizard never asks for or stores a subscription token."""
    cli = claude_cli()
    if not cli: return None
    e = {k: v for k, v in (env or os.environ).items() if k not in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")}
    try:
        r = subprocess.run([cli, "auth", "status"], capture_output=True, text=True, timeout=30, env=e)
        st = json.loads(r.stdout)
        return (st.get("authMethod") or "yes") if st.get("loggedIn") else None
    except (OSError, ValueError, subprocess.SubprocessError): return None


TERMS_NOTE = ("Anthropic's terms are worth a read on running an always-on agent on a subscription; an API key is "
              "their recommended route for apps built on the Agent SDK (docs/install.md has the quotes).")


# ---------------------------------------------------------------- sign-in

SIGN_INS = [("codex", "ChatGPT, through Codex (recommended): your ChatGPT plan, and the apps you've connected in ChatGPT "
                      "(Gmail, Calendar, Drive, Slack...)"),
            ("claude", "Claude, through Claude Code's own login: your Claude plan, and the connectors you've added at claude.ai"),
            ("apikey", "An Anthropic API key: billed to an API account, no connectors")]
SIGN_IN_NAMES = {"codex": "codex-chatgpt", "claude": "claude-login", "apikey": "api-key", "token": "claude-login"}   # diagnostics.SIGNINS


def signin_of(env):
    """How this install signs in: codex, claude (Claude Code's own login), apikey, token (an older install's setup
    token), or None (not set up yet). LOTUS_SIGN_IN says so; an install from before it is read from what it has."""
    if env.get("LOTUS_SIGN_IN") in ("codex", "claude", "apikey", "token"): return env["LOTUS_SIGN_IN"]
    if env.get("LOTUS_BRAIN") == "codex": return "codex"
    if env.get("ANTHROPIC_API_KEY"): return "apikey"
    if env.get("CLAUDE_CODE_OAUTH_TOKEN"): return "token"
    return "claude" if env.get("LOTUS_TEAM") else None


def signin_values(how, env):
    """lotus.env's settings for a sign-in. Codex: the GPT brain and Codex workers on the install's own Codex home.
    Claude's login (or a setup token): the `claude` program as brain and workers (listener.brain()). An API key: the
    Agent SDK. A key in lotus.env wins over the login, so choosing the login clears it."""
    codex = {"LOTUS_BRAIN": "codex", "LOTUS_WORKERS": "codex", "LOTUS_CODEX_HOME": codex_home(env)}
    if how == "codex": return {**codex, "LOTUS_SIGN_IN": how}
    off = {**{k: None for k in codex}, "LOTUS_SIGN_IN": how}
    if how == "claude": return {**off, "ANTHROPIC_API_KEY": None, "CLAUDE_CODE_OAUTH_TOKEN": None}
    if how == "apikey": return {**off, "CLAUDE_CODE_OAUTH_TOKEN": None}
    return off


def codex_home(env):
    """The install's own Codex home, beside the code: one ChatGPT sign-in for the brain and the workers."""
    return env.get("LOTUS_CODEX_HOME") or os.path.join(HERE, "codex-home")


def codex_signed_in(home):
    """(True, how) when the install's Codex home has a sign-in."""
    return codex_worker.login_status(home)


def site():
    """The managed Lotus website (Lotus ID, voice recording, the room page): LOTUS_SITE_URL, else lotus-site.txt beside the
    code (scripts/release.sh puts it in the website's tarball), else None: this copy isn't connected to a Lotus ID."""
    v = os.environ.get("LOTUS_SITE_URL") or read_env().get("LOTUS_SITE_URL")
    if not v:
        try:
            with open(os.path.join(HERE, "lotus-site.txt")) as f: v = f.read().strip()
        except OSError: v = ""
    return v.rstrip("/") or None


def board_port(env):
    """Where a Wi-Fi board (or the relay bridge, for a room page) connects: LOTUS_BOARD_PORT, else 7860."""
    return int(env.get("LOTUS_BOARD_PORT") or BOARD_PORT)


def setup_port(env):
    return int(env.get("LOTUS_SETUP_PORT") or SETUP_PORT)


# ---------------------------------------------------------------- the team

DATA = os.path.join(HERE, "data")


def team_file(env):
    return os.path.expanduser(env.get("LOTUS_TEAM") or os.path.join(DATA, "team.json"))


def load_team(env):
    try: return json.loads(_read(team_file(env)))
    except (OSError, ValueError): return {}


def workspace(env, team=None):
    """The folder Lotus works in: LOTUS_KB, else team.json's folder, else data/workspace."""
    return os.path.expanduser(env.get("LOTUS_KB") or (team if team is not None else load_team(env)).get("folder") or os.path.join(DATA, "workspace"))


def write_team(env, company, people):
    """team.json (team.py's format: company, people, folder, ...) at team_file(env), the workspace folder with onboard.py's
    people.json and a starter CLAUDE.md (never overwritten). Safe to run again: everyone keeps what they had, new people
    are added. people: [{"name", "role"?, "email"?}]; roles go to CLAUDE.md and people.json, which team.py doesn't read."""
    t = load_team(env)
    folder = workspace(env, t)
    t.update({"company": company, "folder": folder})
    t.setdefault("folder_name", f"{company}'s folder")
    have = {p["name"].lower(): p for p in t.get("people") or [] if isinstance(p, dict) and p.get("name")}
    for p in people:
        q = have.setdefault(p["name"].lower(), {"name": p["name"], "partner": True})
        if p.get("email"): q["email"] = p["email"]
    t["people"] = list(have.values())
    if t["people"]: t.setdefault("admin", t["people"][0]["name"])
    os.makedirs(os.path.dirname(team_file(env)), exist_ok=True); os.makedirs(folder, exist_ok=True)
    _write(team_file(env), json.dumps(t, indent=1))
    pp = os.path.join(folder, "people.json")
    try: old = {p["name"].lower(): p for p in json.loads(keys.read_text(pp))}   # the workspace: never through a worker's link
    except OSError: old = {}   # none yet, or a link a worker left there
    for p in t["people"] + list(people):
        old.setdefault(p["name"].lower(), {"name": p["name"]}).update({k: v for k, v in p.items() if k in ("email", "role", "full_name") and v})
    keys.write_text(pp, json.dumps(list(old.values()), indent=1))
    roles = {p["name"].lower(): p.get("role") for p in old.values()}
    md = os.path.join(folder, "CLAUDE.md")
    if not os.path.exists(md):
        lines = [f"# {company}", "", "Lotus works in this folder. This file is what it knows about the team before it hears a word:",
                 "edit it freely (what you do, for whom, your customers, projects and jargon).", "", "## People", ""]
        lines += [f"- {p['name']}" + (f": {roles[p['name'].lower()]}" if roles.get(p["name"].lower()) else "") for p in t["people"]]
        lines += ["", "## What we do", "", "(fill in)", "", "## Vocabulary", "", "(names, products and acronyms Lotus should know)", ""]
        keys.write_text(md, "\n".join(lines))
    return t


def name_owner(name):
    """A hosted machine is made as its person signs up, often before they've typed their name, and cloud/setup.py then calls them
    "Me". Once there's a name, its first word takes that placeholder's place in team.json and the workspace's people.json and
    CLAUDE.md, and only there: whatever anyone changed since stays. Whether team.json changed."""
    name = ((name or "").split() or [""])[0]
    path = team_file(read_env())
    t = load_team({"LOTUS_TEAM": path})
    if not name or not t: return False
    def people(ps):
        """The same list with "Me" as them, once, if they're on it already."""
        me = next((p for p in ps if isinstance(p, dict) and p.get("name") == "Me"), None)
        if not me: return ps
        they = next((p for p in ps if isinstance(p, dict) and str(p.get("name")).lower() == name.lower()), {})
        return [{**me, **they, "name": they.get("name") or name} if p is me else p for p in ps if p is not they]
    new = {**t, **{k: name_ for k, was, name_ in (("company", "Me's Lotus", f"{name}'s Lotus"), ("admin", "Me", name),
                                                  ("folder_name", "Me's Lotus's folder", f"{name}'s Lotus's folder")) if t.get(k) == was}}
    if isinstance(t.get("people"), list): new["people"] = people(t["people"])
    folder = workspace(read_env(), t)
    with contextlib.suppress(OSError, ValueError):   # the workspace: never through a worker's link. Each time: it may not have been readable the last
        old = json.loads(keys.read_text(p := os.path.join(folder, "people.json")))
        if isinstance(old, list) and (now := people(old)) != old: keys.write_text(p, json.dumps(now, indent=1))
    if new == t: return False
    with contextlib.suppress(OSError, UnicodeDecodeError):
        old = keys.read_text(p := os.path.join(folder, "CLAUDE.md"))
        now = re.sub(r"\A# Me's Lotus$", lambda m: f"# {name}'s Lotus", old, flags=re.M)
        now = re.sub(r"^- Me(?=:|$)", lambda m: f"- {name}", now, count=1, flags=re.M)
        if now != old and "\ufffd" not in old: keys.write_text(p, now)   # (a byte that isn't text would be lost)
    _write(path + ".tmp", json.dumps(new, indent=1)); os.replace(path + ".tmp", path)   # last: if this stopped before it, the next try does it all
    return True


def voiceprints_path():
    """speaker.VOICEPRINTS, without importing speaker (it needs onnxruntime)."""
    spk = os.path.join(os.environ["LOTUS_HOME"], "company", "spk") if os.environ.get("LOTUS_HOME") else os.path.join(HERE, "spk")
    return os.path.join(spk, "voiceprints.npz")


def voiceprint_people(data):
    """[(name, Lotus ID person id or "")] for the people who have voiceprints in a voiceprints.npz (its bytes or its
    path): names with at least one row; person_ids is there when Lotus ID wrote the file. None when it can't be read
    (no numpy: this file runs without the venv). Every array is read, pickles refused: an object array anywhere fails
    here, not in speaker.py (which loads the file with allow_pickle=True)."""
    try:
        import io, numpy as np
        with np.load(io.BytesIO(data) if isinstance(data, bytes) else data, allow_pickle=False) as d:
            a = {k: d[k] for k in d.files}
        names, who = [str(n) for n in a["names"]], a["who"]
        ids = [str(p) for p in a["person_ids"]] if "person_ids" in a else [""] * len(names)
        return [(n, p) for i, (n, p) in enumerate(zip(names, ids)) if (who == i).any()]
    except Exception: return None


def voiceprint_names(data):
    people = voiceprint_people(data)
    return None if people is None else [n for n, _ in people]


# ---------------------------------------------------------------- prompts

class Asker:
    """input() with defaults; `answers` (tests, --yes) replaces the keyboard."""
    def __init__(self, answers=None, yes=False):
        self.answers, self.yes = answers, yes

    def __call__(self, q, default="", secret=False):
        if self.answers is not None:
            v = self.answers.pop(0) if self.answers else ""
        elif self.yes: v = ""
        else:
            shown = f"{q} [{default}] " if default and not secret else f"{q} "
            v = (getpass.getpass(shown) if secret else input(shown)).strip()
        return v or default

    def yn(self, q, default=True):
        v = self(q + (" [Y/n]" if default else " [y/N]"), "y" if default else "n").lower()
        return v.startswith("y")

    def choose(self, q, options, default):
        """options: [(value, label)]; answers by number or value."""
        for i, (v, label) in enumerate(options, 1): print(f"   {i}. {label}")
        while True:
            a = self(q, str(next(i for i, (v, _) in enumerate(options, 1) if v == default)))
            if a.isdigit() and 1 <= int(a) <= len(options): return options[int(a) - 1][0]
            if a in [v for v, _ in options]: return a
            if self.answers is not None or self.yes: return default
            print("   pick a number from the list")


def ask_key(ask, k, env, online=True):
    """Asks for one key, checking it with a cheap call. Enter keeps what's already set (or skips an optional key)."""
    have = env.get(k.name, "")
    print(f"\n{k.label}{' (required)' if k.required else ' (optional)'}: {k.unlocks}\n   get one: {k.where}")
    while True:
        v = ask(f"   {k.name}" + (" (Enter keeps the one you have)" if have else " (Enter to skip)" if not k.required else ""),
                "", secret=k.secret)
        if not v: return have or None
        if not (k.check and online): return v
        ok, msg = k.check(v, {**env, k.name: v})
        print(f"   {'✓' if ok else '✗' if ok is False else '?'} {msg}")
        if ok is not False: return v
        if not ask.yn("   try another?", True): return v if ask.yn("   keep this one anyway?", False) else (have or None)


def mac_first_name():
    """The first word of this computer account's full name ("Ana" for "Ana Lima"), for --yes with no --people."""
    try:
        import pwd
        full = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
    except (ImportError, KeyError): full = ""
    n = full or os.environ.get("USER", "")
    first = n.split()[0] if n.strip() else ""
    return first[:1].upper() + first[1:] if first else ""


def board_on_usb():
    """True if the ReSpeaker shows up as a sound card (needs the venv's sounddevice), None if we can't tell."""
    try:
        r = subprocess.run([VENV_PY, "-c", "import sounddevice as s; print(any('reSpeaker' in d['name'] for d in s.query_devices()))"],
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip() == "True" if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError): return None


def audio_options():
    opts = []
    if MAC: opts.append(("mac", "This Mac's own mic and speakers (try it out: no board needed)"))
    opts += [("usb", "ReSpeaker board plugged in by USB (always-on box)"),
             ("wifi", "ReSpeaker board on Wi-Fi (it connects to this machine or your cloud Lotus)")]
    return opts


# ---------------------------------------------------------------- init

def init(a, ask=None, online=True):
    ask = ask or Asker(yes=a.yes)
    env = read_env()
    print("\nLotus setup. Enter accepts the [default]. You can run this again any time: it keeps what you've set.\n")

    # 1. Sign-in: ChatGPT through Codex (the default), else Claude Code's own login, else an Anthropic API key
    print("Step 1 of 5: sign-in, Lotus's brain.")
    cur = signin_of(env)
    how = getattr(a, "sign_in", None) or os.environ.get("LOTUS_SIGN_IN") or cur
    interactive = not a.yes and ask.answers is None and sys.stdin.isatty()
    if not how:
        how = "codex" if a.yes else ask.choose("   which?", SIGN_INS, "codex")
    vals = signin_values(how, env)
    if how == "codex":
        home = vals["LOTUS_CODEX_HOME"]; os.makedirs(home, exist_ok=True)
        ok, msg = codex_signed_in(home)
        if ok: print(f"   ✓ ChatGPT: {msg}")
        elif not codex_worker.codex_bin(): print("   ! Codex isn't installed yet: ./install.sh installs it, then sign in on the setup page.")
        elif interactive and ask.yn("   Sign in with ChatGPT now (it opens your browser)?", True):
            subprocess.run([codex_worker.codex_bin(), "login"], env={**os.environ, "CODEX_HOME": home})
            print("   " + ("✓ signed in" if codex_signed_in(home)[0] else "! not signed in yet: the setup page can do it later"))
        else: print(f"   → a step for you, not an agent: sign in with ChatGPT on the setup page (http://localhost:{setup_port(env)}/setup)")
    elif how == "claude":
        login = claude_login()
        if login: print(f"   ✓ Claude Code is signed in ({login}); Lotus uses that login and its claude.ai connectors.")
        elif interactive and (cli := claude_cli()) and ask.yn("   Sign in to Claude now (it opens your browser)?", True):
            subprocess.run([cli, "auth", "login"])
        else: print("   → a step for you, not an agent: sign in to Claude on the setup page, or run `claude auth login` yourself.")
        print("   " + TERMS_NOTE)
    elif how == "apikey":
        key = ask_key(ask, KEY["ANTHROPIC_API_KEY"], env, online)
        if key: vals["ANTHROPIC_API_KEY"] = key
        else: print("   ! No API key yet: add ANTHROPIC_API_KEY to lotus.env, or run this again.")
    else: print("   Keeping the Claude setup token already in lotus.env.")

    # 2. Speech-to-text and the optional keys
    print("\nStep 2 of 5: optional services. Each makes Lotus better; none is needed to start.")
    if not APPLE: print("   (Not an Apple-silicon Mac, so speech-to-text needs Groq.)")
    for name in ("GROQ_API_KEY", "TYPESAFE_API_KEY", "FIREFLIES_API_KEY"):
        vals[name] = ask_key(ask, KEY[name], env, online)
    if ask.yn("\nSet up more integrations (Recall calls, Slack, Supabase, R2)?", False):
        for k in KEYS:
            if k.advanced: vals[k.name] = ask_key(ask, k, {**env, **{x: y for x, y in vals.items() if y}}, online)
    if vals.get("GROQ_API_KEY") or not APPLE: vals["LOTUS_WHISPER"] = "groq"
    else: vals["LOTUS_WHISPER"] = env.get("LOTUS_WHISPER") if env.get("LOTUS_WHISPER") != "groq" else None
    if not APPLE and not vals.get("GROQ_API_KEY"):
        print("   ! Without a Groq key Lotus can't turn speech into text on this machine. Add one later: python3 wizard.py init")
    both = vals.get("TRANSCRIPTS_SUPABASE_URL") or env.get("TRANSCRIPTS_SUPABASE_URL")
    vals["LOTUS_TRANSCRIPTS"] = None if both and (vals.get("TRANSCRIPTS_SUPABASE_KEY") or env.get("TRANSCRIPTS_SUPABASE_KEY")) else "files"

    # 3. Audio
    print("\nStep 3 of 5: how Lotus hears.")
    cur = {"wifi": "wifi", "mac": "mac", "usb": "usb"}.get(env.get("LOTUS_BOARD", ""))
    # Wi-Fi by default: a board on the network, or a room page on a phone or this Mac's browser through the relay
    # (relay_bridge.py); a board plugged in by USB if there is one; MacBook mode only when asked for.
    default = cur or ("usb" if board_on_usb() else "wifi")
    mode = a.audio or ask.choose("   which?", audio_options(), default)
    vals["LOTUS_BOARD"] = mode   # "usb" too, so a rerun keeps it (listen.py: anything but wifi or mac is the board on USB)
    if mode == "wifi":
        vals["LOTUS_BOARD_KEY"] = env.get("LOTUS_BOARD_KEY") or secrets.token_hex(16)
        # never printed: whoever (or whatever agent) runs this keeps its output; the key stays in lotus.env
        print(f"   The board connects to ws://<this machine>:{board_port(env)}/board?key=<LOTUS_BOARD_KEY in lotus.env>\n"
              "   (from outside your network, put port 7860 behind https, e.g. Tailscale Funnel; see docs/install.md)")
    if mode == "mac" and not listen_supports_mac():
        print("   ! This copy of Lotus can't use the Mac's mic yet (LOTUS_BOARD=mac isn't in listen.py). Update the code, "
              "or pick the board; `python3 wizard.py doctor` will keep reminding you.")

    # 4. The team
    print("\nStep 4 of 5: your team. Lotus works in a folder of its own and learns everyone's voice.")
    vals["LOTUS_HOME"] = None   # a portal machine's setting (partner.py); a self-hosted install has team.json instead
    vals["LOTUS_TEAM"] = team_file(env)
    t = load_team(vals)
    vals["LOTUS_KB"] = workspace(env, t)
    vals["LOTUS_TRANSCRIPTS_DIR"] = env.get("LOTUS_TRANSCRIPTS_DIR") or os.path.join(DATA, "transcripts")
    os.makedirs(vals["LOTUS_TRANSCRIPTS_DIR"], exist_ok=True)
    # with LOTUS_KEEP_AUDIO=1, archive.py keeps recordings this long (or until they're in R2): set, so it prunes this box at all
    vals["LOTUS_RECORDINGS_KEEP_H"] = env.get("LOTUS_RECORDINGS_KEEP_H") or "48"
    company = a.company or ask("   Team or company name:", t.get("company") or "My team")
    people = [dict(name=p["name"]) for p in t.get("people") or [] if isinstance(p, dict) and p.get("name")]
    if people: print("   People so far: " + ", ".join(p["name"] for p in people))
    names = a.people or ([] if people or not a.yes else [n for n in [mac_first_name()] if n])
    if not names and not a.yes:
        line = ask("   Add people (first names, comma-separated; Enter for none):" if people else
                   "   Who works here? First names, comma-separated (you first):", "")
        names = [n.strip() for n in line.split(",") if n.strip()]
    for n in names:
        role = "" if a.yes else ask(f"   {n}'s role (optional):", "")
        people.append({"name": n, "role": role})
    if not people: sys.exit("Lotus needs at least one person. Run python3 wizard.py init again.")
    t = write_team(vals, company, people)
    d = workspace(vals, t)
    vals["LOTUS_DASHBOARD_PORT"] = env.get("LOTUS_DASHBOARD_PORT") or (str(DASHBOARD_PORT) if port_free(DASHBOARD_PORT) else
                                                                        str(next(p for p in range(7871, 7900) if port_free(p))))
    if MAC: vals["LOTUS_LAUNCHD_PREFIX"] = env.get("LOTUS_LAUNCHD_PREFIX") or LAUNCHD_PREFIX
    write_env(vals)
    print(f"\n   Saved your settings in lotus.env, the team in {os.path.relpath(team_file(vals), HERE)}, and its folder in "
          f"{os.path.relpath(d, HERE)}/ (CLAUDE.md there is yours to edit).")

    # 5. Voices
    print("\nStep 5 of 5: voiceprints, so Lotus knows who's talking. Each person talks for 2-3 minutes, answering a few questions.\n"
          "   With Lotus ID (the setup page), each person records their voice on the Lotus website instead, and it syncs here.")
    env = read_env()
    run_env = {**os.environ, **{k: v for k, v in env.items() if v}}
    recorded = False
    if not os.path.exists(VENV_PY): print("   (no .venv yet: run ./install.sh first; skipping)")
    elif mode == "wifi": print("   The board belongs to Lotus while it runs: record each person on this computer's mic instead.")
    roles = {p["name"].lower(): p.get("role") or "" for p in people}
    for p in t["people"] if os.path.exists(VENV_PY) and not a.no_voices else []:
        have = os.path.exists(os.path.join(d, "recordings", re.sub(r"[^A-Za-z0-9_-]+", "_", p["name"]).strip("_") + ".wav"))
        if not ask.yn(f"   Record {p['name']}{' again' if have else ''} now?", not have and not a.yes): continue
        subprocess.run([VENV_PY, os.path.join(HERE, "onboard.py"), "record", d, "--name", p["name"],
                        "--full-name", p.get("full_name") or p["name"], "--role", roles.get(p["name"].lower(), ""),
                        "--email", p.get("email") or ""], env=run_env)
        recorded = True
    if recorded or (env.get("FIREFLIES_API_KEY") and not os.path.exists(voiceprints_path())):
        print("   Building voiceprints...")
        subprocess.run([VENV_PY, os.path.join(HERE, "voiceprints.py"), "build", d, "--out", voiceprints_path()]
                       + ([] if env.get("FIREFLIES_API_KEY") else ["--no-fireflies"]), env=run_env)

    if a.yes and not a.no_start:   # nothing to ask: start it, and leave the checking to `doctor --json` once it's up
        start(a); return
    print("\nChecking everything...")
    ok = doctor(argparse.Namespace(offline=True, quiet=True))
    if a.no_start: print("\nDone. Start it with: python3 wizard.py start"); return
    if not ok and not a.yes and not ask.yn("Something above needs fixing. Start Lotus anyway?", False):
        print("Fix it, then: python3 wizard.py start"); return
    start(a)


# ---------------------------------------------------------------- start

def listen_supports_mac():
    """MacBook mode (LOTUS_BOARD=mac) is mac.py plus listen.py choosing it; older copies of the code have neither."""
    try: return os.path.exists(os.path.join(HERE, "mac.py")) and bool(re.search(r"""==\s*["']mac["']""", _read(os.path.join(HERE, "listen.py"))))
    except OSError: return False


def systemd_units(env):
    py, sh = VENV_PY, os.path.join(HERE, "launchd", "lotus.sh")
    common = f"WorkingDirectory={HERE}\nRestart=always\nRestartSec=10\n"
    return {
        "lotus.service": f"[Unit]\nDescription=Lotus (listen.py)\nAfter=network-online.target sound.target\n\n"
                         f"[Service]\nExecStart=/bin/bash {sh}\nKillSignal=SIGINT\nTimeoutStopSec=30\n{common}\n[Install]\nWantedBy=default.target\n",
        # through bash, which reads lotus.env's quoting as written (systemd's EnvironmentFile doesn't)
        "lotus-dashboard.service": f"[Unit]\nDescription=Lotus dashboard\n\n[Service]\nExecStart=/bin/bash -c 'set -a; . {ENV}; set +a; "
                                   f"exec {py} -u {os.path.join(HERE, 'dashboard.py')}'\n{common}\n[Install]\nWantedBy=default.target\n",
        "lotus-service.service": f"[Unit]\nDescription=Lotus setup page (service.py)\nAfter=network-online.target\n\n[Service]\nExecStart=/bin/bash -c 'set -a; . {ENV}; set +a; "
                                 f"exec {py} -u {os.path.join(HERE, 'service.py')} run'\n{common}\n[Install]\nWantedBy=default.target\n",
    }


def start(a):
    env = read_env()
    url = f"http://localhost:{setup_port(env)}/setup"   # service.py's setup page: sign-in, apps, Lotus ID, phone
    if MAC:
        r = subprocess.run(["/bin/bash", os.path.join(HERE, "launchd", "install.sh")], env={**os.environ, **env})
        if r.returncode: sys.exit("launchd/install.sh failed (above).")
    elif LINUX and shutil.which("systemctl"):
        d = os.path.expanduser("~/.config/systemd/user"); os.makedirs(d, exist_ok=True)
        for n, text in systemd_units(env).items(): _write(os.path.join(d, n), text)
        subprocess.run(["systemctl", "--user", "daemon-reload"])
        subprocess.run(["systemctl", "--user", "enable", "--now", *systemd_units(env)])
        if subprocess.run(["systemctl", "--user", "restart", *systemd_units(env)]).returncode:
            sys.exit(f"systemd didn't start Lotus (above). Start it by hand: bash launchd/lotus.sh, and .venv/bin/python service.py run for the setup page, {url}")
        print("   Running as systemd user services (lotus, lotus-dashboard, lotus-service). To keep them up while you're logged out: "
              "sudo loginctl enable-linger $USER")
    else:
        print(f"Start it by hand: bash launchd/lotus.sh   (and .venv/bin/python service.py run for the setup page, {url}, .venv/bin/python dashboard.py for the dashboard)"); return
    for _ in range(60):   # the service's first start: wait for its page before opening it
        if _http(f"http://127.0.0.1:{setup_port(env)}/healthz", {"Host": f"localhost:{setup_port(env)}"}, timeout=2)[0] == 200: break
        time.sleep(0.5)
    print(f"\nLotus is starting. Its first start loads the voice and speech models (a minute or two).\n"
          f"Setup page: {url}   Logs: logs/lotus.log   Check on it: python3 wizard.py doctor")
    if not getattr(a, "no_open", False):
        opener = "open" if MAC else "xdg-open"
        if shutil.which(opener): subprocess.run([opener, url], stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- doctor

def port_free(port, host="127.0.0.1"):
    s = socket.socket()
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind((host, port)); return True
    except OSError: return False
    finally: s.close()


def port_owner(port):
    """The command holding a TCP port open for listening, or None."""
    if not shutil.which("lsof"): return None
    r = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"], capture_output=True, text=True)
    pid = next((l[1:] for l in r.stdout.splitlines() if l.startswith("p")), None)
    if not pid: return None
    r = subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True, text=True)
    return r.stdout.strip() or pid


def venv_check():
    """(ok, message) for the venv's packages."""
    if not os.path.exists(VENV_PY): return False, "no .venv: run ./install.sh"
    mods = ["claude_agent_sdk", "onnxruntime", "sounddevice", "av", "aiohttp", "typesafe_sdk"]
    if not keys.hosted(): mods.append("pocket_tts")
    if APPLE: mods.append("mlx_whisper")
    r = subprocess.run([VENV_PY, "-c", "import sys, importlib, platform\nbad=[]\nfor m in sys.argv[1:]:\n try: importlib.import_module(m)\n"
                        " except Exception as e: bad.append(f'{m} ({type(e).__name__})')\nprint(platform.python_version()); print(', '.join(bad))", *mods],
                       capture_output=True, text=True, timeout=120)
    if r.returncode: return False, "the venv's python doesn't run: run ./install.sh again"
    ver, bad = (r.stdout.splitlines() + ["", ""])[:2]
    if not ver.startswith("3.12"): return False, f"the venv is Python {ver}; Lotus needs 3.12: rm -rf .venv && ./install.sh"
    return (False, f"missing or broken packages: {bad}. Run ./install.sh again") if bad else (True, f"Python {ver}, packages installed")


def audio_check(env):
    mode = env.get("LOTUS_BOARD") or "usb"
    if mode == "wifi":
        if not env.get("LOTUS_BOARD_KEY"): return False, "Wi-Fi board mode needs LOTUS_BOARD_KEY in lotus.env (run the wizard again)"
        bp = board_port(env)
        own = port_owner(bp)
        if own and "listen.py" not in own: return False, f"port {bp} (the board's) is taken by: {own[:80]}"
        return True, f"Wi-Fi board and room pages: they connect to port {bp}" + (" (Lotus is listening)" if own else "")
    if mode == "mac":
        if not listen_supports_mac():
            return False, "MacBook mode is set but this copy of listen.py doesn't support it yet: update the code, or pick the board"
        code = "import sounddevice as s; d=s.query_devices(kind='input'); print(d['name'])"
    else:
        code = "import sounddevice as s; print(next((d['name'] for d in s.query_devices() if 'reSpeaker' in d['name']), ''))"
    if not os.path.exists(VENV_PY): return None, "can't look for sound devices without the venv"
    r = subprocess.run([VENV_PY, "-c", code], capture_output=True, text=True, timeout=60)
    name = r.stdout.strip()
    if r.returncode or not name:
        return False, ("no microphone found" if mode == "mac" else
                       "the ReSpeaker board isn't plugged in (or isn't on its USB firmware): plug it in, or switch mode in the wizard")
    return True, f"{'mic' if mode == 'mac' else 'board'}: {name}"


def launchd_job(env, job):
    """True if launchd has <prefix>.<job> loaded for this user, None off a Mac."""
    if not MAC: return None
    label = f"{env.get('LOTUS_LAUNCHD_PREFIX') or LAUNCHD_PREFIX}.{job}"
    r = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True)
    return r.returncode == 0


def device():
    """The Lotus ID pairing (service.py writes data/device.json once the phone has claimed the Mac's code), or {}."""
    try:
        with open(os.path.join(DATA, "device.json")) as f: return json.load(f)
    except (OSError, ValueError): return {}


def service_state():
    """What service.py last wrote about itself (logs/service.json): the bridge, the last voiceprint sync, ..."""
    try:
        with open(os.path.join(HERE, "logs", "service.json")) as f: return json.load(f)
    except (OSError, ValueError): return {}


def checks(a, opener=None):
    """Every check, in order: {id, ok (True, False: Lotus won't run, None: it runs without it), message, fix (what to do,
    in plain words), person (True when only a person can do the fix: signing in, connecting apps, recording a voice,
    ticking the consent box, allowing the mic, scanning a QR code)}. doctor prints them; --json gives them to an agent."""
    env = read_env()
    quiet, offline = getattr(a, "quiet", False), getattr(a, "offline", False)
    out = []
    def c(id, ok, message, fix="", person=False):
        out.append({"id": id, "ok": ok, "message": message, "fix": fix if ok is not True else "", "person": bool(person and ok is not True)})
    setup = f"http://localhost:{setup_port(env)}/setup"

    # fast: the service asking is itself running in the venv, so skip importing everything
    ok, msg = (True, f"Python {platform.python_version()} (the service's)") if getattr(a, "fast", False) else venv_check()
    c("python", ok, msg, "Run ./install.sh again (it makes .venv with Python 3.12 and installs the packages).")
    ff = shutil.which("ffmpeg")
    c("ffmpeg", True if ff else None if MAC else False, "installed" if ff else "not installed: recordings can't be packed, if you keep them (LOTUS_KEEP_AUDIO=1)",
      "Mac: install Homebrew (https://brew.sh), then brew install ffmpeg. Linux: sudo apt install ffmpeg.")
    fast = getattr(a, "fast", False)   # the setup page, every 15 s: no hashing 58 MB, no checking the service asking
    bad = [n for n, _, _ in MODELS if not os.path.exists(os.path.join(MODELS_DIR, n))] if fast else [n for n, st in models_status() if st != "ok"]
    c("models", not bad, "all 3 speech models present and checked" if not bad else f"{', '.join(bad)} missing or corrupt",
      "Run: python3 wizard.py models")
    if not os.path.exists(ENV):
        c("settings", False, "no lotus.env yet", "Run: python3 wizard.py init --yes"); return out

    how = signin_of(env)
    if how == "codex":
        home = codex_home(env)
        cli = codex_worker.codex_bin()
        c("codex", bool(cli), f"Codex: {cli}" if cli else "Codex isn't installed", "Run ./install.sh again: it installs Codex.")
        signed, msg = codex_signed_in(home)
        c("signin", signed, f"ChatGPT: {msg}" if signed else "not signed in to ChatGPT",
          f"Sign in with ChatGPT: open {setup} and press Sign in with ChatGPT (or run: CODEX_HOME={home} {codex_worker.codex_bin() or 'codex'} login).", person=True)
        if not signed:
            c("connectors", None, "can't see your ChatGPT apps until you sign in", "Sign in with ChatGPT first (the step above).", person=True)
        else:
            seen = codex_worker.configured(home)
            waiting = "connectors" in (getattr(a, "wait", None) or "")
            # asking ChatGPT takes from seconds to a minute: only when it's never been asked, the answer is old, or an
            # agent is waiting for the person to connect something (then past Codex's own cache)
            age = time.time() - (seen or {}).get("at", 0)
            if not offline and (seen is None or age > 600 or (waiting and age > 60)):
                try: codex_worker.configure(h=home, force=waiting); seen = codex_worker.configured(home)
                except Exception as e: c("connectors", None, f"couldn't list your ChatGPT apps ({type(e).__name__}: {str(e)[:80]})", "Try again in a minute.")
            if seen is not None:
                kinds = {x["kind"] for x in seen["apps"]}
                names = ", ".join(x["name"] for x in seen["apps"])
                c("connectors", ("mail" in kinds) or None, f"workers can use: {names}" if names else "no apps connected in ChatGPT yet",
                  f"Connect Gmail (and Calendar, Drive, Slack...) in ChatGPT: {codex_worker.SETTINGS['chatgpt']}, then press "
                  f"Check again on {setup}.", person=True)
    elif how == "apikey":
        r = (None, "not checked (offline)") if offline else check_anthropic(env["ANTHROPIC_API_KEY"], env, opener)
        c("signin", r[0], "Anthropic API key " + r[1], "Put a working key in lotus.env (ANTHROPIC_API_KEY) or run python3 wizard.py init.")
    elif how == "token":
        r = (None, "not checked (offline)") if offline else check_setup_token(env["CLAUDE_CODE_OAUTH_TOKEN"], env, opener)
        c("signin", r[0], "Claude setup token " + r[1] + " (it brings none of your claude.ai connectors; Claude Code's own login does)",
          "Sign in to Claude instead: python3 wizard.py init --sign-in claude")
    else:
        login = claude_login()
        c("signin", bool(login), f"Claude Code is signed in ({login})" if login else "not signed in to Claude",
          f"Sign in to Claude: open {setup} and press Sign in with Claude (or run: claude auth login).", person=True)

    if env.get("LOTUS_WHISPER") == "groq":
        if not env.get("GROQ_API_KEY"): c("speech", False, "LOTUS_WHISPER=groq but no GROQ_API_KEY", "Add a Groq key: python3 wizard.py init")
        else:
            r = (None, "not checked (offline)") if offline else check_groq(env["GROQ_API_KEY"], env, opener)
            c("speech", r[0], "Groq key " + r[1], "Put a working GROQ_API_KEY in lotus.env.")
    elif APPLE: c("speech", True, "Whisper runs on this Mac (mlx-whisper)")
    else: c("speech", False, "this machine can't run Whisper locally", "Add a GROQ_API_KEY: python3 wizard.py init")

    for name in ("TYPESAFE_API_KEY", "FIREFLIES_API_KEY", "RECALL_API_KEY", "SLACK_BOT_TOKEN", "TRANSCRIPTS_SUPABASE_KEY"):
        k, v = KEY[name], env.get(name)
        if not v:
            if not k.advanced and not quiet: c(name.lower(), None, f"{k.label}: not set; adds " + k.unlocks.split(". ")[0], f"Optional: {k.where}")
            continue
        r = (None, "set (not checked offline)") if offline or not k.check else k.check(v, env, opener)
        c(name.lower(), r[0], f"{k.label}: {r[1]}", f"Check {name} in lotus.env.")

    ok, msg = audio_check(env)
    c("audio", ok, msg, "Run python3 wizard.py init and pick how Lotus hears.")
    port = int(env.get("LOTUS_DASHBOARD_PORT") or DASHBOARD_PORT)
    own = port_owner(port)
    c("dashboard", not own or "dashboard.py" in own, f"http://127.0.0.1:{port}" + (" (running)" if own and "dashboard.py" in own else
      "" if not own else f": port taken by {own[:80]}"), "Set LOTUS_DASHBOARD_PORT in lotus.env to a free port.")

    t = load_team(env)
    if not t.get("company") or not t.get("people"):
        c("team", False, f"no team in {os.path.relpath(team_file(env), HERE)}", "Run: python3 wizard.py init --yes")
    else:
        d = workspace(env, t)
        c("team", os.path.isdir(d) or None, f"{t['company']}, {len(t['people'])} people; Lotus works in {d}" +
          ("" if os.path.isdir(d) else " (missing)"), "Run: python3 wizard.py init --yes")

    dev, st = device(), service_state()
    if (MAC and site()) or dev:
        c("lotus_id", bool(dev) or None, f"paired with Lotus ID as {dev['person'].get('name') or dev['person'].get('email')}"
          if dev.get("person") else "not paired with Lotus ID yet (Lotus works without it, but knows nobody's voice and has no phone room)",
          f"Open {setup}, then scan its QR code with your phone and sign in to Lotus ID there.", person=True)
    vp = voiceprints_path()
    names = st.get("voiceprints", {}).get("people")
    if dev:
        mine = (dev.get("person") or {}).get("name")
        has = names is not None and mine in names
        c("voiceprints", True if has else None, f"synced from Lotus ID: {', '.join(names)}" if names else "no voiceprints synced yet",
          f"Record your voice: on {setup}, press Record my voice (about a minute of reading; you tick the consent box "
          f"yourself), then press Sync now.", person=True)
    else:
        c("voiceprints", True if os.path.exists(vp) else None, "built" if os.path.exists(vp) else "none yet: Lotus hears everyone as Unknown",
          "Pair with Lotus ID on the setup page and record your voice there, or: python3 wizard.py init", person=True)

    if MAC and not fast:
        svc = launchd_job(env, "lotus-service")
        live = port_owner(setup_port(env))
        c("service", bool(svc and live) or (None if svc else False), f"the background service is running; setup page: {setup}"
          if svc and live else "the service is loaded but its setup page isn't answering yet" if svc else "the background service isn't running",
          "Run: python3 wizard.py start")
    if MAC:
        lis = launchd_job(env, "lotus")
        # loaded isn't running: a listen.py that crashes at start is loaded too. On Wi-Fi it holds the board's port once up.
        up = lis and (env.get("LOTUS_BOARD") != "wifi" or "listen.py" in (port_owner(board_port(env)) or ""))
        c("listening", True if up else None if lis else False, "Lotus (listen.py) is running" if up else
          "Lotus (listen.py) is starting, or failing to start: its first start takes a minute or two (logs/lotus.log)" if lis
          else "Lotus (listen.py) isn't running", "Wait two minutes and check again; if it stays like this, read the end of "
          "logs/lotus.log, or press Send diagnostics on the setup page." if lis else "Run: python3 wizard.py start")
        if env.get("LOTUS_BOARD") == "wifi" and dev:
            b = st.get("bridge") or ("missing" if not os.path.exists(os.path.join(HERE, "relay_bridge.py")) else "stopped")
            c("relay", True if b == "running" else None, {"running": "connected to the relay: phone and browser rooms reach this Mac",
              "missing": "this copy of Lotus has no relay bridge yet (relay_bridge.py): rooms on a phone can't reach it"}.get(b, f"relay bridge: {b}"),
              "Update Lotus (run the install line again), then: python3 wizard.py start")
    if env.get("LOTUS_HOME"):
        c("lotus_home", None, "LOTUS_HOME is set: that's for machines run from a portal, and Lotus looks for its config there, not team.json",
          "Remove LOTUS_HOME from lotus.env unless this machine is run from a portal.")
    return out


def doctor(a, opener=None):
    """Prints each check as ✓ (fine), ! (works without it, but you're missing something) or ✗ (Lotus won't run). True if
    no ✗. With a.json: the checks as JSON on stdout ({"ok", "done", "checks": [...]}), nothing else. With a.wait (check
    ids, comma-separated): checks again every 10 s until each of those passes or a.timeout seconds go by, so an agent
    can wait for a person's step (signing in, connecting apps, scanning the QR) without a loop of its own; True only if
    they all passed."""
    want = [w.strip() for w in (getattr(a, "wait", None) or "").split(",") if w.strip()]
    if want:
        end = time.time() + (getattr(a, "timeout", None) or 600)
        while True:
            res = checks(a, opener)
            by = {x["id"]: x for x in res}
            left = [w for w in want if (by.get(w) or {}).get("ok") is not True]
            if not left or time.time() >= end: break
            # after the first full pass, the cheap one: no importing every package or hashing the models every 10 s
            if not {"python", "models", "service"} & set(want): a.fast = True
            time.sleep(10)
        if getattr(a, "json", False):
            print(json.dumps({"ok": not left, "waited_for": want, "left": [by.get(w) or {"id": w, "ok": None, "message": "no such check here"}
                                                                                for w in left]}, indent=1))
        else:
            for w in want: print(f"  {'✓' if w not in left else '✗'} {w}: {(by.get(w) or {}).get('message', 'no such check here')}")
        return not left
    res = checks(a, opener)
    fails = [x for x in res if x["ok"] is False]
    if getattr(a, "json", False):
        print(json.dumps({"ok": not fails, "done": all(x["ok"] is True or (x["ok"] is None and not x["person"]) for x in res),
                          "checks": res}, indent=1))
        return not fails
    print("Lotus doctor")
    for x in res:
        print(f"  {'✓' if x['ok'] else '✗' if x['ok'] is False else '!'} {x['id']}: {x['message']}")
        if x["fix"] and not getattr(a, "quiet", False): print(f"      {'(you) ' if x['person'] else ''}{x['fix']}")
    print("  " + ("All good." if not fails else f"{len(fails)} thing{'s' if len(fails) > 1 else ''} to fix (✗) before Lotus can run."))
    return not fails


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="the onboarding wizard")
    i.add_argument("--yes", action="store_true", help="take every default (keys already in lotus.env or the environment)")
    i.add_argument("--audio", choices=["mac", "usb", "wifi"]); i.add_argument("--company"); i.add_argument("--people", type=lambda s: [x.strip() for x in s.split(",") if x.strip()])
    i.add_argument("--no-voices", action="store_true"); i.add_argument("--no-start", action="store_true")
    i.add_argument("--no-open", action="store_true"); i.add_argument("--offline", action="store_true", help="don't check keys online")
    i.add_argument("--sign-in", choices=["codex", "claude", "apikey"], help="codex (ChatGPT, the default), claude (Claude Code's "
                   "own login) or apikey (ANTHROPIC_API_KEY from the environment)")
    dr = sub.add_parser("doctor", help="check the install"); dr.add_argument("--offline", action="store_true")
    dr.add_argument("--json", action="store_true", help="the checks as JSON (id, ok, message, fix, person), for an agent")
    dr.add_argument("--wait", metavar="IDS", help="wait until these checks (comma-separated ids) pass, e.g. signin,connectors")
    dr.add_argument("--timeout", type=int, default=600, help="seconds --wait waits (default 600)")
    sub.add_parser("models", help="download the speech models")
    t = sub.add_parser("team", help="write team.json and the team's folder without questions (Docker, Fly)")
    t.add_argument("--name", required=True); t.add_argument("--people", default="", help='"Ana:CEO,Ben" (name, optional :role)')
    s = sub.add_parser("start", help="start (or restart) Lotus"); s.add_argument("--no-open", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "init":
        if a.yes:   # keys from the environment, for scripted installs (ANTHROPIC_API_KEY=... ./install.sh --yes --sign-in apikey)
            # Claude credentials only when asked for: an agent with a key in its own environment would otherwise turn a
            # ChatGPT install into one billed to that key, and copy the key without anyone choosing to
            skip = set() if a.sign_in == "apikey" else {"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"}
            have = read_env()
            new = {k.name: os.environ[k.name] for k in KEYS if os.environ.get(k.name) and not have.get(k.name) and k.name not in skip}
            if new: write_env(new)
        init(a, online=not a.offline)
    elif a.cmd == "doctor": sys.exit(0 if doctor(a) else 1)
    elif a.cmd == "models":
        try: st = ensure_models()
        except Exception as e: sys.exit(f"model download failed: {e}")
        print("  speech models: " + ", ".join(f"{n} {s}" for n, s in st))
        if any(s != "ok" for _, s in st): sys.exit(1)
    elif a.cmd == "start": start(a)
    elif a.cmd == "team":
        env = {**read_env(), **{k: v for k, v in os.environ.items() if k in ("LOTUS_TEAM", "LOTUS_KB") and v}}
        people = [dict(zip(("name", "role"), (x.strip() for x in p.split(":", 1)))) for p in a.people.split(",") if p.strip()]
        t = write_team(env, a.name, people)
        print(f"{team_file(env)}: {a.name}, " + ", ".join(p["name"] for p in t["people"]) + f"; folder {t['folder']}")


if __name__ == "__main__":
    main()
