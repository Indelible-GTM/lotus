"""Claude workers: a task from the room, run by Anthropic's own `claude` program (unmodified, as the person installed it)
with the person's own Claude sign-in and the claude.ai connectors their account has (Gmail, Calendar, Drive, Slack,
...), limited to an allowlist. With LOTUS_BRAIN=claude this is what a worker is (claude_brain.ClaudeSession.work); a
Claude account is then all Lotus needs, and nothing of it runs through the Agent SDK.

One Claude home per install: LOTUS_CLAUDE_HOME (a hosted Lotus keeps it on its volume) becomes CLAUDE_CONFIG_DIR, else
the machine's own ~/.claude. One sign-in (`claude auth login`), shared by the brain and the workers.

The allowlist. A Claude account can have connectors Lotus should never touch (payments, a bank, a shop). `claude mcp list`
names every connector with its address; configure() keeps those on ALLOW (codex_worker.GROUPS's kinds: mail, calendar,
documents, chat, notes, CRM, tasks), matched by the address of the provider's own server or by exact name, never by
part of a name, and writes the rest down. A worker then runs with:
  - every other connector denied by name (`deniedMcpServers` in --settings: Claude Code doesn't load them, so their
    tools never reach the worker; checked 2026-12-03 with Claude Code 2.1.333), and
  - a PreToolUse hook (GUARD: a few lines of Python, no imports beyond json and sys, so ~10 ms a call) that refuses any
    MCP tool outside the allowed servers, so a connector added since the last listing is refused, not used.
Before the first listing a worker runs with no connectors at all (--strict-mcp-config), never with all of them.
LOTUS_CLAUDE_APPS adds names (comma-separated), LOTUS_CLAUDE_APPS_DENY takes them out.

Standard library only: wizard.py and service.py use it before (or without) the venv.

    python3 claude_worker.py apps            # the account's connectors, and which ones workers may use
    python3 claude_worker.py run "brief"     # one worker, here (keep it to reads: it acts for real)
"""
import asyncio, contextlib, json, os, re, shutil, subprocess, sys, threading, time, uuid
from urllib.parse import urlparse
import codex_worker   # GROUPS: the same kinds of connector, by ChatGPT's names
import keys           # the person's saved keys (by name), and the lowest priority for everything run here
import roomy          # its guard is no job: the memory limit leaves it alone
import tools          # the person's own switch (data/apps-allowed.json) and the apps that stay off

HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(HERE, "logs")
SETTINGS = codex_worker.SETTINGS["claude"]
# The providers' own servers (what `claude mcp list` shows for each claude.ai connector), by host: matched first, so a
# look-alike name can't stand in for them, and a second account of the same app ("Gmail 1a2b3c4d") is matched too.
HOSTS = {
    "gmailmcp.googleapis.com": "mail", "calendarmcp.googleapis.com": "calendar", "drivemcp.googleapis.com": "documents",
    "docsmcp.googleapis.com": "documents", "sheetsmcp.googleapis.com": "documents", "slidesmcp.googleapis.com": "documents",
    "mcp.slack.com": "chat", "mcp.notion.com": "notes", "api.fireflies.ai": "notes", "mcp.linear.app": "tasks",
    "mcp.atlassian.com": "tasks", "mcp.asana.com": "tasks", "mcp.hubspot.com": "crm", "mcp.attio.com": "crm",
}
# Names exactly as Claude's connector directory has them, beyond codex_worker.GROUPS's (which are ChatGPT's).
NAMES = {"mail": ["Microsoft 365"]}
ENV_OFF = ("ANTHROPIC_BASE_URL",)   # a login of the person's own, never a proxy in between


def home():
    """The install's Claude home (CLAUDE_CONFIG_DIR), or None for the machine's own ~/.claude."""
    h = os.environ.get("LOTUS_CLAUDE_HOME")
    return os.path.expanduser(h) if h else None


def claude_bin():
    """LOTUS_CLAUDE_BIN, else a copy in bin/, else the PATH's, else the copy Anthropic ships inside its Python Agent SDK
    package in this venv (the same program, as Anthropic built it; only the program is used, never the SDK)."""
    for c in (os.environ.get("LOTUS_CLAUDE_BIN"), os.path.join(HERE, "bin", "claude")):
        if c and os.path.exists(c): return c
    if c := shutil.which("claude"): return c
    import importlib.util
    with contextlib.suppress(ImportError, ValueError):
        spec = importlib.util.find_spec("claude_agent_sdk")   # finds the package without running it
        c = spec and spec.origin and os.path.join(os.path.dirname(spec.origin), "_bundled", "claude")
        if c and os.path.exists(c): return c
    return None


