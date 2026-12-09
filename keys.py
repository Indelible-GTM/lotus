"""Keys and connections a person gives their Lotus (an API key, or a server's address and password), kept on their own
machine and handed to the workers' environment by name (docs/managed.md, "Keys, sign-ins and the screen").

    data/keys.json   {connection: {"fields": {ENV_NAME: value}, "at": epoch}}

A connection is what the person thinks of as one thing ("homeserver": HOMESERVER_URL and HOMESERVER_PASSWORD), so
listing and deleting work on it whole. Each name belongs to one connection: saved again under another, it moves there.

On a hosted Lotus the file is a link into memory, sealed on the volume by cloud/seal.py as the sign-ins are, so it is
written through the link (save); on a Mac it is a plain file only its owner can read. It is written only from
signin.py's jobs (the person's own page, through Lotus ID). A value never goes to a log, a transcript, the brain or Lotus
ID's database: workers get the values as environment variables (worker_env), and their instructions (rules) and
everything else get the names only. What a worker writes back is redacted (redact) before anyone reads it.

Workers also run at the lowest priority (lowest): Lotus's voice always wins the CPU. On a hosted Lotus they run as their
own user (as_worker), with HOME and their CLIs' homes of their own (worker_homes): what is Lotus's and the host's
(lotus.env, the device token, the seal's key, the brain's own config) is root's alone, and they can't read it.

Standard library only (codex_worker.py, and so wizard.py, import it before the venv exists).
"""
import json, os, re, shutil, stat, tempfile, threading, time
import roomy

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, "data", "keys.json")
SHARED_FILE = os.path.join(HERE, "data", "shared-keys.json")   # a hosted Lotus's shared keys (the host's), by name only
COMMANDS = os.path.join(HERE, "commands")                        # `lotus` (screen.py), on every worker's PATH

CONNECTION = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{1,63}")
# Names a key may not take: the ones that run the machine, and the ones that would change how Lotus or its programs
# sign in (an ANTHROPIC_* would switch `claude -p` off the person's own sign-in).
RESERVED = re.compile(r"(PATH|HOME|SHELL|USER|LOGNAME|PWD|TMPDIR|TERM|LANG|BROWSER|PYTHON\w*|"
                      r"(LD|DYLD|NODE|NPM|PIP|XDG|LOTUS|JARVIS|CLAUDE|ANTHROPIC|CODEX|FLY)_\w*)")
# Until Dec 2026 a person could save a Cartesia key of their own for Lotus's voice, here. Nothing uses it now, so a hosted Lotus empties it
# (forget_voice). cloud/seal.py still lists the file, or its sealed copy would stay on the disk.
VOICE_FILE = os.path.join(HERE, "data", "voice-key.json")
VOICE = "lotus-voice"   # what that key was called: an older page may still send one, and it must never become a worker's
VALUE_MAX = 16 * 1024   # Lotus ID refuses anything longer before it reaches here
FIELDS_MAX = 20
REDACT_MIN = 4          # shorter values aren't looked for in text (they'd match ordinary words)

# The claude program opens a file that a turn's text names as @/path, with no tool call, so no guard is asked. Names, emails,
# calendar titles and other people's machines all put text in a turn. Here, as every program that starts claude has this module:
# the day's session, calls, workers and the Agent SDK's all run in this environment (2026-12-06, shown on 2.1.333).
os.environ["CLAUDE_CODE_DISABLE_FILE_MENTIONS"] = "1"

# The keys a host lends every hosted Lotus (its LOTUS_CLOUD_SHARED_KEYS default): Lotus's own, never a worker's
SHARED_DEFAULT = ("DEEPGRAM_API_KEY", "OPENAI_API_KEY", "TYPESAFE_API_KEY")
OWN_SECRET = re.compile(r"(LOTUS|JARVIS)_\w*(KEY|TOKEN|SECRET)\w*")   # Lotus's own (a board key, a device token)

