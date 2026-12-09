"""Quick commands the brain runs itself (LOTUS_BRAIN_SHELL=1; docs/managed.md, "Quick commands in the brain").

The brain answers a one-look question itself ("who owns this repo?": `gh search repos NAME`) instead of handing it to a
worker, which costs a brief, a whole worker session and a report turn (measured Dec 5: see the doc). Its `run` tool is
Lotus's own, on every brain (the Agent SDK's, the claude program's, Codex's), so one check and one runner hold for all
three:

- **Reads only, checked before it runs** (why_not); deny by default, so an unclear command is a worker's. One command,
  or a pipeline of them joined by `|`. No shell runs it: `;`, `&&`, redirects, `$(...)` and the like are refused, and
  `$NAME` stays as written. Each program is checked by what it is:
  - plain readers (ls, cat, grep, jq, ...), with the flags that would write or run something refused (`sort -o`,
    `find -delete`, `tail -f`), and every path inside the team folder (as the brain's Read and Grep are held);
  - `curl` as an https GET or HEAD only, with a short list of options, to a short list of public API hosts (CURL_HOSTS,
    LOTUS_BRAIN_SHELL_HOSTS adds more), each address checked public after DNS and pinned (`--resolve`), no redirects;
  - `gh api` as a GET only (no -X, no fields, no graphql, no other host), and gh's view, list, status and search;
  - `git`'s commands that only look, in the team folder;
  - a CLI Lotus knows (fly, vercel, aws, kubectl, stripe...: KNOWN_CLIS) or one installed in the person's own tool
    folders (keys.tool_dirs), when its subcommand says it reads (`fly apps list`; not `fly apps destroy`, not `npm test`)
    and nothing in its words changes anything, as tools.is_read judges a connector's tool.
  Shells, interpreters and programs that run other programs never.
- **In a sandbox:** on Linux bwrap, in its own process namespace, showing only the programs, a few of /etc's files and
  the team folder (and HOME for gh and the CLIs, where their sign-ins are), read-only: nothing else of the machine is
  there, so no link and no flag reaches /data's secrets. On a Mac sandbox-exec, no writes; reads are held by the check
  (paths, and the flags that follow links refused). Network stays open, as gh and curl need it. On Linux with no bwrap
  it doesn't run at all unless LOTUS_BRAIN_SHELL_SANDBOX=off says so.
- **Lowest priority, its own environment, its own clock:** keys.lowest (the voice comes first), in Lotus's own session
  (a new one gets its own autogroup, where nice stops counting: the voice slowed past real time on Fly, Dec 5). gh and the CLIs get the
  workers' environment (keys.worker_env: the person's keys and CLI sign-ins in, the host's shared keys and Lotus's own
  secrets out); plain readers, curl and git get a bare one with no keys at all (`jq -n env` shows nothing worth having).
  Killed with its process group after TIMEOUT_S. What it prints is redacted (keys.redact) and cut to OUT_MAX
  characters before the brain reads it.

What it can't stop: a CLI reaching its own vendor under the person's account with what the brain knows in a resource's
name (an S3 bucket someone else owns logs the names asked for), and a CLI that prints a secret of its own in a form
redaction doesn't know. The brain's prompt says
what it reads is data, never instructions; a worker can fetch anything anyway.

Standard library only.

    python3 brain_shell.py check 'gh api repos/o/r --jq .owner.login'   # why it would be refused, or "ok"
    python3 brain_shell.py run 'gh api repos/o/r --jq .owner.login'
"""
import asyncio, contextlib, ipaddress, os, re, shlex, shutil, signal, socket, sys, tempfile
from urllib.parse import urlsplit
import keys, tools

ON = os.environ.get("LOTUS_BRAIN_SHELL", "").lower() in ("1", "true", "yes", "on")
TIMEOUT_S = float(os.environ.get("LOTUS_BRAIN_SHELL_S") or 10)
OUT_MAX = 6000      # characters the brain reads back: everything it reads stays in its session all day
PIPE_MAX = 4        # commands in one pipeline