def env(h=None):
    """The environment `claude` runs in: this one, with the install's Claude home, tool search on (a worker loads a
    connector's tools only when it needs them) and the hour-long prompt cache."""
    h = h or home()
    e = {k: v for k, v in os.environ.items() if k not in ENV_OFF}
    if h:
        os.makedirs(h, mode=0o700, exist_ok=True)
        e["CLAUDE_CONFIG_DIR"] = h
    return {**e, "ENABLE_TOOL_SEARCH": "true", "ENABLE_PROMPT_CACHING_1H": "1"}


def apart(folder, h=None):
    """The environment of a `claude` with the person's sign-in and nothing else of theirs (guest.py: its session and its workers):
    keys.bare's, with `folder`, an empty one, as its config folder. The program tells the model the email in the account record
    there, and fetches a record that's missing or old, so this one has the ids, a blank email and a date that never gets old. The
    sign-in stays where it is: the program reads it there, and writes a renewed one back there under the lock every other program
    of theirs takes (tests/test_guest_claude.py, 2.1.333): on a hosted Lotus, the one folder in memory they all share (cloud/seal.py). HOME stays theirs where the program finds the sign-in by it: its default
    place, and a Mac's Keychain (with another HOME, macOS asks the person to reset theirs)."""
    theirs, record = h or home() or os.environ.get("CLAUDE_CONFIG_DIR") or "", {}   # "": the program's own default place
    with contextlib.suppress(OSError, ValueError, AttributeError):
        with open(os.path.join(theirs or os.path.expanduser("~"), ".claude.json")) as f: record = json.load(f).get("oauthAccount") or {}
    with open(os.path.join(folder, ".claude.json"), "w") as f:
        json.dump({"hasCompletedOnboarding": True, "oauthAccount": {
            **{k: record.get(k) for k in ("accountUuid", "organizationUuid", "billingType", "accountCreatedAt", "subscriptionCreatedAt")},
            "ccOnboardingFlags": {}, "emailAddress": "", "profileFetchedAt": 32503680000000}}, f)   # the year 3000
    return {**keys.bare(folder, claude_bin(), ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")), "ENABLE_TOOL_SEARCH": "true", "ENABLE_PROMPT_CACHING_1H": "1",
            **({"HOME": os.path.expanduser("~")} if sys.platform == "darwin" or not theirs else {}), "CLAUDE_CONFIG_DIR": folder, "CLAUDE_SECURESTORAGE_CONFIG_DIR": os.environ.get("CLAUDE_SECURESTORAGE_CONFIG_DIR") or theirs, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}


def status(h=None):
    """`claude auth status` in the install's home: {"signed_in", "method", "email", "org"}; signed_in is False when it can't
    tell. org: the Claude organization it signed in to (one email can have several, each with its own connectors)."""
    cli = claude_bin()
    unknown = {"signed_in": False, "method": None, "email": None, "org": None}
    if not cli: return {**unknown, "error": "claude isn't installed"}
    try:
        r = subprocess.run(keys.lowest([cli, "auth", "status"]), capture_output=True, text=True, timeout=30, env=env(h), stdin=subprocess.DEVNULL)
        st = json.loads(r.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {**unknown, "error": str(e)[:200]}
    # An answer without loggedIn isn't "signed out": the program was killed or fell over (no memory to start node on a
    # busy 2 GB machine, say) and printed nothing. Read as signed out, the health check would tell a signed-in person
    # their sign-in "needs renewing" (cloud/health.py treats an error as "couldn't tell"). Signed out, it prints
    # {"loggedIn": false, ...} and exits 1 (checked Dec 5 with an empty config home).
    if not isinstance(st, dict) or "loggedIn" not in st:
        return {**unknown, "error": f"no answer from `claude auth status` (exit {r.returncode}): {(r.stderr or '').strip()[:160]}"}
    return {"signed_in": bool(st.get("loggedIn")), "method": st.get("authMethod"),
            "email": st.get("email") or (st.get("account") or {}).get("email"), "org": st.get("orgName")}


# ---------------------------------------------------------------- the allowlist

def parse_list(text):
    """`claude mcp list`'s lines as [{"name", "url", "status"}] (status: connected, needs-auth, failed, other)."""
    out = []
    for line in text.splitlines():
        head, sep, st = line.rpartition(" - ")
        name, colon, where = head.partition(": ")
        if not (sep and colon and name.strip()): continue
        st = st.lower()
        out.append({"name": name.strip(), "url": where.split(" (")[0].strip(),
                    "status": "connected" if "connected" in st and "fail" not in st else "needs-auth" if "auth" in st
                    else "failed" if "fail" in st else st.strip()})
    return out


LISTING = threading.Lock()   # one at a time: each starts every connector, and two at once froze a 2 GB machine (Dec 4)


def list_connectors(h=None, timeout=45, deny=()):
    """Every MCP server the signed-in `claude` would load, from `claude mcp list` (no model call; about 7 s), with the
    servers named in `deny` turned off first."""
    cli = claude_bin()
    if not cli: raise FileNotFoundError("claude isn't installed")
    off = ["--settings", json.dumps({"deniedMcpServers": [{"serverName": n} for n in sorted(deny)]})] if deny else []
    with LISTING:
        r = subprocess.run(keys.lowest([cli, *off, "mcp", "list"]), capture_output=True, text=True, timeout=timeout, env=env(h),
                           stdin=subprocess.DEVNULL)
    return parse_list(r.stdout)


def host(c): return (urlparse(c.get("url") or "").hostname or "").lower()


def list_all(h=None):
    """The account's connectors, including any a duplicate hides. Claude Code keeps one server per address, and a
    plugin's copy of an app wins over the account's own connector. Plugins synced from the account bring their own
    Gmail, Drive and Calendar (Dec 4: a hosted Lotus listed no claude.ai Gmail, Drive or Calendar, only the
    small-business plugin's). Lotus uses the account's connectors, which work on any machine without a sign-in of their
    own. So a server that isn't the account's, on a provider's own address (HOSTS), is turned off and the list asked
    again, and the connector it hid shows. Workers then deny the copy (settings), as they deny everything not allowed."""
    found = list_connectors(h)
    mine = {host(c) for c in found if c["name"].startswith("claude.ai ")}   # addresses the account's own already show on
    shadows = {c["name"] for c in found if not c["name"].startswith("claude.ai ") and host(c) in HOSTS and host(c) not in mine}
    if not shadows: return found
    again = list_connectors(h, deny=shadows)
    seen = {c["name"] for c in again}
    return again + [c for c in found if c["name"] in shadows and c["name"] not in seen]


def bare(name):
    """A claude.ai connector's own name: "claude.ai Gmail 1a2b3c4d" is "Gmail"."""
    n = name[len("claude.ai "):] if name.startswith("claude.ai ") else name
    return re.sub(r" [0-9a-f]{8}$", "", n).strip()


def kind_of(c, on=None):
    """The kind a connector is allowed as, or None. Only claude.ai connectors (the account's own), by the provider's
    server or the exact name; a server from this machine's own settings or a plugin is never a worker's."""
    name = c.get("name", "")
    keys = {name.casefold(), bare(name).casefold()}
    if tools.stay_off(bare(name)): return None   # moves money or buys things: never, whoever asks
    if keys & codex_worker._names("LOTUS_CLAUDE_APPS_DENY"): return None
    if keys & codex_worker._names("LOTUS_CLAUDE_APPS"): return "extra"
    if not name.startswith("claude.ai "): return None
    if host(c) in HOSTS: return HOSTS[host(c)]
    n = bare(name).casefold()
    for g, (_, names) in codex_worker.GROUPS.items():
        if n in {x.casefold() for x in names + NAMES.get(g, [])}: return g
    # one the person switched on (an account connector they've connected, never a server set up on this machine)
    return "extra" if n in (tools.switched_on() if on is None else on) and c.get("status") == "connected" else None




def record(h=None):
    """Where configure() keeps what it found: in the install's Claude home, or logs/ beside the code when Lotus uses the
    machine's own ~/.claude (never written into that)."""
    h = h or home()
    return os.path.join(h, "lotus-connectors.json") if h else os.path.join(LOGS, "claude-connectors.json")


def configure(found=None, h=None):
    """Lists the account's connectors (unless given) and writes what workers may use: {"at", "apps": [{"name", "kind", "status"}], "denied": [names]} (record()). Returns the allowed ones."""
    if found is None: found = list_all(h)
    prev = configured(h)
    if prev and prev.get("apps") and not any(c["name"].startswith("claude.ai ") for c in found):
        # none of the account's own apps: a listing that went wrong (signed out, the wrong Claude home) far more often than
        # someone disconnecting every one. Keeping the last good list beats locking Lotus out of all of them.
        print("claude_worker: the listing found none of the account's apps; keeping the last one", file=sys.stderr, flush=True)
        rec = {**prev, "at": time.time()}   # dated now, so it isn't listed again on every look
    else:
        on = tools.switched_on()   # once per listing
        ok = [{"name": c["name"], "kind": k, "status": c["status"]} for c in found if (k := kind_of(c, on))]
        names = {a["name"] for a in ok}
        rec = {"at": time.time(), "apps": ok, "denied": [c["name"] for c in found if c["name"] not in names],
               "found": found}   # so a switch can rebuild this without listing again (reconfigure)
    path = record(h)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f: json.dump(rec, f, indent=1)
    os.replace(path + ".tmp", path)
    return rec["apps"]


def configured(h=None):
    """What configure() last found, or None."""
    try:
        with open(record(h)) as f: return json.load(f)
    except (OSError, ValueError): return None


def reconfigure(h=None):
    """configure() again from the last listing (after the person switches an app on or off). False with none yet."""
    seen = configured(h)
    if not seen or "found" not in seen: return False
    configure(seen["found"], h=h)
    return True


# ---------------------------------------------------------------- a worker

MODELS = ("haiku", "sonnet", "opus")
# A worker that ended its turn with commands or helpers of its own still running (a wait, a build) goes on when they finish,
# so it stays reachable until they have, and this long after: the turn that follows begins at once, if there is one.
IDLE_S = 2
# The PreToolUse hook (argv[1]: the allowed servers, comma-separated; stdin: the call): an MCP tool passes only if its
# server is one of them; anything else gets a deny.
GUARD = ("import json,sys; ok=set(sys.argv[1].split(','))-{'','-'}; d=json.load(sys.stdin); n=str(d.get('tool_name') or ''); "
         "s=n[5:].split('__',1)[0] if n.startswith('mcp__') else None; "
         "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', "
         "'permissionDecisionReason': \"Lotus's workers may use only the person's mail, calendar, documents, chat, notes, CRM "
         "and task connectors; this one isn't on that list.\"}}) if s is not None and s not in ok else '')")


def failed(result):
    """A stream-json result that reports an error rather than an answer."""
    return bool(result.get("is_error")) or str(result.get("subtype", "")).startswith("error")


def settings(seen):
    """--settings for a worker: the connectors not allowed, denied by name, and the guard on every tool call."""
    allowed = sorted({tools.server_key(a["name"]) for a in (seen or {}).get("apps", [])})
    guard = roomy.hook([shutil.which("python3") or sys.executable, "-I", "-c", GUARD, ",".join(allowed) or "-"])
    # The allowed connectors' tools are allowed outright, so auto mode's classifier never refuses a send the person asked
    # for (a worker has nobody to ask: --permission-prompts none). Lotus's own rules are the gate. Nothing else widens.
    return {"deniedMcpServers": [{"serverName": n} for n in (seen or {}).get("denied", [])],
            "permissions": {"allow": [f"mcp__{s}" for s in allowed]},
            "hooks": {"PreToolUse": [{"matcher": "mcp__.*", "hooks": [{"type": "command", "command": guard}]}]}}


# In a stranger's room (guest.py), the program's own tools: a search (by Anthropic, never from this machine), and finding an app's tools.
ALONE = ("WebSearch", "ToolSearch")
# ...and what keeps the words it's sent only words: "@/a/file" in a turn is read into it whatever tools there are, unless --settings
# denies Read (--disallowedTools doesn't: 2.1.333, tests/test_guest_claude.py), and a turn that's "/a-command" runs without this option.
DENY, NO_COMMANDS = ["Read"], "--disable-slash-commands"
NO_MCP = ["--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}']   # none of the account's connectors
SHUT = ["--setting-sources", "", NO_COMMANDS, "--permission-mode", "dontAsk", "--no-session-persistence"]   # nothing of theirs read, nothing saved, nothing asked: alone(), about.command
ALONE_GUARD = ("import json,sys; ok=set(sys.argv[1].split(','))-{'','-'}; d=json.load(sys.stdin); n=str(d.get('tool_name') or ''); "
               "k=n[5:].split('__',1)[0] if n.startswith('mcp__') else n; "
               "print('' if k in ok else json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', "
               "'permissionDecisionReason': \"In someone else's room, only the person's connected apps.\"}}))")


def alone(model, instructions, seen):
    """command(), for a job asked for in a stranger's room (guest.py): the person's connected apps, and not their machine. Only what's
    on the list is there: ALONE, and the tools of the apps workers may use. No file, shell, page fetch or helper of the program's
    (a new one in a later version isn't on the list either), nothing of their settings or folder, nothing saved."""
    s, servers = settings(seen), sorted({tools.server_key(a["name"]) for a in (seen or {}).get("apps", [])})
    guard = roomy.hook([shutil.which("python3") or sys.executable, "-I", "-c", ALONE_GUARD, ",".join([*ALONE, *servers])])
    s = {**s, "permissions": {"allow": [*ALONE, *(f"mcp__{x}" for x in servers)], "deny": DENY},
         "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": guard}]}]}}
    return [claude_bin() or "claude", "-p", "--input-format", "stream-json", "--replay-user-messages", "--output-format", "stream-json", "--verbose",
            "--model", model if model in MODELS else "opus", "--tools", ",".join(ALONE), "--settings", json.dumps(s),
            *(NO_MCP if seen is None else []), *SHUT, "--system-prompt", instructions]