LOCK = threading.Lock()   # signin.py answers each job on its own thread


def allowed(name):
    return bool(ENV_NAME.fullmatch(name or "")) and not RESERVED.fullmatch(name)


def load():
    """The store, or {} (none yet, or unreadable)."""
    try:
        with open(FILE) as f: store = json.load(f)
    except (OSError, ValueError): return {}
    if not isinstance(store, dict): return {}
    return {c: v for c, v in store.items() if isinstance(v, dict) and isinstance(v.get("fields"), dict)}


def write(path, obj):
    """JSON, atomically, where the file really is (through a link), 0600."""
    path = os.path.realpath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".keys.", suffix=".tmp")   # 0600
    try:
        with os.fdopen(fd, "w") as f: json.dump(obj, f)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp): os.remove(tmp)
        raise


def save(store):
    """On a hosted Lotus the file is a link into memory: written through it, no plaintext lands beside it on the volume,
    and seal.py seals the new copy."""
    write(FILE, store)


def names(store=None):
    """{connection: [ENV_NAME, ...]}: what workers, the brain and the pages are told. Never a value."""
    return {c: sorted(v["fields"]) for c, v in sorted((store if store is not None else load()).items())}


def secrets(store=None):
    """Every stored value: for diagnostics.py's known_secrets, which scrubs them from a report."""
    return [v for c in (store if store is not None else load()).values() for v in c["fields"].values()]


def put(connection, fields):
    """Saves a connection's fields (merged into what it has), then closes its connect cards. ValueError, in words for the
    person, when a name or value won't do; the words never hold a value."""
    connection = str(connection or "").strip().lower()
    if connection == VOICE: raise ValueError("Lotus's voice needs no key now. Reload the page.")
    if not CONNECTION.fullmatch(connection): raise ValueError("That name won't do: use lower-case letters, digits and dashes.")
    if not isinstance(fields, dict) or not fields: raise ValueError("Nothing to save.")
    if len(fields) > FIELDS_MAX: raise ValueError(f"At most {FIELDS_MAX} fields at once.")
    clean = {}
    for k, v in fields.items():
        if not allowed(k): raise ValueError(f"{str(k)[:64]!r} can't be a key's name.")
        v = v.strip() if isinstance(v, str) else ""
        if not v: raise ValueError(f"{k} is empty.")
        if len(v.encode()) > VALUE_MAX or "\0" in v: raise ValueError(f"{k} is too long to be a key.")
        clean[k] = v
    with LOCK:
        store = load()
        for c in list(store):   # one name, one connection
            for k in clean: store[c]["fields"].pop(k, None)
            if not store[c]["fields"]: del store[c]
        old = store.get(connection, {}).get("fields", {})
        store[connection] = {"fields": {**old, **clean}, "at": time.time()}
        save(store)
    import screen   # screen.py imports this file for its names
    screen.close_connect(connection)


def forget_voice():
    """Empties VOICE_FILE, if there's a key in it."""
    try:
        with open(VOICE_FILE) as f: kept = f.read().strip()
    except OSError: return
    if kept not in ("", "{}"): write(VOICE_FILE, {})


def delete(connection):
    """Forgets a connection and every value in it. False when there was none."""
    with LOCK:
        store = load()
        if store.pop(connection, None) is None: return False
        save(store)
    return True


# ---------------------------------------------------------------- the workers

def hosted(env=None):
    """A machine with no screen of its own, where workers install what they need (cloud/start.sh sets LOTUS_TOOLS_HOME)."""
    return bool((env if env is not None else os.environ).get("LOTUS_TOOLS_HOME"))


def shared_names(env=None):
    """The host's shared keys on a hosted Lotus: data/shared-keys.json's names, and the default three. On anyone's own
    machine only the file's (none): a self-hoster's own OPENAI_API_KEY stays theirs."""
    try:
        with open(SHARED_FILE) as f: listed = [n for n in json.load(f) if isinstance(n, str)]
    except (OSError, ValueError, TypeError): listed = []
    return set(listed) | (set(SHARED_DEFAULT) if hosted(env) or listed else set())


