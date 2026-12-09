"""Codex workers: a task run by Codex with the person's own ChatGPT sign-in and the connectors their account has (Gmail,
Calendar, Drive, Slack, ...), limited to an allowlist. With LOTUS_BRAIN=codex this is what a worker is
(codex_brain.CodexSession.work); a ChatGPT account is then all Lotus needs. A task nobody messages while it runs (a
call's, a teammate's) is a `codex exec`. The room's workers each run a `codex app-server` of their own instead, with the
same settings: `exec` takes no message once it has started, and the app-server's turn/steer does (run_live).

One Codex home per install (LOTUS_CODEX_HOME, which wizard.py sets to codex-home/ beside the code): one sign-in
(`codex login`), shared by the brain and the workers, so two copies of a login never rotate each other's refresh token.
Its config.toml is the workers' (written by configure()); the brain overrides what it must per process (codex_brain:
no connectors, no web, read-only).

The allowlist. A ChatGPT account can have connectors Lotus should never touch (a wallet, payments, a bank). Workers get
`[apps._default] enabled = false` and only the account's connected apps that are on ALLOW, matched by first-party id or
by exact name, never by substring ("Acme HubSpot" isn't HubSpot, "Acmepay" isn't anything). Plugins, browser and
computer use stay off. LOTUS_CODEX_APPS adds names or ids (comma-separated), LOTUS_CODEX_APPS_DENY takes them out.
Checked 2026-12-02 with Codex 0.170 on a ChatGPT Pro account: app/list shows isEnabled false for every connected app but
the allowed one, and a worker asked to read the calendar with only Gmail allowed has no calendar tool.

Standard library only: wizard.py and service.py use it before (or without) the venv.

    python3 codex_worker.py apps            # the account's connected apps, and which ones workers may use
    python3 codex_worker.py run "brief"     # one worker, here (keep it to reads: it acts for real)
"""
import asyncio, contextlib, json, os, queue, re, secrets, shlex, shutil, subprocess, sys, threading, time
import keys    # the person's saved keys (by name), and the lowest priority for everything run here
import tools   # the person's own switch (data/apps-allowed.json) and the apps that stay off

HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(HERE, "logs")

# What workers may use, by kind: the setup page lists these kinds and links to the account's connector settings for any
# kind that has nothing connected. Names exactly as ChatGPT's app directory has them.
GROUPS = {
    "mail": ("Email", ["Gmail", "Microsoft Outlook Email", "Outlook Email", "Superhuman"]),
    "calendar": ("Calendar", ["Google Calendar", "Microsoft Outlook Calendar", "Outlook Calendar", "Calendly"]),
    "documents": ("Documents", ["Google Drive", "Google Docs", "Google Sheets", "Google Slides", "Microsoft SharePoint",
                                "Microsoft OneDrive", "OneDrive", "Dropbox", "Box", "Coda", "Airtable", "Confluence"]),
    "chat": ("Chat", ["Slack", "Microsoft Teams"]),
    "notes": ("Notes", ["Notion", "Granola", "Fireflies", "Fireflies.ai", "Evernote"]),
    "crm": ("CRM and contacts", ["HubSpot", "Salesforce", "Attio", "Pipedrive", "Close", "Apollo.io", "Affinity", "Folk",
                                 "Google Contacts"]),
    "tasks": ("Tasks", ["Linear", "Asana", "ClickUp", "Jira", "Atlassian", "Trello", "monday.com", "Todoist"]),
}
# OpenAI's own connectors, by id (seen 2026-12-02): matched by id first, so a look-alike name can't stand in for them.
FIRST_PARTY = {
    "connector_2128aebfecb84f64a069897515042a44": "mail",        # Gmail
    "connector_4aaab2856305417b993eca9a216aaf6e": "mail",        # Microsoft Outlook Email
    "connector_947e0d954944416db111db556030eea6": "calendar",    # Google Calendar
    "connector_e6a7394682e24467ac68c60696f275a4": "calendar",    # Microsoft Outlook Calendar
    "connector_5f3c8c41a1e54ad7a76272c89e2554fa": "documents",   # Google Drive
    "connector_1e4f6a44acf14e3ca1d96672f8c945bc": "documents",   # Microsoft SharePoint
    "connector_246af0940da3457da0e751171dc1ce60": "chat",        # Microsoft Teams
    "connector_c0f748249d6a42aea4b00fd375570ded": "crm",         # Google Contacts
}
SETTINGS = {"chatgpt": "https://chatgpt.com/#settings/Connectors", "claude": "https://claude.ai/settings/connectors"}

# Everything a ChatGPT sign-in turns on by itself that a worker doesn't need. apps stays on: that's the connectors.
OFF = ["plugins", "remote_plugin", "plugin_sharing", "browser_use", "browser_use_external", "in_app_browser",
       "computer_use", "image_generation", "goals", "skill_search", "skill_mcp_dependency_install"]