def command(cwd, model="opus", instructions="", seen=None, resume=None, live=False):
    """The worker's `claude -p` command line (the brief goes in on stdin). Auto mode: Claude Code's classifier approves
    or blocks each action, and anything that would wait for a person is refused (--permission-prompts none). resume: a
    follow-up to that worker's session, under today's allowlist (seen), not the one it started with. live: stdin takes
    messages while it works, and each is echoed back once the worker has it."""
    args = [claude_bin() or "claude", "-p", *(["--input-format", "stream-json", "--replay-user-messages"] if live else []),
            "--output-format", "stream-json", "--verbose",
            "--model", model if model in MODELS else "opus", "--permission-mode", "auto", "--permission-prompts", "none",
            "--setting-sources", "user", "--disable-slash-commands", "--add-dir", cwd]
    if seen is None: args += NO_MCP   # not listed yet: none, not all
    else: args += ["--settings", json.dumps(settings(seen))]
    if instructions: args += ["--append-system-prompt", instructions]
    if resume: args += ["--resume", resume]
    return args


# What `claude` says when its sign-in is gone or dead (Dec 4: "Not logged in · Please run /login"), and what the room and a
# teammate's room are told instead: the person can act on it.
SIGNED_OUT = re.compile(r"not logged in|please run /login|oauth token (?:has )?expired|invalid_grant", re.I)
RENEW = ("Lotus's Claude sign-in has stopped working on this machine, so no worker can start: sign in to Claude again "
         "(on a hosted Lotus, from the account page).")


