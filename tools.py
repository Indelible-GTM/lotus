"""The person's own switch for the apps their ChatGPT or Claude account has connected (docs/managed.md, "Connecting tools").

Lotus's workers use the apps on codex_worker.GROUPS (mail, calendar, documents, chat, notes, CRM, tasks) without asking.
Any other app the person has connected is off until they switch it on: on their Lotus ID account page ("Your tools") or
by saying yes when Lotus asks ("You've got Notion connected in ChatGPT. Want me to use it?"). What they switched on is
kept on this machine, in data/apps-allowed.json:

    {"on": ["Notion", "GitHub"]}          # names as the app list shows them (matched without case)

Some apps stay off whatever anyone says: ones that move money (payments, banks, wallets, crypto, trading, expenses),
ones that buy things (shops, delivery, tickets, rides), and ChatGPT's own built-in apps (they aren't the person's).
stay_off() says which and why, in plain words for the page. A self-hoster's environment (LOTUS_CODEX_APPS,
LOTUS_CLAUDE_APPS) still adds apps, and their *_DENY still takes any out; stay-off wins over both.

Standard library only: codex_worker and claude_worker use it, and they run without the venv.
"""
import json, os, re, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))


def path():
    return os.environ.get("LOTUS_APPS_ALLOWED") or os.path.join(HERE, "data", "apps-allowed.json")


# Apps that stay off, and why, in the words the account page shows: by exact name (what ChatGPT's and Claude's app lists
# call them), then a few whole words that only a money or buying app has in its name ("Google Pay", "Chase Bank"), then
# ChatGPT's own built-in apps by id. An app that's neither is the person's to decide: a name that merely contains "shop"
# (Photoshop) or "store" (App Store Connect) isn't caught.
MONEY_NAMES = {"paypal", "venmo", "stripe", "square", "cash app", "klarna", "affirm", "afterpay", "zelle", "wise", "revolut",
               "monzo", "mercury", "airwallex", "brex", "ramp", "expensify", "quickbooks", "xero", "bill.com", "gusto",
               "coinbase", "kraken", "binance", "robinhood", "etrade", "e*trade", "schwab", "fidelity", "vanguard",
               "draftkings", "fanduel", "allpay", "plaid"}
BUYING_NAMES = {"instacart", "uber", "uber eats", "doordash", "grubhub", "deliveroo", "lyft", "ticketmaster", "stubhub",
                "expedia", "booking.com", "airbnb", "kayak", "opentable", "resy", "amazon", "ebay", "etsy", "walmart",
                "target", "shopify", "costco"}
MONEY = re.compile(r"\b(pay|payments?|payroll|wallet|bank|banking|crypto|bitcoin|trading|brokerage|betting|casino)\b|pay\b", re.I)
BUYING = re.compile(r"\b(shop|shopping|checkout|tickets?)\b", re.I)
REASONS = {"money": "it can move money", "buying": "it can buy things", "builtin": "it's part of ChatGPT itself, not one of your apps"}


# Names that are ordinary words too ("Square", "Wise", "Ramp", "Target", "Amazon"): only the whole name. Every other
# name above also catches a longer listing ("PayPal for Business", "Intuit QuickBooks") as a whole word.
EXACT_ONLY = {"square", "wise", "ramp", "target", "amazon", "uber", "resy", "affirm"}
_WORDS = lambda names: re.compile(r"(?<![\w.])(" + "|".join(re.escape(n) for n in sorted(names - EXACT_ONLY, key=len, reverse=True)) + r")(?![\w])", re.I)
MONEY_WORDS, BUYING_WORDS = _WORDS(MONEY_NAMES), _WORDS(BUYING_NAMES)


NAME = re.compile(r"\w[\w .&+'()-]{0,59}")   # an app's name as the page sends it back (it reaches the brain's words)


def stay_off(name, app_id=""):
    """Why an app stays off ("money", "buying", "builtin"), or None when the person may switch it on."""
    if (app_id or "").startswith("connector_openai"): return "builtin"
    n = (name or "").strip()
    if n.casefold() in MONEY_NAMES or MONEY.search(n) or MONEY_WORDS.search(n): return "money"
    if n.casefold() in BUYING_NAMES or BUYING.search(n) or BUYING_WORDS.search(n): return "buying"
    return None


def _load():
    """The names in data/apps-allowed.json, as written."""
    try:
        with open(path()) as f: return [str(n) for n in json.load(f).get("on") or [] if str(n).strip()]
    except (OSError, ValueError, AttributeError): return []


def switched_on():
    """The apps the person switched on, by name without case (stay-off ones never, even in a file edited by hand)."""
    return {n.strip().casefold() for n in _load() if not stay_off(n)}