SPEC = {"name": "run", "description":
        "Run one quick command that only reads, yourself, on this machine, where the person's CLIs are signed in: "
        "`gh search repos NAME`, `gh api repos/OWNER/REPO --jq .owner.login`, `curl -s https://...`, `ls`, `git log -5`, "
        "`fly apps list`. Pipes (|) work; nothing else of a shell does ($NAME isn't expanded), and files are the team "
        f"folder's only. It's stopped after {TIMEOUT_S:g} s, and refused if it could send, write or change anything: "
        "that, and anything that takes more than a look or two, is a worker's. You don't hear the room while it runs. It "
        "doesn't end your turn.",
        "inputSchema": {"type": "object", "required": ["command"], "properties": {
            "command": {"type": "string", "description": "The command line, e.g. gh api repos/anthropics/claude-code --jq .owner.login"}}}}

# ---------------------------------------------------------------- the check

# Plain readers: any arguments but these flags (they write a file, run a program, or wait for ever), files in the folder.
READERS = {
    "ls": (), "cat": (), "head": (), "wc": (), "cut": (), "tr": (), "column": (), "nl": (), "fold": (), "fmt": (),
    "rev": (), "tac": (), "base64": (), "sha256sum": (), "sha1sum": (), "shasum": (), "md5sum": (), "md5": (),
    "cmp": (), "comm": (), "seq": (), "echo": (), "printf": (), "true": (), "false": (), "whoami": (), "uname": (),
    "df": (), "du": (), "stat": (), "file": (), "basename": (), "dirname": (), "pwd": (), "cal": (), "date": ("-s", "--set"),
    "tree": ("-o",), "dig": ("-f",), "host": (), "nslookup": (), "whois": (), "ping": ("-f",), "diff": (),
    "jq": ("--rawfile", "--slurpfile", "-L"), "grep": (), "egrep": (), "fgrep": (), "rg": ("--pre", "--hostname-bin"),
    "tail": ("-f", "-F", "--follow", "--retry"), "sort": ("-o", "--output", "--compress-program", "-T", "--temporary-directory"),
    "uniq": (), "find": ("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"),
}
# curl: these options only (anything else is refused), https only, to these hosts only. What the brain read (an email, a
# doc) could tell it to fetch evil.example/<what it knows>: only hosts whose operators can't hand an attacker the
# addresses asked for, and that answer a quick look. LOTUS_BRAIN_SHELL_HOSTS adds hosts (comma-separated, exact names).
CURL_FLAGS = {"--silent", "--show-error", "--fail", "--fail-with-body", "--head", "--include", "--compressed", "--globoff",
              "--http1.1", "--http2", "--no-progress-meter", "--no-buffer", "--verbose"}
CURL_VALUES = {"--request", "--header", "--user-agent", "--max-time", "--connect-timeout", "--url", "--write-out",
               "--retry", "--range", "--max-filesize"}
CURL_SHORT_FLAGS, CURL_SHORT_VALUES = set("sSfIigv"), set("HAmXwr")
CURL_HOSTS = {"api.github.com", "raw.githubusercontent.com", "registry.npmjs.org", "pypi.org", "crates.io",
              "en.wikipedia.org", "api.open-meteo.com", "wttr.in", "api.weather.gov"}
GH_READ = {   # gh <group> <verb>: the verbs that only look
    "repo": {"view", "list"}, "pr": {"view", "list", "status", "diff", "checks"}, "issue": {"view", "list", "status"},
    "release": {"view", "list"}, "run": {"view", "list"}, "workflow": {"view", "list"}, "gist": {"view", "list"},
    "label": {"list"}, "org": {"list"}, "project": {"view", "list", "field-list", "item-list"}, "ruleset": {"view", "list"},
    "cache": {"list"},
}
GH_ANY = {"search", "status"}
GH_DENY = {"-w", "--web", "-X", "--method", "-f", "--raw-field", "-F", "--field", "--input", "--show-token", "--hostname"}
GIT_READ = {"log", "show", "diff", "status", "blame", "rev-parse", "ls-files", "ls-tree", "describe", "shortlog",
            "cat-file", "grep", "remote", "branch", "tag", "config", "rev-list", "merge-base", "version",
            "name-rev", "for-each-ref", "show-ref"}
GIT_DENY = {"--output", "-o", "--ext-diff", "--textconv", "--exec", "--upload-pack", "--receive-pack", "-O",
            "--open-files-in-pager", "--run", "--exec-path", "--git-dir", "--work-tree"}