def home():
    """The install's Codex home: LOTUS_CODEX_HOME (wizard.py sets it), else the brain's older one (logs/codex-home, or
    $LOTUS_HOME/codex-home on Fly)."""
    if os.environ.get("LOTUS_CODEX_HOME"): return os.path.expanduser(os.environ["LOTUS_CODEX_HOME"])
    if os.environ.get("LOTUS_HOME"): return os.path.join(os.environ["LOTUS_HOME"], "codex-home")
    return os.path.join(LOGS, "codex-home")


def codex_bin():
    """LOTUS_CODEX_BIN, else the copy install.sh put in bin/, else the PATH's."""
    for c in (os.environ.get("LOTUS_CODEX_BIN"), os.path.join(HERE, "bin", "codex")):
        if c and os.path.exists(c): return c
    return shutil.which("codex")


def env(h=None):
    h = h or home(); os.makedirs(h, exist_ok=True)
    return {**os.environ, "CODEX_HOME": h}


# ---------------------------------------------------------------- the allowlist

def _names(var):
    return {x.strip().casefold() for x in os.environ.get(var, "").split(",") if x.strip()}


def group_of(app, on=None):
    """The kind an app is allowed as, or None. Exact id or exact name, never part of a name. Apps that move money or
    buy things, and ChatGPT's own, never (tools.stay_off); then the self-hoster's deny list; then the kinds above; then
    what the person switched on (tools.switched_on) or the self-hoster added (LOTUS_CODEX_APPS), as "extra"."""
    i, n = app.get("id", ""), (app.get("name") or "").strip().casefold()
    if tools.stay_off(app.get("name") or "", i): return None
    deny = _names("LOTUS_CODEX_APPS_DENY")
    if i.casefold() in deny or n in deny: return None
    if i in FIRST_PARTY: return FIRST_PARTY[i]
    for g, (_, names) in GROUPS.items():
        if n in {x.casefold() for x in names}: return g
    extra = _names("LOTUS_CODEX_APPS") | (tools.switched_on() if on is None else on)   # on: read once per listing
    return "extra" if i.casefold() in extra or n in extra else None


def allowed(apps):
    """[(app, kind)] for the account's connected apps that workers may use."""
    on = tools.switched_on()
    return [(a, g) for a in apps if a.get("isAccessible") and (g := group_of(a, on))]


def config(allow_ids, model=None):
    """config.toml for the workers: the connectors in allow_ids and nothing else the sign-in brings."""
    lines = ["# Written by codex_worker.py (Lotus's workers): rewritten when the connectors are checked. The brain overrides",
             "# what it must per process (codex_brain.py). Hand edits here are lost.",
             'approval_policy = "never"', 'sandbox_mode = "workspace-write"', 'web_search = "live"']
    if model: lines.append(f'model = "{model}"')
    lines += ["", "[sandbox_workspace_write]", "network_access = true", "", "[features]", "apps = true"]
    lines += [f"{f} = false" for f in OFF]
    lines += ["", "[apps._default]", "enabled = false"]
    for i in sorted(set(allow_ids)): lines += ["", f'[apps."{i}"]', "enabled = true"]
    return "\n".join(lines) + "\n"


def configure(apps=None, h=None, model=None, force=False):
    """Writes the workers' config.toml from the account's apps (listed now if not given; force asks ChatGPT again rather
    than Codex's cache, which an app connected a minute ago needs). Returns allowed()."""
    h = h or home()
    prev = configured(h)
    if apps is None:
        with _listing(h):
            began = time.time()
            print(f"codex_worker: asking ChatGPT for the account's apps{' (the first time)' if prev is None else ''}", file=sys.stderr, flush=True)
            apps = list_apps(h, force=force)
            print(f"codex_worker: ChatGPT listed {sum(1 for a in apps if a.get('isAccessible'))} connected apps in {time.time() - began:.0f} s", file=sys.stderr, flush=True)
    if prev and prev.get("apps") and not any(a.get("isAccessible") for a in apps):   # as claude_worker.configure: keep the last good list
        print("codex_worker: the listing found none of the account's apps; keeping the last one", file=sys.stderr, flush=True)
        with open(os.path.join(h, "lotus-apps.json"), "w") as f: json.dump({**prev, "at": time.time()}, f, indent=1)   # dated now
        return [(a, a["kind"]) for a in prev["apps"]]
    ok = allowed(apps)
    os.makedirs(h, exist_ok=True)
    ids = [a["id"] for a, _ in ok]
    taken = set(ids)
    path = os.path.join(h, "config.toml")
    with open(path + ".tmp", "w") as f: f.write(config(ids, model or os.environ.get("LOTUS_CODEX_WORKER_MODEL")))
    os.replace(path + ".tmp", path)
    with open(os.path.join(h, "lotus-apps.json"), "w") as f:   # what the setup page and doctor show without asking Codex again
        json.dump({"at": time.time(), "apps": [{"id": a["id"], "name": a["name"], "kind": g} for a, g in ok],
                   "other": [a["name"] for a in apps if a.get("isAccessible") and a["id"] not in taken],
                   # every connected app, so a switch can rebuild this without asking ChatGPT again (reconfigure)
                   "connected": [{"id": a["id"], "name": a["name"], "installUrl": a.get("installUrl")}
                                 for a in apps if a.get("isAccessible")]}, f, indent=1)
    return ok