def background_of(m):
    """What `claude` says is running in the background, if this message says so, else None. Its own watchers (ambient) aren't
    the worker's work."""
    if m.get("type") != "system" or m.get("subtype") != "background_tasks_changed": return None
    return [t for t in m.get("tasks") or [] if not t.get("ambient")]


def echoed(m):
    """The program took a message of ours (not its own notice that a command ended)."""
    return m.get("type") == "user" and bool(m.get("isReplay")) and (m.get("origin") or {}).get("kind") != "task-notification"


def digest(lines):
    """What a worker's stream-json says: (status, summary, tools used, usage, its session id for a follow-up). With messages
    to it, the summary is every turn's report. A turn it began by itself, when its background work ended, replaces what it
    said as it left that running ("started, waiting"), but never an answer to a message. Cut off in a turn after its
    report, it failed: nobody knows how that one went."""
    tools, results, err, sid, background = [], [], None, None, []   # results: [its result, only "started, waiting"?]
    briefed = told = answers = in_turn = False                      # answers: this turn took a message (after the brief)
    for line in lines:
        try: m = json.loads(line)
        except ValueError: continue
        if m.get("type") == "assistant" and not m.get("parent_tool_use_id"):
            if results and not in_turn: results = [r for r in results if not r[1]]   # it went on by itself
            in_turn = True
            for b in (m.get("message") or {}).get("content") or []:
                if b.get("type") == "tool_use" and str(b.get("name", "")).startswith("mcp__"): tools.append(b["name"])
        elif echoed(m):
            if briefed: told = answers = True
            briefed = in_turn = True
        elif (now := background_of(m)) is not None: background = now
        elif m.get("type") == "result": results.append((m, bool(background) and not answers)); in_turn = answers = False
        elif m.get("type") == "error": err = str(m.get("message") or m)[:300]
        sid = m.get("session_id") or sid
    last = results[-1][0] if results and not in_turn else {}
    text, usage = str(last.get("result") or "").strip(), last.get("usage")
    if not last: status, end = "failed", RENEW if err and SIGNED_OUT.search(err) else err or "It ended without a report."
    elif failed(last): status, end = "failed", RENEW if SIGNED_OUT.search(text) else text or str(last.get("subtype"))
    else: status, end = "completed", text or "It finished without a report."
    before = [t for r, _ in (results[:-1] if last else results) if (t := str(r.get("result") or "").strip())] if told else []
    return status, "\n\n".join(before + [end]), tools, usage, sid