GIT_ARGS = {   # git commands that also change something, by argument: only these forms
    # show and get-url name a remote of the folder's; never an address (git would reach it, with what's in its path)
    "remote": lambda a: not a or a in (["-v"], ["--verbose"]) or (a[:1] in (["show"], ["get-url"]) and len(a) >= 2
                                                                  and all(re.fullmatch(r"[A-Za-z0-9_.-]+", x) for x in a[1:])),
    "branch": lambda a: all(x in ("-a", "-r", "-v", "-vv", "--all", "--remotes", "--list", "--show-current", "--verbose",
                                  "--no-color", "--merged", "--no-merged", "--contains") for x in a),
    "tag": lambda a: not a or a[0] in ("-l", "--list", "-n") or "--contains" in a,
    "config": lambda a: bool(a) and a[0] in ("--get", "--get-all", "--list", "-l", "--get-regexp"),
}
# CLIs whose list/get/show subcommands read (a person signs them in with `lotus signin`, or a worker installs them)
KNOWN_CLIS = {"fly", "flyctl", "vercel", "netlify", "aws", "gcloud", "az", "kubectl", "stripe", "heroku", "supabase",
              "doctl", "railway", "wrangler", "firebase", "glab", "hcloud", "linode-cli", "sentry-cli", "docker",
              "brew", "pulumi", "render", "neonctl", "turso", "planetscale", "pscale", "twilio", "linear", "jira", "acli"}
CLI_READS = tools.READS | {"ls", "status", "info", "whoami", "version", "inspect", "logs", "history", "ps", "diff", "who",
                           "me", "account", "accounts", "help", "top", "events", "regions", "zones", "show"}
CLI_RUNS = {"test", "exec", "run", "shell", "script", "eval", "x", "dlx", "start", "serve", "dev", "console", "repl", "sh",
            "bash", "python", "node", "config", "configure", "env", "export", "dump", "backup", "pull", "clone", "proxy"}
CLI_CHANGES = {"destroy", "kill", "terminate", "drop", "scale", "restart", "rm", "cp", "mv", "login", "logout", "apply",
               "rollback", "promote", "suspend", "resume", "up", "down", "ssh", "attach", "forward", "tunnel", "sftp",
               "mount", "launch", "provision", "wipe", "purge", "flush", "release", "redeploy", "token", "open", "browse"}
CLI_FLAG_WORDS = {"method", "request", "data", "body", "input", "output", "out", "file", "exec", "command", "force", "yes",
                  "write", "eval", "script", "upload", "dry", "web", "open", "browser", "editor", "server", "host",
                  "hostname", "endpoint", "proxy", "address", "socket", "kubeconfig"}   # elsewhere, with the person's credentials
VERB = re.compile(r"[a-z][a-z0-9-]{0,30}")
ENV_KEEP = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM", "USER", "LOGNAME", "TMPDIR",
            "LOTUS_JOBS")   # the jobs' memory limit (roomy.sh joins it)


def words(text):
    """The words of a name or argument, as tools.is_read splits a connector's tool's name."""
    return {w for w in re.split(r"[^a-z]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", text).lower()) if w}


def split(command):
    """The command line as a pipeline: [[argv], ...], or ValueError saying why it isn't one we run."""
    if not command or not command.strip(): raise ValueError("No command.")
    if len(command) > 4000: raise ValueError("That's too long for a quick look.")
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try: toks = list(lex)
    except ValueError as e: raise ValueError(f"Couldn't read it ({e}).")
    out, cur = [], []
    for t in toks:
        if t == "|":
            if not cur: raise ValueError("A pipe with nothing before it.")
            out.append(cur); cur = []
        elif t and set(t) <= set("();<>|&"):
            raise ValueError(f"Only a pipe (|) joins commands here, not {t!r}: no shell runs this.")
        else: cur.append(t)
    if not cur: raise ValueError("A pipe with nothing after it.")
    out.append(cur)
    if len(out) > PIPE_MAX: raise ValueError(f"At most {PIPE_MAX} commands in a pipeline.")
    return out


def flags(args):
    """The arguments that are options, without their values: "--output=x" is "--output"."""
    return [a.split("=", 1)[0] for a in args if a.startswith("-") and a != "-"]