def reconfigure(h=None):
    """configure() again from the last listing, without asking ChatGPT (it takes up to a minute): after the person
    switches an app on or off. False when there's no listing yet."""
    seen = configured(h)
    if not seen or "connected" not in seen: return False
    configure([{**a, "isAccessible": True} for a in seen["connected"]], h=h)
    return True


def find_app(name, h=None, seconds=90):
    """An app of ChatGPT's, by exact name: {"id", "name", "installUrl"} (its own page in ChatGPT, where the person connects
    it), or None. ChatGPT's catalogue is thousands long and its listing stops short of some (Notion and Slack weren't in
    it, 2026-12-02), so None doesn't mean ChatGPT hasn't got it. Gives up after `seconds`."""
    want = (name or "").strip().casefold()
    hit = lambda page: next((a for a in page if (a.get("name") or "").strip().casefold() == want), None)
    found = hit(list_apps(h, stop=hit, seconds=seconds))
    return {k: found.get(k) for k in ("id", "name", "installUrl")} if found else None


LISTING_MAX_S = 600   # a listing marker older than this is one a restart cut short (a listing takes 3 s to a minute or two)


def _boot():
    """This boot of the machine, so a marker from before a restart isn't taken for a process that has its pid now."""
    try:
        with open("/proc/sys/kernel/random/boot_id") as f: return f.read().strip()
    except OSError: return ""   # a Mac: the age alone


@contextlib.contextmanager
def _listing(h):
    """Marks a listing under way in h, for other processes (listing()): one file per process, gone when it ends."""
    os.makedirs(h, exist_ok=True)
    path = os.path.join(h, f"lotus-apps.listing.{os.getpid()}.{secrets.token_hex(4)}")   # two in one process: one each
    with open(path, "w") as f: f.write(_boot())
    try: yield
    finally:
        with contextlib.suppress(OSError): os.remove(path)


def listing(h=None):
    """Whether some process is asking ChatGPT for the account's apps now (the brain's, codex_brain.codex_home, is otherwise
    unseen by the service). A marker left by a process that's gone doesn't count: a dead pid, an earlier boot, too old."""
    h = h or home()
    try: names = os.listdir(h)
    except OSError: return False
    boot = _boot()
    for n in names:
        if not n.startswith("lotus-apps.listing."): continue
        path, pid = os.path.join(h, n), n.split(".")[2]
        try:
            with open(path) as f: same = f.read().strip() == boot
            live = pid.isdigit() and int(pid) > 1 and same and time.time() - os.path.getmtime(path) < LISTING_MAX_S
            if live: os.kill(int(pid), 0); return True
        except PermissionError: return True   # someone else's process, alive
        except (OSError, ValueError): pass
        with contextlib.suppress(OSError): os.remove(path)
    return False


def configured(h=None):
    """What configure() last found, or None."""
    try:
        with open(os.path.join(h or home(), "lotus-apps.json")) as f: return json.load(f)
    except (OSError, ValueError): return None


# ---------------------------------------------------------------- the app-server, synchronously (wizard, service)

class AppServer:
    """`codex app-server` for a few requests: account, models, apps. Not the brain's (codex_brain.Codex is async).
    over: config for this process only, over config.toml's."""
    def __init__(self, h=None, over=()):
        if not codex_bin(): raise FileNotFoundError("codex isn't installed")
        self.p = subprocess.Popen(keys.lowest(server_command(over)), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env=env(h), text=True)
        self.q, self.n = queue.Queue(), 0
        threading.Thread(target=self._read, daemon=True).start()
        self.call("initialize", {"clientInfo": {"name": "lotus", "version": "1"}, "capabilities": {"experimentalApi": True}})
        self._send({"method": "initialized"})

    def _read(self):
        for line in self.p.stdout:
            with contextlib.suppress(ValueError): self.q.put(json.loads(line))
        self.q.put(None)

    def _send(self, m):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n"); self.p.stdin.flush()

    def call(self, method, params, timeout=60):
        self.n += 1; i = self.n; self._send({"id": i, "method": method, "params": params})
        end = time.time() + timeout
        while True:
            m = self.q.get(timeout=max(0.1, end - time.time()))
            if m is None: raise ConnectionError("codex app-server ended")
            if m.get("id") == i and "method" not in m:
                if "error" in m: raise RuntimeError(f"{method}: {m['error'].get('message', m['error'])}")
                return m["result"]
            if "id" in m and "method" in m: self._send({"id": m["id"], "error": {"code": -32000, "message": "not here"}})

    def close(self):
        with contextlib.suppress(Exception): self.p.terminate(); self.p.wait(5)

    def __enter__(self): return self
    def __exit__(self, *a): self.close()