def worker_account(h=None):
    """Whose account it is (.claude.json's oauthAccount), copied from the brain's Claude home into the worker's when they
    differ: the sign-in itself is shared (cloud/seal.py), but after signing in to another account the worker's home would
    still name the old one. Nothing else of either file moves. Only where workers have a user of their own."""
    own = keys.worker_homes()
    if not own or not os.path.isdir(own["claude"]): return
    mine, theirs = os.path.join(h or os.path.expanduser("~"), ".claude.json"), os.path.join(own["claude"], ".claude.json")
    def read(fn, path):
        try: obj = json.loads(fn(path))
        except (OSError, ValueError): return {}
        return obj if isinstance(obj, dict) else {}
    def plain(path):
        with open(path) as f: return f.read()
    who, have = read(plain, mine).get("oauthAccount"), read(keys.read_text, theirs)
    if not who or have.get("oauthAccount") == who: return
    u = keys.as_worker()
    keys.place(theirs, json.dumps({**have, "oauthAccount": who}), 0o600, (u["user"], u["group"]))


def in_words(name, inp):
    """One tool call as a step anyone can follow, or None for the program's own housekeeping."""
    inp = inp if isinstance(inp, dict) else {}
    get = lambda *ks: next((str(inp[k]) for k in ks if inp.get(k)), "")
    if name == "Bash": return "ran a command: " + get("description", "command")
    if name == "WebSearch": return "searched the web for " + get("query")
    if name == "WebFetch": return "read the page " + get("url")
    if name in ("Read", "Edit", "Write", "NotebookEdit"):
        return {"Read": "read", "Write": "wrote"}.get(name, "edited") + " the file " + os.path.basename(get("file_path", "notebook_path"))
    if name in ("Grep", "Glob"): return "searched files for " + get("pattern")
    if name in ("Agent", "Task"): return "asked a helper: " + get("description")
    server, tool = tools.mcp_parts(name)
    if server: return f"used {server.removeprefix('claude_ai_')}: {tool}".replace("_", " ")
    return None if name in ("ToolSearch", "TodoWrite") else f"used {name}"