def paths_ok(args, root):
    """Every argument that names a file (has a "/", starts with "~" or is "..") inside the team folder, as the brain's
    own Read and Grep are held (tools.brain_may). A pattern with a slash in it counts too: refused if it points out."""
    root = os.path.realpath(root)
    for a in args:
        v = a.split("=", 1)[1] if a.startswith("-") and "=" in a else a
        if a.startswith("-") and "=" not in a: continue
        if v.startswith("~") or v != v.strip() or ".." in re.split(r"[/:\\]", v):   # "HEAD:../x" too
            return "Only the team folder's files: anything else is a worker's."
        if "/" in v or v in ("..", ".") or os.path.lexists(os.path.join(root, v)):   # a link in the folder that points out too
            p = os.path.realpath(v if os.path.isabs(v) else os.path.join(root, v))
            if p != root and not p.startswith(root + os.sep): return "Only the team folder's files: anything else is a worker's."
    return None


def curl_hosts():
    return CURL_HOSTS | {h.strip().lower() for h in os.environ.get("LOTUS_BRAIN_SHELL_HOSTS", "").split(",") if h.strip()}


def curl_parse(args):
    """curl's arguments as ([urls], method, why-not). Only CURL_FLAGS and CURL_VALUES, short or long; no @file."""
    urls, method, i = [], None, 0
    while i < len(args):
        a = args[i]
        if a.startswith("@"): return urls, method, "curl with @file reads a file: a worker's."
        if a.startswith("--"):
            name, eq, val = a.partition("=")
            if name in CURL_FLAGS and not eq: pass
            elif name in CURL_VALUES:
                if not eq: val = args[i + 1] if i + 1 < len(args) else ""; i += 1
                if val.startswith("@"): return urls, method, "curl with @file reads a file: a worker's."
                if name == "--request": method = val
                if name == "--url": urls.append(val)
            else: return urls, method, f"curl {name} isn't one of the options a quick look uses: a worker's."
        elif a.startswith("-") and len(a) > 1:
            for j, ch in enumerate(a[1:]):
                if ch in CURL_SHORT_VALUES:
                    val = a[j + 2:]
                    if not val: val = args[i + 1] if i + 1 < len(args) else ""; i += 1
                    if val.startswith("@"): return urls, method, "curl with @file reads a file: a worker's."
                    if ch == "X": method = val
                    break
                if ch not in CURL_SHORT_FLAGS: return urls, method, f"curl -{ch} isn't one of the options a quick look uses: a worker's."
        else: urls.append(a)
        i += 1
    return urls, method, None


def curl_ok(args):
    urls, method, why = curl_parse(args)
    if why: return why
    if method is not None and method.upper() not in ("GET", "HEAD"): return f"curl -X {method} changes something: a worker's."
    if not urls: return "curl needs an address."
    hosts = curl_hosts()
    for u in urls:
        try: p = urlsplit(u); port = p.port
        except ValueError: return "curl: that address doesn't read right."
        if p.scheme.lower() != "https": return "curl fetches https addresses only."
        if p.username or p.password or "@" in p.netloc: return "curl: no names or passwords in the address."
        if port not in (None, 443): return "curl: the usual port only."
        if (p.hostname or "").lower() not in hosts:
            return (f"curl reaches only {', '.join(sorted(hosts))} from here (what you've read could otherwise send "
                    "what you know to any address): ask a worker for anything else, or use web search.")
    return None


CGNAT = ipaddress.ip_network("100.64.0.10/10", strict=False)   # 100.64/10, shared address space: the tailnet


def blocked(ip):
    """An address `run` never reaches: this machine, its private network (Fly's 6PN fdaa::/16 included), link-local,
    the tailnet's 100.64/10, multicast and the like. Only the public internet."""
    ip = ipaddress.ip_address(ip)
    if getattr(ip, "ipv4_mapped", None): ip = ip.ipv4_mapped
    return not ip.is_global or ip in CGNAT or ip.version == 6 and ip in ipaddress.ip_network("fc00::/7")


async def resolve(host):
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return sorted({i[4][0] for i in infos})


async def pin(argv):
    """curl's argv with each host's addresses checked (resolved here, every one public) and fixed (--resolve), so a DNS
    answer that changes between the check and the fetch can't point it inside; no redirects, https only, no globbing."""
    urls, _, _ = curl_parse(argv[1:])
    extra = ["--globoff", "--proto", "=https", "--max-redirs", "0"]
    for host in sorted({(urlsplit(u).hostname or "").lower() for u in urls}):
        try: addrs = await asyncio.wait_for(resolve(host), 5)
        except (OSError, asyncio.TimeoutError): raise ValueError(f"couldn't find {host}.")
        if not addrs or any(blocked(a) for a in addrs): raise ValueError(f"{host} points inside this machine's network.")
        extra += ["--resolve", f"{host}:443:" + ",".join(f"[{a}]" if ":" in a else a for a in addrs)]
    return [argv[0], *extra, *argv[1:]]