def tool_dirs(env=None):
    """Where a worker's installs go and stay (HOME is on the volume): the machine's bin/ beside LOTUS_TOOLS_HOME, pip's
    --user bin and npm's global prefix. None on a machine without LOTUS_TOOLS_HOME."""
    home = (env if env is not None else os.environ).get("LOTUS_TOOLS_HOME")
    if not home: return []
    return [os.path.join(os.path.dirname(home.rstrip("/")), "bin"), os.path.join(home, ".local", "bin"),
            os.path.join(home, ".npm-global", "bin")]


def worker_homes(env=None):
    """{"claude": CLAUDE_CONFIG_DIR, "codex": CODEX_HOME} for workers running as their own user: folders beside
    LOTUS_TOOLS_HOME that the worker owns (cloud/start.sh), with the brain's sign-ins (cloud/seal.py). The brain's homes
    stay root's: a worker that could write their settings or config.toml could run what it liked as root. None where
    workers have no user of their own."""
    e = env if env is not None else os.environ
    if not (e.get("LOTUS_WORKER_USER") and hosted(e)): return None
    data = os.path.dirname(e["LOTUS_TOOLS_HOME"].rstrip("/"))
    return {"claude": os.path.join(data, "worker-claude"), "codex": os.path.join(data, "worker-codex")}


def as_worker(env=None):
    """What a worker's process starts as on a hosted Lotus (cloud/start.sh's LOTUS_WORKER_USER): that user, its group
    alone (none of root's) and a umask that keeps its files from everyone else; {} anywhere else. Popen(**as_worker()).
    Never root instead: a user that isn't there raises KeyError, a hosted Lotus running as root without one names
    raises PermissionError, and only root can start one."""
    e = env if env is not None else os.environ
    if worker_homes(e) is None:
        if hosted(e) and os.geteuid() == 0: raise PermissionError("a hosted Lotus names its worker user (LOTUS_WORKER_USER)")
        return {}
    import pwd
    p = pwd.getpwnam(e["LOTUS_WORKER_USER"])
    return {"user": p.pw_uid, "group": p.pw_gid, "extra_groups": [p.pw_gid], "umask": 0o007}


def worker_env(base, store=None):
    """A worker's environment: `base` without the host's shared keys and Lotus's own secrets (taken out first, so the
    person's own OPENAI_API_KEY, saved here, still reaches them), the `lotus` command and the install folders first on
    PATH, then every saved field by its name. On a hosted Lotus HOME is LOTUS_TOOLS_HOME, and a worker with a user of
    its own gets its own Claude and Codex homes (worker_homes)."""
    drop = shared_names(base)
    e = {k: v for k, v in base.items() if k not in drop and not OWN_SECRET.fullmatch(k)}
    e["PATH"] = os.pathsep.join(tool_dirs(base) + [COMMANDS, e.get("PATH") or os.defpath])
    if hosted(base):
        home = base["LOTUS_TOOLS_HOME"]
        e.update(HOME=home, PIP_USER="1", NPM_CONFIG_PREFIX=os.path.join(home, ".npm-global"),
                 BROWSER=os.path.join(COMMANDS, "lotus"))   # a program that opens a browser puts a card on their screen
        e.pop("PYTHONNOUSERSITE", None)                      # Lotus's own processes ignore pip --user installs; workers don't
    if own := worker_homes(base):
        e.update(USER=base["LOTUS_WORKER_USER"], LOGNAME=base["LOTUS_WORKER_USER"], CLAUDE_CONFIG_DIR=own["claude"])
        if "CODEX_HOME" in e: e["CODEX_HOME"] = own["codex"]
    for c in (store if store is not None else load()).values(): e.update(c["fields"])
    return e