PLUGINS_S = 45   # how long list_apps waits for the account's plugins (on a Mac, 5 to 23 s in a new home, 2026-12-07); under signin.LISTING_WAIT_S


def plugins_loaded(s, h):
    """Whether Codex has every plugin of the account's on disk: app/list has their apps from then on. (plugin/installed
    names them all before that, and its localVersion is never filled in by 0.170.)"""
    r = s.call("plugin/installed", {})
    return not r.get("marketplaceLoadErrors") and all(   # with an error the list can be short, or empty
        os.path.isdir(os.path.join(h, "plugins", "cache", m["name"], p["name"]))
        for m in r.get("marketplaces") or [] for p in m.get("plugins") or [] if p.get("enabled"))


def list_apps(h=None, force=False, stop=None, seconds=None):
    """The account's apps, connected ones first (Codex lists them first; the catalogue after them is thousands long, so
    paging stops at the first page that has an app that isn't connected, unless `stop` is given: then at the first page
    stop(page) is true for, or the catalogue's end, or after `seconds`). Slow: 3 s to over 40 s (2026-12-02), more with
    force, so callers that someone waits on run it in the background.

    Plugins are on for this process only. ChatGPT installs Slack, Linear, Figma and Fireflies as plugins, and with plugins
    off app/list leaves them out (2026-12-07, Codex 0.170 and 0.174). No model runs here. Workers keep plugins off and
    still get these apps' tools, by the id config.toml enables. Codex loads the plugins while it answers the first
    app/list, which can miss their apps, so that answer is dropped; once they're loaded the next comes from Codex's cache
    (0.1 s) with them in. If they don't load, the apps connected at the last listing are kept, so a slow machine doesn't
    lose Slack."""
    h = h or home()
    stop = stop or (lambda page: any(not a.get("isAccessible") for a in page))
    began = time.time()
    end = began + seconds if seconds else None
    ready_by = began + min(PLUGINS_S, seconds * 2 / 3 if seconds else PLUGINS_S)   # a search keeps time for the catalogue
    with AppServer(h, over=["features.plugins=true"]) as s:
        s.call("app/list", {"limit": 200, "cursor": None, "forceRefetch": force}, timeout=120)
        try:
            while not (loaded := plugins_loaded(s, h)) and time.time() < ready_by: time.sleep(0.5)
        except (RuntimeError, queue.Empty): loaded = False   # Codex couldn't say
        out, cur = [], None
        for _ in range(60):
            r = s.call("app/list", {"limit": 200, "cursor": cur, "forceRefetch": False}, timeout=120)
            page = r.get("data") or []
            out += page
            cur = r.get("nextCursor")
            if not cur or stop(page) or (end and time.time() > end): break
    if not loaded:
        print("codex_worker: ChatGPT's plugins didn't load; keeping the apps connected at the last listing", file=sys.stderr, flush=True)
        have = {a["id"] for a in out if a.get("isAccessible")}
        out = [{**a, "isAccessible": True} for a in (configured(h) or {}).get("connected") or [] if a["id"] not in have] + out
    return out