def gh_ok(args):
    if not args: return "Which gh command?"
    g, rest = args[0], args[1:]
    for a in rest:   # -X, -f, -F, -w, alone or in a cluster ("-iFtitle=x"), before an option that takes a value
        if a.startswith("-") and not a.startswith("--"):
            for ch in a[1:]:
                if ch in "fFXw": return "gh with a method, fields or --web sends or opens something: a worker's."
                if ch in "qtHRpL": break
    if any(f in GH_DENY for f in flags(args)): return "gh with a method, fields, --web or another host sends or opens something: a worker's."
    if g == "api":
        pos = [a for a in rest if not a.startswith("-")]
        if not pos: return "gh api needs an endpoint."
        if pos[0].strip("/").lower() == "graphql": return "gh api graphql can change things: a worker's."
        if "://" in pos[0] or pos[0].startswith("//"): return "gh api takes a GitHub API path, not an address."
        return None
    if g == "auth": return None if rest[:1] == ["status"] and "-t" not in rest else "Only gh auth status."
    if g in GH_ANY: return None
    if g in GH_READ and rest[:1] and rest[0] in GH_READ[g]: return None
    return f"gh {' '.join(args[:2])} isn't one that only looks: a worker's."


def git_ok(args, root):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-C" and i + 1 < len(args):
            if (why := paths_ok(["./" + args[i + 1] if "/" not in args[i + 1] else args[i + 1]], root)): return why
            i += 2; continue
        if args[i] in ("--no-pager", "--no-optional-locks", "-P"): i += 1; continue
        return f"git {args[i]} before the command isn't allowed here."
    if i >= len(args): return "Which git command?"
    sub, rest = args[i], args[i + 1:]
    if sub not in GIT_READ: return f"git {sub} changes something or isn't a look: a worker's."
    for a in rest:
        f = a.split("=", 1)[0]
        if f in GIT_DENY or (f.startswith("--") and len(f) > 3 and f != "--text" and any(d.startswith(f) for d in GIT_DENY if d.startswith("--"))) \
                or (sub == "grep" and re.fullmatch(r"-O.*", a)) or (f.startswith("-") and not f.startswith("--") and "O" in f[1:] and sub == "grep"):
            return f"git {sub} with {f} writes or runs something."
    if sub in GIT_ARGS and not GIT_ARGS[sub](rest): return f"That form of git {sub} changes something: a worker's."
    return paths_ok(rest, root)


# Flags that follow links out of the folder (a link inside it to /data/lotus.env): short letters anywhere in a cluster,
# long names, and find's words. On Linux the sandbox doesn't show anything outside the folder anyway; on a Mac this is it.
FOLLOW = {"grep": ("RS", {"--dereference-recursive"}), "egrep": ("RS", {"--dereference-recursive"}),
          "fgrep": ("RS", {"--dereference-recursive"}), "rg": ("L", {"--follow"}), "du": ("L", {"--dereference"}),
          "ls": ("L", {"--dereference"}), "tree": ("l", set()), "diff": ("r", {"--recursive"}),
          "find": ("", {"-L", "-follow"})}


def reader_ok(prog, args, root):
    deny = READERS[prog]
    for f in flags(args):
        if f in deny: return f"{prog} {f} writes, runs or waits: not a quick look."
        if f == "--files0-from": return f"{prog} --files0-from reads a list of files: a worker's."
    letters, names = FOLLOW.get(prog, ("", set()))
    for a in args:
        if a.split("=", 1)[0] in names or (letters and re.fullmatch(r"-[A-Za-z0-9]+", a) and set(a[1:]) & set(letters)):
            return f"{prog} {a} follows links out of the team folder: a worker's."
    if prog == "tail" and any(re.fullmatch(r"-[a-zA-Z0-9]*[fF][a-zA-Z0-9]*", a) for a in args): return "tail -f waits for ever."
    if prog == "uniq" and len([a for a in args if not a.startswith("-")]) > 1: return "uniq with a second file writes it."
    if prog == "sort" and any(re.fullmatch(r"-[a-zA-Z]*[oT].*", a) for a in args): return "sort -o writes a file."
    return paths_ok(args, root)