def worker(base, store=None):
    """What to start anything of a worker's with: Popen(argv, **worker(base)). Its environment and its user together, always:
    a worker's PATH begins with folders it can write, so what starts with the one must never run as root."""
    return {"env": worker_env(base, store), **as_worker(base)}


def bare(folder, program, sign_in=(), base=None):
    """The environment of a program that gets none of the person's machine (guest.py): a list of what it has, not of what's taken
    out. No saved or shared key, no token of Lotus's, no folder a worker can install into on PATH; HOME is `folder`. sign_in: the
    variables that are the person's own sign-in, if they use one, never a shared key."""
    base = os.environ if base is None else base
    at = [os.path.dirname(p) for p in (program, shutil.which("node"), shutil.which("python3")) if p] + ["/usr/bin", "/bin"]
    keep = {"USER", "LOGNAME", "LANG", "LC_ALL", "TZ", "DISABLE_AUTOUPDATER", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
            "LOTUS_JOBS"} | (set(sign_in) - shared_names(base))
    return {**{k: v for k, v in base.items() if k in keep}, "HOME": folder, "TMPDIR": folder, "PATH": os.pathsep.join(dict.fromkeys(at))}


def bare_worker(env, folder):
    """worker(), for a job with none of the person's machine: bare()'s environment, with the same user as every other worker,
    who is given `folder` (what's in it was written before this)."""
    u = as_worker()
    if not u: return {"env": env}
    for at, dirs, files in os.walk(folder):
        for p in [at, *(os.path.join(at, x) for x in dirs + files)]: os.chown(p, u["user"], u["group"], follow_symlinks=False)
    return {"env": {**env, "USER": os.environ["LOTUS_WORKER_USER"], "LOGNAME": os.environ["LOTUS_WORKER_USER"]}, **u}


def writable(env=None):
    """Folders a sandboxed worker (Codex's workspace-write) must be able to write besides its own: the screen's cards
    (`lotus`), and on a hosted machine its HOME (LOTUS_TOOLS_HOME: Lotus's own HOME is root's) and its bin/ (installs).
    Real paths: /app/data is a link to /data/data."""
    import screen
    os.makedirs(screen.DIR, exist_ok=True)   # a sandbox root that isn't there yet may be refused
    e = env if env is not None else os.environ
    out = [screen.DIR] + ([e["LOTUS_TOOLS_HOME"]] + tool_dirs(e)[:1] if hosted(e) else [])
    return [os.path.realpath(p) for p in out if p]


# In front of a command whose program is the first the kernel stops when memory runs out (Linux; on a 2 GB machine it would else
# be the biggest, listen.py): guest.py's sessions and their workers.
GIVES_WAY = ["sh", "-c", 'echo 1000 > /proc/self/oom_score_adj; exec "$@"', "sh"] if os.path.exists("/proc/self/oom_score_adj") else []


def lowest(argv):
    """argv at the lowest CPU priority, the lowest best-effort disk priority where there's ionice (Linux), and inside the
    jobs' memory limit where there is one (roomy.py)."""
    argv = roomy.job(argv)
    if not shutil.which("nice"): return argv
    return ["nice", "-n", "19", *(["ionice", "-c", "2", "-n", "7"] if shutil.which("ionice") else []), *argv]


UMASK = os.umask(0); os.umask(UMASK)   # read once, at import (os.umask can only be read by setting it)


def place(path, text, mode=None, owner=None):
    """Writes `text` at `path` in a folder a worker can write (its home, the workspace): into a new file of our own
    (never one a name there already points to), then renamed over `path` (which replaces a link there rather than
    following it). mode: as a plain open() would make it, unless given; owner: (uid, gid), else whoever runs this."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".lotus.")
    try:
        with os.fdopen(fd, "w") as f:
            if owner: os.fchown(f.fileno(), *owner)
            os.fchmod(f.fileno(), 0o666 & ~UMASK if mode is None else mode); f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.lexists(tmp): os.remove(tmp)
        raise


def write_text(path, text):
    """What Lotus's own processes write into the workspace (the team's notes, people.json): on a hosted Lotus, where a
    worker (another user) can write that folder, through place(), never through a link a worker left; elsewhere as
    always."""
    if hosted(): return place(path, text)
    with open(path, "w") as f: f.write(text)


def read_text(path):
    """What Lotus's own processes read from the workspace (CLAUDE.md into the brain's prompt): on a hosted Lotus only a
    regular file, never through a link (a worker's link to lotus.env would put the shared keys in the brain's prompt);
    elsewhere as always. OSError when it can't."""
    if hosted(): return read_regular(path)
    with open(path) as f: return f.read()