def switch(name, on=True):
    """Switches an app on or off for this person. Returns (ok, words for them). A stay-off app is refused."""
    name = (name or "").strip()
    if not name: return False, "Which app?"
    if (why := stay_off(name)): return False, f"{name} stays off: {REASONS[why]}."
    keep = [n for n in _load() if n.casefold() != name.casefold()]
    new = keep + [name] if on else keep
    os.makedirs(os.path.dirname(path()), exist_ok=True)
    tmp = f"{path()}.{os.getpid()}.{threading.get_ident()}.tmp"   # the page's job and a voice yes can both write
    with open(tmp, "w") as f: json.dump({"on": new, "at": time.time()}, f, indent=1)
    os.replace(tmp, path())
    return True, f"{name} is {'on' if on else 'off'}."


# The sign-in Lotus's workers run on (wizard.signin_of), and the side of "Your tools" that is theirs. Any other (an API key,
# none yet): every side that has listed its apps.
SIDE = {"codex": "chatgpt", "claude": "claude", "token": "claude"}


def overview(using=None):
    """What the account page's "Your tools" shows, per sign-in that has listed its apps (only the one Lotus's workers run
    on, given `using`): {"chatgpt": {"on": [{"name", "kind"}], "can": [name], "off": [{"name", "why"}], "waiting": [name],
    "settings"}, "claude": {...}}. on: Lotus's workers use it. can: connected, but the person hasn't switched it on. off:
    stays off, and why. waiting: switched on, but the account has no such app connected, so the switch does nothing."""
    import claude_worker, codex_worker   # here, not at the top: both import this file
    out, side = {}, SIDE.get(using)
    seen = codex_worker.configured()
    if seen is not None and side in (None, "chatgpt"):
        conn = seen.get("connected") or [{"name": n, "id": ""} for n in seen.get("other", [])]
        out["chatgpt"] = _side([{"name": a["name"], "kind": a["kind"]} for a in seen.get("apps", [])],
                               [(a["name"], a.get("id", "")) for a in conn], codex_worker.SETTINGS["chatgpt"])
    seen = claude_worker.configured()
    if seen is not None and side in (None, "claude"):
        conn = [c["name"] for c in seen.get("found") or [] if c.get("name", "").startswith("claude.ai ") and c.get("status") == "connected"]
        out["claude"] = _side([{"name": claude_worker.bare(a["name"]), "kind": a["kind"]} for a in seen.get("apps", [])],
                              [(claude_worker.bare(n), "") for n in conn], claude_worker.SETTINGS)
    return out


def _side(on, connected, settings):
    """One sign-in's part of overview(): connected = [(name, id)], every app the account has connected."""
    using, can, off = {a["name"] for a in on}, set(), []
    for n, i in connected:
        if n in using: continue
        if (w := stay_off(n, i)): off.append({"name": n, "why": REASONS[w]})
        else: can.add(n)
    listed = {n.casefold() for n in using | {n for n, _ in connected}}
    waiting = {n.strip().casefold(): n.strip() for n in _load() if not stay_off(n)}
    return {"on": on, "can": sorted(can, key=str.casefold), "off": off,
            "waiting": sorted((n for k, n in waiting.items() if k not in listed), key=str.casefold), "settings": settings}


def set_and_apply(name, on=True):
    """switch(), then both workers' allowlists rebuilt from their last listing: the change is used from the next task."""
    import claude_worker, codex_worker
    ok, words = switch(name, on)
    if ok:
        for w in (codex_worker, claude_worker):
            try: w.reconfigure()
            except Exception: pass   # no listing yet, or a sign-in that's gone: the next listing picks the switch up
    return ok, words


# ---------------------------------------------------------------- what the brain may use itself

# The brain does a quick read itself (a web search, a look at the calendar or email, a doc lookup: listener_prompt.md,
# "Quick things you do yourself"); anything that sends, writes or changes something goes to a worker. A connector's tool
# counts as a read when its name says it reads (get, list, search...) and nothing in it changes anything ("get_or_create",
# "search_and_replace"). An unclear name is a worker's. The Codex brain goes by each tool's own read-only annotation
# instead (codex_brain.reads), which Claude's program doesn't pass on.
READ_TOOLS = ("Read", "Grep", "Glob", "WebSearch")   # the built-in tools the brain reads with, on the Claude brains
READS = {"get", "list", "search", "read", "fetch", "find", "query", "lookup", "view", "show", "describe", "retrieve", "count"}
CHANGES = {"send", "create", "delete", "remove", "update", "write", "post", "share", "unshare", "trash", "untrash", "move",
           "archive", "mark", "unmark", "reply", "forward", "approve", "pay", "set", "add", "edit", "modify", "upload",
           "invite", "cancel", "book", "publish", "submit", "apply", "insert", "patch", "put", "merge", "close", "resolve",
           "respond", "schedule", "transfer", "purchase", "refund", "charge", "import", "copy", "rename", "assign",
           "complete", "start", "stop", "run", "execute", "trigger", "deploy", "revoke", "grant", "download", "save",
           "duplicate", "enable", "disable", "join", "leave", "react", "install", "uninstall", "restore", "register",
           "verify", "generate", "prepare", "sync", "convert", "clear", "reset", "accept", "decline", "attach", "detach",
           "subscribe", "unsubscribe", "block", "unblock", "refresh", "rotate", "renew", "claim", "toggle", "notify",
           "remind", "invoke", "exec", "push", "commit", "sign", "fill", "replace", "and", "or"}