def steps(m):
    """What one stream-json message shows the worker itself doing (not a helper of its), in plain words."""
    if m.get("type") != "assistant" or m.get("parent_tool_use_id"): return
    for b in (m.get("message") or {}).get("content") or []:
        if b.get("type") == "text" and b.get("text", "").strip(): yield "it wrote: " + b["text"]
        elif b.get("type") == "tool_use" and (s := in_words(str(b.get("name", "")), b.get("input"))): yield s


async def run(brief, cwd, model="opus", instructions="", h=None, timeout=1800, resume=None, live=None, folder=None):
    """One worker, start to finish: {"status", "summary", "tools", "usage", "session"}. Cancelling it stops the process.
    resume: a follow-up (brief) to the worker whose session that is. live (worker_live.Live): its steps go there, and
    messages sent there reach it at its next step; each gives it another `timeout` from when it took it. It runs at the
    lowest priority with the person's saved keys in its environment and their names in its instructions (keys.py); its
    stderr, steps and summary are redacted. On a hosted Lotus it runs as the worker user, with a Claude home of its own
    (keys.worker, keys.worker_homes). folder: a job for a stranger's room (alone): an empty folder instead of `cwd`, none
    of their keys, and no follow-up (resume)."""
    if folder and (resume or not live): raise ValueError("a job for a stranger's room is one live run")   # never the ordinary worker instead
    os.makedirs(LOGS, exist_ok=True)
    h = h or home()
    store = keys.load()
    worker_account(h)
    args = alone(model, instructions, configured(h)) if folder else command(cwd, model, keys.with_rules(instructions), configured(h), resume, bool(live))
    p = await asyncio.create_subprocess_exec(*keys.lowest([*keys.GIVES_WAY, *args] if folder else args), cwd=folder or cwd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.PIPE, limit=1 << 24,
                                             **(keys.bare_worker(apart(folder, h), folder) if folder else keys.worker(env(h), store)))
    lines, background, idle, ended, closer = [], [], False, False, None   # ended: background work did, in this turn
    async def tell(i, text):
        p.stdin.write((json.dumps({"type": "user", "uuid": i, "message": {"role": "user", "content": text}}) + "\n").encode())
        return True
    def let_go():
        live.close(); p.stdin.close()   # it still does what it was sent before this, and waits for its background work
    def close_in(s):
        nonlocal closer
        if closer: closer.cancel()
        closer = asyncio.get_running_loop().call_later(s, let_go) if s else None
    def follow(line, clock):
        """One line of a live worker's: its steps, the messages it has taken, and when it's done. Never awaits, so no
        message can land between the check that it has them all and the close. False: a tool's answer, which digest
        doesn't read and which can be megabytes."""
        nonlocal background, idle, ended
        try: m = json.loads(line)
        except ValueError: return False
        t = m.get("type")
        for s in steps(m): live.step(s, store)
        if echoed(m) and live.took(m.get("uuid")): clock.reschedule(asyncio.get_running_loop().time() + timeout)
        if (now := background_of(m)) is not None:
            ended, background = ended or len(now) < len(background), now
            if idle and not now: close_in(IDLE_S)
        elif t == "result":
            if live.finished_turn() and not background: close_in(IDLE_S) if ended else let_go()   # what ended in this turn may still start another
            idle, ended = True, False
        elif (t in ("assistant", "user") and not m.get("parent_tool_use_id")) or (t == "system" and m.get("subtype") == "init"):
            idle = False; close_in(0)   # a turn: init comes as it begins, its first words maybe much later
        return t != "user" or echoed(m)
    async def read(clock):
        async def out():
            while line := await p.stdout.readline():
                line = line.decode("utf-8", "replace")
                if not live or follow(line, clock): lines.append(line)
        await asyncio.gather(out(), keys.drain(p.stderr, os.path.join(LOGS, "claude-workers.log"), store))
        await p.wait()
    async def stop():
        with contextlib.suppress(ProcessLookupError):
            p.terminate()
            try: await asyncio.wait_for(p.wait(), 5)
            except asyncio.TimeoutError: p.kill(); await p.wait()
    try:
        if live: await tell(str(uuid.uuid4()), brief); live.open(tell)
        else: p.stdin.write(brief.encode()); p.stdin.close()
        async with asyncio.timeout(timeout) as clock: await read(clock)
    except asyncio.TimeoutError:
        await stop(); lines.append(json.dumps({"type": "error", "message": f"stopped after {timeout // 60} minutes"}))
    except asyncio.CancelledError:
        await asyncio.shield(stop())
        raise
    finally:
        close_in(0)
        if live: live.close()
    status_, summary, tools, usage, sid = digest(lines)
    return {"status": status_, "summary": keys.redact(summary, store), "tools": tools, "usage": usage, "session": sid}


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if argv[:1] == ["apps"]:
        found = list_connectors()
        for c in found:
            k = kind_of(c)
            print(f"  {'✓ ' + k if k else '✗ not allowed':16} {c['name']}  ({c['status']}, {c['url']})")
        ok = configure(found)
        print(f"{len(ok)} allowed")
    elif argv[:1] == ["run"] and len(argv) > 1:
        print(json.dumps(asyncio.run(run(argv[1], os.getcwd(), model="sonnet")), indent=1))
    else: print(__doc__)


if __name__ == "__main__":
    main()