def login_status(h=None):
    """(signed_in, how): `codex login status` in the install's home."""
    cli = codex_bin()
    if not cli: return False, "codex isn't installed"
    try:
        r = subprocess.run(keys.lowest([cli, "login", "status"]), capture_output=True, text=True, timeout=30, env=env(h),
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e: return False, str(e)
    text = (r.stdout + r.stderr).strip().splitlines()
    msg = next((l for l in text if "logged" in l.lower() or "signed" in l.lower()), text[-1] if text else "")
    return r.returncode == 0 and "not logged" not in msg.lower(), msg


class Rpc:
    """`codex app-server` over stdio, async: our requests out; responses, notifications and its requests (tool calls) in."""
    def __init__(self, p=None): self.n, self.waiting, self.p = 0, {}, p

    async def pump(self, on):
        """Reads until the process ends; on(message) for everything that isn't a response to us."""
        try:
            while line := await self.p.stdout.readline():
                m = json.loads(line)
                if "id" in m and "method" not in m:
                    f = self.waiting.pop(m["id"], None)
                    if f and not f.done(): f.set_result(m)
                else: await on(m)
        finally:
            for f in self.waiting.values():
                if not f.done(): f.set_exception(ConnectionError("codex app-server ended"))

    def send(self, obj):
        self.p.stdin.write((json.dumps({"jsonrpc": "2.0", **obj}) + "\n").encode())

    async def call(self, method, params, timeout=60):
        self.n += 1; f = asyncio.get_running_loop().create_future(); self.waiting[self.n] = f
        self.send({"id": self.n, "method": method, "params": params})
        m = await asyncio.wait_for(f, timeout)
        if "error" in m: raise RuntimeError(f"{method}: {m['error'].get('message', m['error'])}")
        return m["result"]

    def reply(self, rid, result): self.send({"id": rid, "result": result})
    def fail(self, rid, msg): self.send({"id": rid, "error": {"code": -32000, "message": msg}})

    async def hello(self, without=()):
        """The handshake. without: notifications this client doesn't read, which Codex then doesn't send."""
        await self.call("initialize", {"clientInfo": {"name": "lotus", "version": "1"},
                                       "capabilities": {"experimentalApi": True, **({"optOutNotificationMethods": list(without)} if without else {})}})
        self.send({"method": "initialized"})

    def refuse(self, m):
        """Answers a request of Codex's own (an approval, a question): no, at once. Nobody is there to ask, and a request
        left open would hold the turn."""
        meth = m.get("method")
        if meth in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"): self.reply(m["id"], {"decision": "decline"})
        elif meth in ("execCommandApproval", "applyPatchApproval"): self.reply(m["id"], {"decision": "denied"})
        else: self.fail(m["id"], "Not available to Lotus.")

    async def disconnect(self):
        if self.p and self.p.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.p.terminate()
                try: await asyncio.wait_for(self.p.wait(), 5)
                except asyncio.TimeoutError: self.p.kill(); await self.p.wait()


# ---------------------------------------------------------------- a worker

EFFORTS = ("low", "medium", "high")
# The worker models the brain may pick (delegate's "model"). Sol is the default: LOTUS_CODEX_WORKER_MODEL if set, else the
# account's own default (gpt-6.2-sol on the accounts seen). Astra costs about 4x the credits per token and scores about the
# same on everyday work: for hard, open-ended jobs only, only where the account offers it (model/list), and never over a
# model LOTUS_CODEX_WORKER_MODEL pins.
MODELS = {"sol": None, "astra": "gpt-6.2-astra"}


def choice(effort, model=None, offered=()):
    """The brain's pick as FollowUps keeps and logs a worker's "model": "high", or "astra high" when Astra will really run."""
    e = effort if effort in EFFORTS else "medium"
    m = MODELS.get(model) if isinstance(model, str) else None
    return f"{model} {e}" if m and m in offered and not os.environ.get("LOTUS_CODEX_WORKER_MODEL") else e


def chosen(pick):
    """choice() back as (effort, the model id for run: None for the account's default)."""
    *name, effort = str(pick or "").split() or ["medium"]
    return (effort if effort in EFFORTS else "medium"), (MODELS.get(name[0]) if name else None) or os.environ.get("LOTUS_CODEX_WORKER_MODEL")
# Streamed as they're written, and whole again when they end: a worker's are only read whole, so each piece would be work
# for the loop the room's speech runs in.
UNREAD = ("item/agentMessage/delta", "item/plan/delta", "item/reasoning/textDelta", "item/reasoning/summaryTextDelta",
          "item/reasoning/summaryPartAdded", "item/commandExecution/outputDelta", "item/fileChange/outputDelta",
          "item/fileChange/patchUpdated", "item/mcpToolCall/progress", "turn/diff/updated")
STEER_S = 5   # the brain waits this long for Codex's answer to a steer (it took about 10 ms): then it's told "once it reports"


# On every worker's command line, whatever config.toml says (or if it isn't there yet: until configure() has listed the
# account's apps, Codex's own default is every connector on): no app unless config.toml enables it by id, and nothing
# else the sign-in brings. config.toml then only adds the allowed apps.
# And an allowed app's actions run without asking: under approval_policy "never" an app tool that wants approval is
# refused ("MCP tool call requires approval, but approval policy is never": Gmail's send and trash, 2026-12-03), and a
# worker has nobody to ask. Set on _default, it reaches only the apps config.toml enables (checked 2026-12-03: a draft
# moved to Trash went through with it, and was refused without it). Lotus's own rules are the gate: it acts only for a
# recognised person who asked, and says who it's acting for.
LOCKDOWN = ["apps._default.enabled=false", 'apps._default.default_tools_approval_mode="approve"', "features.apps=true",
            *(f"features.{f}=false" for f in OFF)]


def sandbox():
    """What the workspace-write sandbox must also allow: writing the person's screen (`lotus`) and, on a hosted Lotus, HOME
    and its bin/ (installs that stay); and the saved keys in the shell (Codex leaves out *KEY*, *TOKEN* and *SECRET*
    variables by default; Lotus's own and the host's are already out of the worker's environment, keys.worker_env). On a
    hosted Lotus, no login shell: Debian's /etc/profile sets PATH anew, without `lotus` and what workers install. On
    someone's own computer their profile is what finds their tools, so it stays."""
    return ["sandbox_workspace_write.writable_roots=" + json.dumps(keys.writable()), "shell_environment_policy.ignore_default_excludes=true",
            *(["allow_login_shell=false"] if keys.hosted() else [])]


def command(brief, cwd, effort="medium", model=None, instructions="", resume=None):
    """A worker's `codex exec`. resume: a follow-up (brief) to the worker whose thread that is, run in cwd with the same
    lock-down and today's config.toml (`exec resume` takes no -C or -s)."""
    if resume:
        args = [codex_bin() or "codex", "exec", "resume", "--json", "--skip-git-repo-check", "-c", 'sandbox_mode="workspace-write"']
    else:
        args = [codex_bin() or "codex", "exec", "--json", "--skip-git-repo-check", "-C", cwd, "-s", "workspace-write"]
    args += ["-c", 'approval_policy="never"', "-c", f'model_reasoning_effort="{effort if effort in EFFORTS else "medium"}"']
    for o in LOCKDOWN + sandbox(): args += ["-c", o]
    if model: args += ["-m", model]
    if instructions: args += ["-c", "developer_instructions=" + json.dumps(instructions)]
    return args + ["--"] + ([resume] if resume else []) + [brief]


def server_command(options=None):
    """A worker's own `codex app-server`: command()'s lock-down and sandbox (or `options`: alone's, AppServer's). The rest goes in its thread/start."""
    return [codex_bin() or "codex", "app-server", *(x for o in (LOCKDOWN + sandbox() if options is None else options) for x in ("-c", o))]


# In a stranger's room (guest.py): what of Codex's own is off besides OFF, and what a turn may hold there. Anything else it turns
# out to have used ends it.
SHUT = ("shell_tool", "unified_exec", "view_image", "multi_agent", "multi_agent_v2", "sleep_tool", "tool_suggest", "hooks", "memories")
BARE = ["agents.enabled=false", "skills.include_instructions=false", "project_doc_max_bytes=0", 'web_search="cached"', *(f"features.{f}=false" for f in SHUT)]
ITEMS = ("userMessage", "agentMessage", "reasoning", "dynamicToolCall", "webSearch", "contextCompaction")


def apart(folder, h=None):
    """The environment of a Codex with the person's sign-in and nothing else of theirs: keys.bare's, and a home in `folder` that has
    only a link to the sign-in (a renewed one is written through it, checked with 0.170): no apps' settings, skills or AGENTS.md."""
    home_ = os.path.join(folder, "codex"); os.makedirs(home_, exist_ok=True); login = os.path.join(home_, "auth.json")
    if not os.path.lexists(login): os.symlink(os.path.realpath(os.path.join(h or home(), "auth.json")), login)
    return {**keys.bare(folder, codex_bin()), "CODEX_HOME": home_}


def alone(h=None):
    """server_command's options for a job asked for in a stranger's room: the person's connected apps that workers may use, and not
    their machine: no shell, no files, no helpers, and a read-only sandbox under it all (run_live). An id goes in bare: on the command
    line, Codex takes quotes as part of it, and the app stays off (0.170, tests/test_guest_codex.py)."""
    return LOCKDOWN + BARE + [f"apps.{a['id']}.enabled=true" for a in (configured(h) or {}).get("apps", []) if re.fullmatch(r"[\w-]+", a.get("id") or "")]


def digest(lines):
    """What a worker's `codex exec --json` output says: (status, summary, tools used, usage, its thread id for a follow-up).
    A message that came as it finished gets a final answer of its own: both are then the summary."""
    texts, finals, tools, err, usage, done, tid = [], [], [], None, None, False, None
    for line in lines:
        try: m = json.loads(line)
        except ValueError: continue
        t, it = m.get("type"), m.get("item") or {}
        if t == "thread.started": tid = m.get("thread_id") or tid
        if t == "item.completed" and it.get("type") == "agent_message" and it.get("text"):
            texts.append(it["text"].strip())
            if it.get("phase") == "final_answer": finals.append(texts[-1])   # run_live's only: `exec` doesn't say
        elif t == "item.completed" and it.get("type") == "mcp_tool_call":
            tools.append({"server": it.get("server"), "tool": it.get("tool"), "status": it.get("status"),
                          **({"error": str(it["error"])[:300]} if it.get("error") else {})})
        elif t == "turn.completed": usage, done = m.get("usage"), True
        elif t in ("turn.failed", "error"):
            err = (m.get("error") or {}).get("message") if isinstance(m.get("error"), dict) else m.get("message") or str(m)[:300]
    if err and not done: return "failed", err, tools, usage, tid
    said = "\n\n".join(finals) or (texts[-1] if texts else err or "It finished without a report.")
    return ("completed" if done else "failed"), said, tools, usage, tid


def worker_config(h):
    """The workers' config.toml (the allowlist), copied into the worker user's own Codex home before each worker: root's
    home stays root's (the brain reads its config.toml), and the worker's sign-in is linked there by cloud/seal.py."""
    own = keys.worker_homes()
    if not own or not os.path.isdir(own["codex"]): return
    with open(os.path.join(h, "config.toml")) as f: keys.place(os.path.join(own["codex"], "config.toml"), f.read(), 0o644)   # root's, the worker reads it


def as_exec(m):
    """An app-server notification as the line `codex exec --json` writes for it (what digest reads), or None."""
    meth, p = m.get("method"), m.get("params") or {}
    it, kinds = p.get("item") or {}, {"agentMessage": "agent_message", "mcpToolCall": "mcp_tool_call"}
    if meth == "item/completed" and it.get("type") in kinds:   # what digest reads of it: an app's whole answer can be megabytes
        return {"type": "item.completed", "item": {**{k: it[k] for k in ("text", "phase", "server", "tool", "status", "error") if k in it},
                                                   "type": kinds[it["type"]]}}
    if meth == "turn/completed":
        t = p.get("turn") or {}
        if t.get("status") == "completed": return {"type": "turn.completed"}
        return {"type": "turn.failed", "error": t.get("error") or {"message": f"It ended without a report ({t.get('status')})."}}
    if meth == "error": return {"type": "error", "message": str((p.get("error") or {}).get("message") or p)}   # whole: run() redacts it


def in_words(m):
    """What an app-server notification shows the worker doing, as a step anyone can follow, or None."""
    it, began = (m.get("params") or {}).get("item") or {}, m.get("method") == "item/started"
    t = it.get("type")
    if m.get("method") == "item/completed":
        if t == "agentMessage" and it.get("text"): return "it wrote: " + it["text"]
        if t == "webSearch" and it.get("query"): return "searched the web for " + it["query"]   # its query comes with the result
    if began and t == "commandExecution":
        c = str(it.get("command") or "")
        with contextlib.suppress(ValueError): c = shlex.split(c)[-1] if re.match(r"\S*sh -l?c ", c) else c   # the command, not its shell
        return "ran a command: " + c
    if began and t == "mcpToolCall":
        app, _, tool = str(it.get("tool") or "").rpartition(".")   # an app's: gmail.search_emails
        return f"used {app or it.get('server')}: {tool}".replace("_", " ")
    if began and t == "fileChange":
        return "edited " + ", ".join(os.path.basename(str(c.get("path"))) for c in it.get("changes") or [])


async def run_live(rpc, lines, live, store, brief, effort, model, instructions, resume, again, alone=False):
    """One worker's turn on its own app-server, until it's over: what it did goes to `lines` as `codex exec` would write it,
    its steps to `live`, and live's messages in by turn/steer. Codex refuses a steer once the turn is over, and acts on
    every one it accepts (docs/managed.md), so its answer is what says a message was taken; again() then restarts the
    worker's time. Its sub-agents' turns come on the same stream, under their own thread ids: not its own end. `alone`: a job
    for a stranger's room, which ends if it uses anything but an app or a web search."""
    over, thread, usage, steers = asyncio.Event(), None, None, set()
    async def on(m):
        nonlocal usage
        p = m.get("params") or {}
        if "id" in m: return rpc.refuse(m)
        if alone and m["method"] in ("item/started", "item/completed") and (k := (p.get("item") or {}).get("type")) not in (*ITEMS, "mcpToolCall"):
            lines.append(json.dumps({"type": "error", "message": f"Stopped: it tried to use this machine ({k})."})); live.close(); return over.set()
        if p.get("threadId") != thread: return
        if m["method"] == "thread/tokenUsage/updated": usage = (p.get("tokenUsage") or {}).get("total")
        if s := in_words(m): live.step(s, store)
        if line := as_exec(m): lines.append(json.dumps({**line, "usage": usage} if line["type"] == "turn.completed" else line))
        if m["method"] == "turn/completed": live.close(); over.set()
    async def work():
        nonlocal thread
        await rpc.hello(without=UNREAD)
        # Never cwd in thread/start: with a sandbox that can write there, Codex takes it as trusting the folder, saves that,
        # and runs what the folder's own .codex/config.toml says, outside the sandbox (checked 2026-12-06; `exec` doesn't).
        # The process runs in cwd, so the thread does.
        common = {"sandbox": "workspace-write", "approvalPolicy": "never", "developerInstructions": instructions, **({"model": model} if model else {})}
        if alone: common = {**common, "sandbox": "read-only", "ephemeral": True, "environments": []}   # no machine at all: no tool of Codex's has one to act on
        th = await (rpc.call("thread/resume", {**common, "threadId": resume, "excludeTurns": True}) if resume else rpc.call("thread/start", common))
        thread = th["thread"]["id"]
        lines.append(json.dumps({"type": "thread.started", "thread_id": thread}))
        turn = (await rpc.call("turn/start", {"threadId": thread, "input": [{"type": "text", "text": brief}],
                                              "effort": effort if effort in EFFORTS else "medium"}))["turn"]["id"]
        async def steer(i, text):
            await rpc.call("turn/steer", {"threadId": thread, "expectedTurnId": turn, "input": [{"type": "text", "text": text}]}, timeout=None)
            live.took(i)
            with contextlib.suppress(RuntimeError): again()   # its time ran out this moment: taken all the same
        async def write(i, text):
            t = asyncio.create_task(steer(i, text)); steers.add(t)   # kept: an answer that's slow to come still counts
            await asyncio.wait({t}, timeout=STEER_S)
            return t.done() and not t.cancelled() and not t.exception()
        if not over.is_set(): live.open(write)
        await over.wait()
    reader, worker = asyncio.create_task(rpc.pump(on)), asyncio.create_task(work())
    try:
        await asyncio.wait({reader, worker}, return_when=asyncio.FIRST_COMPLETED)   # the reader first: the program died
        if worker.done(): worker.result()
    except (RuntimeError, ConnectionError, asyncio.TimeoutError) as e: lines.append(json.dumps({"type": "error", "message": str(e) or "Codex didn't start."}))
    finally:
        live.close(); worker.cancel()
        await asyncio.shield(rpc.disconnect())
        await asyncio.wait({reader}, timeout=2)   # to the stream's end: a steer answered as the turn ended is counted
        for t in (reader, *steers): t.cancel()    # a steer still open has nobody left to answer it
        await asyncio.gather(reader, worker, *steers, return_exceptions=True)


async def run(brief, cwd, effort="medium", model=None, instructions="", h=None, timeout=1800, resume=None, live=None, folder=None):
    """One worker, start to finish: {"status", "summary", "tools", "usage", "session"}. Cancelling it stops the Codex
    process. resume: a follow-up (brief) to the worker whose thread that is. live (worker_live.Live): its steps go there,
    and messages sent there reach it at its next step; each gives it another `timeout` from when it took it (run_live). It
    runs at the lowest priority with the person's saved keys in its environment and their names in its instructions
    (keys.py); its stderr, steps, summary and tool errors are redacted. On a hosted Lotus it runs as the worker user
    (keys.worker), in its own Codex home with today's config.toml copied in (worker_config). folder: a job for a stranger's
    room (alone): an empty folder instead of `cwd`, none of their keys, and no follow-up (resume)."""
    if folder and (resume or not live): raise ValueError("a job for a stranger's room is one live run")   # never the ordinary worker instead
    os.makedirs(LOGS, exist_ok=True)
    h = h or home()
    if not os.path.exists(os.path.join(h, "config.toml")):   # never listed yet: no apps at all, rather than all of them
        os.makedirs(h, exist_ok=True)
        with open(os.path.join(h, "config.toml"), "w") as f: f.write(config([]))
    store, instructions = keys.load(), instructions if folder else keys.with_rules(instructions)
    worker_config(h)
    args = server_command(alone(h) if folder else None) if live else command(brief, cwd, effort, model, instructions, resume)
    job, e = secrets.token_hex(6), env(h)
    if sys.platform.startswith("linux"): e["LOTUS_SIGNIN_JOB"] = job   # its sandbox there ends what a command leaves running (screen.signin_cli)
    p = await asyncio.create_subprocess_exec(*keys.lowest([*keys.GIVES_WAY, *args] if folder else args), cwd=folder or cwd, stdin=asyncio.subprocess.PIPE if live else asyncio.subprocess.DEVNULL,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=1 << 24,
                                             **(keys.bare_worker(apart(folder, h), folder) if folder else keys.worker(e, store)))
    lines, rpc = [], Rpc(p)
    async def read(clock):
        async def out():
            while line := await p.stdout.readline(): lines.append(line.decode("utf-8", "replace"))
        again = lambda: clock.reschedule(asyncio.get_running_loop().time() + timeout)
        await asyncio.gather(run_live(rpc, lines, live, store, brief, effort, model, instructions, resume, again, bool(folder)) if live else out(),
                             keys.drain(p.stderr, os.path.join(LOGS, "codex-workers.log"), store))
        await p.wait()
    try:
        async with asyncio.timeout(timeout) as clock: await read(clock)
    except asyncio.TimeoutError:
        await rpc.disconnect(); lines.append(json.dumps({"type": "error", "message": f"stopped after {timeout // 60} minutes"}))
    except asyncio.CancelledError:
        await asyncio.shield(rpc.disconnect())
        raise
    finally:
        import screen   # here: the image is built with this file before screen.py is in it (cloud/Dockerfile)
        screen.end_job(job)
    status, summary, tools, usage, tid = digest(lines)
    tools = [{**t, "error": keys.redact(t["error"], store)} if t.get("error") else t for t in tools]
    return {"status": status, "summary": keys.redact(summary, store), "tools": tools, "usage": usage, "session": tid}


def main(argv=None):
    argv = argv or sys.argv[1:]
    if argv[:1] == ["apps"]:
        apps = list_apps()
        for a in apps:
            if a.get("isAccessible"):
                g = group_of(a)
                print(f"  {'✓ ' + g if g else '✗ not allowed':16} {a['name']}  ({a['id']})")
        ok = configure(apps)
        print(f"{len(ok)} allowed; config written to {os.path.join(home(), 'config.toml')}")
    elif argv[:1] == ["run"] and len(argv) > 1:
        print(json.dumps(asyncio.run(run(argv[1], os.getcwd(), effort="low")), indent=1))
    else: print(__doc__)


if __name__ == "__main__":
    main()