# ...and a read that fetches a page by its address, or hands out a secret, isn't one for the brain: what it read (an email,
# a doc) could have it send today's conversation out in a URL, or read a key out loud ("web_fetch_exa", "get_project_env").
OUTWARD = {"url", "urls", "web", "http", "access", "secret", "secrets", "token", "tokens", "key", "keys", "env", "credential",
           "credentials", "password", "passwords"}


def is_read(tool):
    """True when a connector's tool only reads, by its name: "mcp__claude_ai_Gmail__search_threads" yes,
    "...__send_message", "...__get_or_create_folder", "...__web_fetch_exa" or "...__get_project_env" no."""
    name = mcp_parts(tool)[1]
    words = re.split(r"[^a-z]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower())
    return bool(READS.intersection(words)) and not CHANGES.intersection(words) and not OUTWARD.intersection(words)


def server_key(name):
    """How Claude Code names a server's tools: "claude.ai Google Drive" is mcp__claude_ai_Google_Drive__<tool>."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def mcp_parts(tool):
    """("claude_ai_Gmail", "search_threads") for "mcp__claude_ai_Gmail__search_threads"; ("", tool) for a built-in."""
    return tuple(tool[5:].split("__", 1)) if tool.startswith("mcp__") and "__" in tool[5:] else ("", tool)


def brain_may(call, folder, allowed=None):
    """May the brain make this call itself? None if so, else why not (listener.guard on the Agent SDK brain; the
    claude-program brain's hook, `python3 -I tools.py brain-guard`). Reads only: READ_TOOLS (files inside the team
    folder), and a connector's tool that only reads (is_read), from an app in allowed (the server keys the workers may
    use) or, with no allowlist (allowed None: the Agent SDK brain's), any app that doesn't stay off. Everything else is
    a worker's."""
    name, inp = str(call.get("tool_name") or ""), call.get("tool_input") or {}
    server, tool = mcp_parts(name)
    if server == "lotus" or name == "WebSearch": return None
    if name in READ_TOOLS:
        pattern = str(inp.get("pattern") if name == "Glob" else inp.get("glob") or "")
        p = str(inp.get("file_path") or inp.get("path") or folder)
        # Claude Code trims a path and expands "~" before it reads ("~/.ssh", " /etc"): anything that would differ is refused
        if pattern != pattern.strip() or pattern.startswith(("/", "~")) or ".." in pattern.replace("\\", "/").split("/") or p != p.strip() or p.startswith("~"):
            return "Only the team folder's files: anything else is a worker's."
        p, root = os.path.realpath(p if os.path.isabs(p) else os.path.join(folder, p)), os.path.realpath(folder)
        return None if p == root or p.startswith(root + os.sep) else "Only the team folder's files: anything else is a worker's."
    if not server: return "That's a worker's job: hand it over."
    app = re.sub(r"_[0-9a-f]{8}$", "", re.sub(r"^claude_ai_", "", server))   # "claude_ai_Ramp_1a2b3c4d": Ramp, a second account
    if allowed is None and (stay_off(app.replace("_", " ")) or stay_off(app.replace("_", "."))): return "That app stays off."
    if allowed is not None and server not in allowed: return "That app isn't one Lotus may use."
    return None if is_read(tool) else "That changes something: hand it to a worker."


def allowed_servers(record):
    """The server keys in claude_worker's record (its "apps"), read now: an app switched off is gone at once."""
    try:
        with open(record) as f: return {server_key(a["name"]) for a in json.load(f).get("apps") or []}
    except (OSError, ValueError, TypeError, KeyError, AttributeError): return set()


if __name__ == "__main__" and sys.argv[1:2] == ["brain-guard"]:   # argv: brain-guard FOLDER RECORD; stdin: the call
    try: why = brain_may(json.load(sys.stdin), sys.argv[2], allowed_servers(sys.argv[3]) if len(sys.argv) > 3 else set())
    except Exception as e: why = f"Couldn't check this call ({type(e).__name__}): hand it to a worker."   # a hook that crashes
    if why:                                                                                                # lets the call through
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}}))