def read_regular(path, dir_fd=None):
    """The text of the regular file at `path`: never through a link, nor stuck on a pipe. OSError when it's anything else.
    Only the last name is checked: for a file in a folder a worker could swap for a link, open the folder first (dir_fd)."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    with open(fd, errors="replace") as f:   # a worker's file: a badly encoded byte mustn't stop Lotus
        if not stat.S_ISREG(os.fstat(fd).st_mode): raise OSError(f"{path} isn't a regular file")
        return f.read()


def redact(text, store=None):
    """`text` with every saved value (the longest first) put back as its name: «NAME»."""
    if not text: return text
    every = [(v, n) for c in (store if store is not None else load()).values() for n, v in c["fields"].items()]
    pairs = sorted(((v, n) for v, n in every if len(v) >= REDACT_MIN), key=lambda p: -len(p[0]))
    for v, n in pairs: text = text.replace(v, f"«{n}»")
    return text


def rules(env=None):
    """What every worker is told about keys, sign-ins, the person's screen and installs, with today's names."""
    have = names()
    listed = "; ".join(f"{c}: {', '.join(n)}" for c, n in have.items()) or "none yet"
    text = ("Keys and connections the person saved for you, by name: " + listed + ". Each is in your environment under "
            "its name: use it as $NAME in a command, or read it in a script. Never print, echo, log or write down a value, "
            "and never put one in your report. When a task needs a key, a password or a server's address they haven't "
            "saved, put a card on their screen and stop: `lotus connect NAME --field ENV_NAME:Label[:secret] ... --why "
            "\"what it's for\" --where https://where-they-find-it` (one card for all a service needs; NAME short and "
            "lower-case, like \"github\"; :secret for a password or key). Say in your report what you asked for, never the "
            "value itself: the task comes back once it's saved. For a command-line tool's browser sign-in, run `lotus "
            "signin -- <its login command>`: its link and code go to their screen, and it returns once they're there, or stays until they've signed in: then wait for it (give "
            "it the flags that skip its questions). Their screen is the right place for both: the code does nothing until they "
            "approve it there. Leave both out of your report. While that card is up, never `lotus show` its link or code: it has "
            "them. To show them words, a link or steps rather than say them, `lotus show --title T --text T --link https://... --step S` (30 "
            "minutes unless you add --minutes N); take any card down with `lotus done ID` once it's done with. `lotus keys` "
            "lists the names. If the task made something with a link, or was to find one, end your report with a line of its "
            "own, `Result: https://...`: one link, never one that holds a key, a token or a sign-in.")
    if hosted(env):
        text += (" Install what you need with pip install --user or npm install -g, or put a program in " + tool_dirs(env)[0] +
                 ": it stays. They have no terminal on this computer: never hand them a command to run on it. When they want "
                 "a tool set up, install it and start its sign-in yourself. A feature request for Lotus "
                 "itself goes to the Lotus team with `lotus request \"what they want, in their words\"`; `lotus requests` "
                 "says where each of theirs stands.")
    return text


def with_rules(instructions, env=None):
    return (instructions + "\n\n" if instructions else "") + rules(env)


async def drain(stream, path, store=None):
    """A worker's stderr into its log, line by line, redacted."""
    with open(path, "a") as log:
        while line := await stream.readline():
            log.write(redact(line.decode("utf-8", "replace"), store)); log.flush()