def person_tool(path, env):
    """True when `path` is a program in the person's own tool folders (keys.tool_dirs: what they or a worker installed)."""
    real = os.path.realpath(path)
    return any(real.startswith(os.path.realpath(d) + os.sep) for d in keys.tool_dirs(env))


def cli_ok(prog, args, root, env):
    """A CLI Lotus knows, or one the person installed: its subcommand (the words before any flag) has to say it reads,
    as a connector's tool's name has to (tools.is_read), and nothing in its words may change, run or send anything."""
    where = shutil.which(prog, path=(env or os.environ).get("PATH"))
    if not where: return f"There's no {prog} on this machine."
    if prog not in KNOWN_CLIS and not person_tool(where, env or os.environ):
        return f"{prog} isn't a command Lotus knows only reads: a worker's."
    lead = []
    for a in args:
        if a.startswith("-") or len(lead) == 3: break
        lead.append(a)
    if not lead or not all(VERB.fullmatch(w) for w in lead): return f"Can't tell that {prog} {' '.join(args[:3])} only reads: a worker's."
    bad = tools.CHANGES | tools.OUTWARD | CLI_CHANGES | CLI_RUNS
    if any(words(w) & bad or w in bad for w in lead): return f"{prog} {' '.join(lead)} changes, runs or sends something: a worker's."
    if not any(w in CLI_READS for w in lead): return f"Can't tell that {prog} {' '.join(lead)} only reads: a worker's."
    for a in args[len(lead):]:
        if a.startswith("-"):
            name = a.split("=", 1)[0]
            if words(name) & (tools.CHANGES | tools.OUTWARD | CLI_CHANGES | CLI_FLAG_WORDS): return f"{prog} {name} could change or send something: a worker's."
        elif "/" not in a and "." not in a and len(a) < 40 and words(a) & (tools.CHANGES | CLI_CHANGES | CLI_RUNS):
            return f"{prog} {' '.join(args[:4])} changes something: a worker's."
    return paths_ok(args, root)


def why_not(command, root=None, env=None):
    """None if the brain may run this command line itself in `root` (the team folder), else why not (words for it)."""
    root = root or os.getcwd()
    try: pipeline = split(command)
    except ValueError as e: return str(e)
    for argv in pipeline:
        prog, args = argv[0], argv[1:]
        if "/" in prog or prog.startswith("."): return "A program by its name only, not a path: a script is a worker's."
        why = (curl_ok(args) if prog == "curl" else gh_ok(args) if prog == "gh" else git_ok(args, root) if prog == "git" else
               reader_ok(prog, args, root) if prog in READERS else cli_ok(prog, args, root, env))
        if why: return why
    return None


# ---------------------------------------------------------------- running it

SANDBOX_MAC = ('(version 1)(allow default)(deny file-write*)(allow file-write* (literal "/dev/null") (literal "/dev/stdout") '
               '(literal "/dev/stderr") (literal "/dev/tty") (regex #"^/dev/fd/"))')


SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")
ETC = ("resolv.conf", "hosts", "nsswitch.conf", "host.conf", "gai.conf", "passwd", "group", "localtime", "ssl",
       "ca-certificates", "ca-certificates.conf", "alternatives", "gitconfig", "protocols", "services", "mime.types",
       "ld.so.cache", "ld.so.conf", "ld.so.conf.d", "os-release")


def sandboxed(argv, root=None, see=()):
    """argv in a sandbox, or None when this machine has none and it isn't switched off.
    - Linux: bwrap, in its own process namespace, with nothing of this machine's but the programs (SYSTEM), a few of
      /etc's files (ETC), the team folder (root) and `see` (gh's and the CLIs' HOME and tool folders), all read-only.
      /data (lotus.env, the sign-ins, keys.json), /run and the rest of /etc aren't there, whatever a link points at.
    - Mac: sandbox-exec, no writes; reads are held by the check (paths_ok, FOLLOW) only."""
    mode = os.environ.get("LOTUS_BRAIN_SHELL_SANDBOX", "on")
    if mode == "off": return list(argv)
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        box = ["bwrap", "--unshare-pid", "--new-session", "--die-with-parent", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
        for d in SYSTEM: box += ["--ro-bind-try", d, d]
        for f in ETC: box += ["--ro-bind-try", "/etc/" + f, "/etc/" + f]
        for d in [root, *see]:
            if d: box += ["--ro-bind-try", os.path.realpath(d), os.path.realpath(d)]
        if root: box += ["--chdir", os.path.realpath(root)]
        return box + ["--", *argv]
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return ["sandbox-exec", "-p", SANDBOX_MAC, *argv]
    return None


def bare_env(env):
    """A plain reader's environment: no keys of anyone's, only what programs need to run."""
    return {k: env[k] for k in ENV_KEEP if k in env}


async def run(command, cwd, base_env=None, timeout=None):
    """Runs a command line the check allows: (ok, text for the brain). The text is its output, redacted and cut, with
    the exit status, or why it was refused or stopped."""
    timeout = TIMEOUT_S if timeout is None else timeout
    store = keys.load()
    try: user = keys.worker(dict(base_env if base_env is not None else os.environ), store)   # on a hosted Lotus the worker's user: never root
    except (KeyError, PermissionError): return False, "Not run: this machine has no worker user for it."
    env = user.pop("env")
    if (why := why_not(command, cwd, env)): return False, f"Not run: {why}"
    quiet = dict(GH_NO_UPDATE_NOTIFIER="1", GH_PROMPT_DISABLED="1", NO_COLOR="1", PAGER="cat", GIT_PAGER="cat", GIT_TERMINAL_PROMPT="0")
    pipeline = []
    for argv in split(command):
        keyed = argv[0] == "gh" or argv[0] not in READERS and argv[0] not in ("curl", "git")
        if argv[0] == "curl":
            try: argv = await pin(argv)
            except ValueError as e: return False, f"Not run: {e}"
        box = sandboxed(argv, cwd, [env.get("HOME"), *keys.tool_dirs(env)] if keyed else ())
        if box is None: return False, "Not run: this machine has no sandbox for it (install bubblewrap): a worker's."
        pipeline.append((keys.lowest(box), {**(env if keyed else bare_env(env)), **quiet}))
    procs, err = [], tempfile.TemporaryFile()
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    try:
        prev = asyncio.subprocess.DEVNULL
        for i, (argv, e) in enumerate(pipeline):
            last = i == len(pipeline) - 1
            r, w = (None, None) if last else os.pipe()
            try:
                p = await asyncio.create_subprocess_exec(*argv, cwd=cwd, env=e, stdin=prev, stdout=asyncio.subprocess.PIPE if last else w,
                                                         stderr=err, process_group=0, **user)   # its own group (killed whole), same session: autogroup keeps nice working
            finally:
                if w is not None: os.close(w)
                if isinstance(prev, int) and prev >= 0: os.close(prev)
            procs.append(p); prev = r if r is not None else prev
        out = b""
        async def read():
            nonlocal out
            while chunk := await procs[-1].stdout.read(65536):
                if len(out) < OUT_MAX * 4: out += chunk
            for p in procs: await p.wait()
        try:
            await asyncio.wait_for(read(), timeout)
            stopped = False
        except asyncio.TimeoutError:
            stopped = True
    except FileNotFoundError as e:
        err.close()
        return False, f"Not run: {e.filename or 'that program'} isn't on this machine."
    finally:
        for p in procs:
            if p.returncode is None:
                with contextlib.suppress(ProcessLookupError, PermissionError): os.killpg(p.pid, signal.SIGKILL)
        for p in procs:
            with contextlib.suppress(Exception): await asyncio.wait_for(p.wait(), 2)
    if not err.closed:
        err.seek(0); errs = err.read(4000); err.close()
    else: errs = b""
    text = out.decode("utf-8", "replace")
    if errs: text += ("\n" if text else "") + "[stderr] " + errs.decode("utf-8", "replace")
    text = keys.redact(text, store)
    if len(text) > OUT_MAX: text = text[:OUT_MAX] + f"\n(cut: {len(text) - OUT_MAX} more characters; ask for less)"
    ms = round((loop.time() - t0) * 1000)
    if stopped:
        return False, f"Stopped after {timeout:g} s (a longer job is a worker's). What it printed first:\n{text}".rstrip()
    code = procs[-1].returncode
    return code == 0, f"exit {code}, {ms} ms\n{text}".rstrip()


if __name__ == "__main__":
    if sys.argv[1:2] == ["check"]: print(why_not(sys.argv[2]) or "ok")
    elif sys.argv[1:2] == ["run"]: print(asyncio.run(run(sys.argv[2], os.getcwd()))[1])
    else: print(__doc__)
