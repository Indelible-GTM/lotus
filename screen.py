"""What Lotus puts on the person's screen: cards, one file each in data/screen/<id>.json, written by whoever opens one (a
worker's `lotus` command, the brain's show_on_screen) and closed by whoever finishes it. listener.Room.watch_screen sends
them to the room page and tells the brain; the account page's "Your keys" lists the open connect cards (signin.py).
The account page's "Ask Lotus to set it up" leaves the brain a note in data/screen-notes/ (note, take_notes).

    connect  {"name", "why", "where", "fields": [{"env", "label", "secret"}]}   a key or connection to save: until saved, or 2 h
    signin   {"tool", "url", "code"}                                            a command-line tool's browser sign-in: until it ends, or 15 min
    show     {"title", "text", "link", "steps": [str]}                          words, a link or a few steps: 30 min, or 1 to 240 as asked
    add      {"name", "email"}                                                  someone to add to the person's people: 30 min
    call     {"title", "text", "button", "call", "who", "me"}                   is this you, on the call Lotus is in? 10 min, or until they leave
    done     {"title", "link", "pop"}                                           a job that finished, with its link: a day
    given    {"link"}                                                           a link someone gave Lotus on the page: 30 min
    finished {}                                                                 opens the list of the day's done cards: 30 min

Every card also has "id", "kind", "at" and "until"; an expired one is dropped as the cards are read, and the room page
drops it at its "until" by itself. A card whose job is done is taken down at once (take_down: `lotus done ID`, the
brain's take_off_screen). Links are https only.
A done card (handover.job_done) is a line in the day's list, so it is never taken down, only closed: the page opens it by
itself until "pop", which is then 0. It lasts 24 hours and the page lists today's, by its own clock: a hosted machine's is Pacific. The newest DONE are kept, one for each link. One given and one finished card at a time.

One sign-in is one card (open; Dec 5, a GitHub sign-in showed as three): a new signin card takes down the show cards on
its topic (its tool's name or its link's host label, as whole words) and an older sign-in for the same tool or host; a
show card that repeats a live sign-in's code or link is refused; a new show card replaces one with its title or link.
An add card comes from the brain (listener.Session.add_person, on the owner's own voice): workers can write files here, so
Room.look_screen shows only the ones it opened, as it opened them. Nothing is sent until the person, seeing the address, taps Send.
A call card is for one participant of one call (call.Call.card_up), in data/screen-calls/, where no worker can write: one that
could, could tap for the person. One found among the other cards is nobody's. Only the person's own tap, signed in as them on their room
page or account page, sets its "me" (tapped, from signin.py); call.py is the one who looks for it.
No card holds a value: a connect card asks for fields, and what the person types goes from their page to Lotus ID to
signin.py (keys.put), never through here.

The `lotus` command (commands/lotus) is main(), on every worker's PATH (keys.worker_env):

    lotus connect NAME --field ENV[:Label][:secret] ... [--why TEXT] [--where URL]
    lotus signin -- <a CLI's login command>     its link and one-time code to the screen; returns once they're up
    lotus signin --url URL [--code CODE] [--tool NAME]      and later: lotus signin --done [ID]
    lotus show --title T [--text T] [--link URL] [--step S ...] [--minutes N]
    lotus done ID                               takes a card down (its id is in what connect, signin and show print)
    lotus keys                                  the saved names, never a value
    lotus open URL  (and `lotus URL`: it is BROWSER on a hosted Lotus, so a CLI that opens a browser reaches the screen)
    lotus request "TEXT"                        files a feature request with the Lotus team (a hosted Lotus: Lotus ID)
    lotus requests                              the person's requests and where each one stands

`lotus signin --` runs the CLI in a session of its own under a pseudo-terminal, answers its "press Enter", reads the first
link and code it shows, opens a signin card and returns: a worker's shell gives up on a command after a few minutes, and
a person may take longer. A detached owner keeps the CLI's terminal until it exits, then closes the card. It compares
HOME before and after, so a tool signed in this way can be forgotten later (forget: the files it wrote, nothing else).
In a Codex worker on Linux it can't detach: the sandbox ends with the command, and everything in it (Dec 8). There
(LOTUS_SIGNIN_JOB, codex_worker.run) it stays until the sign-in ends, and its card goes when the worker does (end_job).

On a hosted Lotus the folder is the worker user's, and Lotus (root) reads and writes it too: so a card is read only
through a handle that follows no link and only from a regular file (read), written into a new file of its own (_write),
and a signed-in tool's files are removed through folders opened one by one, never through a link (forget).

Standard library only.
"""
import contextlib, io, json, os, re, secrets, select, stat, subprocess, sys, time, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "data", "screen")
TOOLS = "tools"   # DIR/tools/<tool>.json: a signed-in tool's files {"tool", "at", "home", "paths"}
NOTES = "-notes"  # DIR + NOTES (data/screen-notes/<id>.json): a note for the brain from the account page (signin.py), told
                  # once (take_notes). Beside the cards, not among them: on a hosted Lotus the cards' folder is the worker's.
CALLS = "-calls"  # DIR + CALLS: the call cards, with the person's tap. Lotus's own too, for the same reason.
TTL = {"connect": 2 * 3600, "signin": 15 * 60, "show": 30 * 60, "add": 30 * 60, "call": 10 * 60,
       "done": 24 * 3600, "given": 30 * 60, "finished": 30 * 60}
POP = 30 * 60     # how long a done card opens by itself
# The call card's words, for every page that shows it. The product owner approves them: ask before changing one.
CALL_ME = {"title": "Is this you?", "button": "That's me",
           "text": "{name} asked Lotus for something in {call}. Tap only if that's you, in the call now: Lotus will do "
                   "whatever that person asks, until they leave."}
SHOW_MOST = 240   # minutes a show card may be asked to last
TEXT, TITLE, LINK, STEPS, FIELDS, PROSE, DONE = 300, 120, 2000, 12, 20, 2000, 12
ID = re.compile(r"[a-z0-9]{6,24}")
HTTPS = re.compile(r"https://[^\s\"'<>\\]+")
CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{3,79}")   # or a few words: "enjoy-enough-outwit-win", with _ in some
PAIRS = {")": "(", "]": "[", "}": "{"}
EMAIL = re.compile(r"[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")


def link(u):
    """An https link as given, or None (anything else, or longer than LINK: never cut short, which would change it)."""
    u = str(u or "").strip()
    return u if len(u) <= LINK and HTTPS.fullmatch(u) else None


def email(v):
    """An email address, lower case, or "" for anything else (the person types it on the card)."""
    v = str(v or "").strip().lower()
    return v if EMAIL.fullmatch(v) else ""


def text(v, n=TEXT): return " ".join(str(v or "").split())[:n]


def prose(v):
    """Plain text with its line breaks (a blank line is a new paragraph), without control characters or the ones that turn
    text around."""
    t = re.sub(r"\r\n?|[\u2028\u2029]", "\n", str(v or "")).replace("\t", " ")
    t = re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", t)
    return re.sub(r"\n\s*\n", "\n\n", t).strip()[:PROSE]


def _connect(c):
    import keys
    name = str(c.get("name") or "").strip().lower()
    if not keys.CONNECTION.fullmatch(name): raise ValueError("NAME: lower-case letters, digits and dashes, like github")
    fields = []
    for f in (c.get("fields") or [])[:FIELDS]:
        env = str(f.get("env") or "")
        if not keys.allowed(env): raise ValueError(f"{env[:64]!r} can't be a key's name (capitals, digits and _; not PATH, HOME and the like)")
        fields.append({"env": env, "label": text(f.get("label"), 80) or env.replace("_", " ").capitalize(),
                       "secret": bool(f.get("secret"))})
    if not fields: raise ValueError("give at least one --field")
    if c.get("where") and not link(c["where"]): raise ValueError("--where must be an https link")
    return {"name": name, "why": text(c.get("why")), "where": link(c.get("where")), "fields": fields}


def _signin(c):
    url = link(c.get("url"))
    if not url: raise ValueError("a sign-in needs its https link")
    code = str(c.get("code") or "").strip()
    return {"tool": text(c.get("tool"), 60) or "a sign-in", "url": url, "code": code if CODE.fullmatch(code) else "",
            **({"job": str(c["job"])} if ID.fullmatch(str(c.get("job") or "")) else {})}


def _show(c):
    title, steps = text(c.get("title"), TITLE), [text(s) for s in (c.get("steps") or [])[:STEPS] if text(s)]
    if c.get("link") and not link(c["link"]): raise ValueError("the link must be https")
    if not title: raise ValueError("give it a title")
    return {"title": title, "text": prose(c.get("text")), "link": link(c.get("link")), "steps": steps}


def _done(c):
    title, u = text(c.get("title"), TITLE), link(c.get("link"))
    if not (title and u): raise ValueError("a finished job needs a title and its https link")
    pop, most = c.get("pop"), c.get("at", 0) + POP      # kept when the card is read again (cards): 0 once it was closed
    return {"title": title, "link": u, "pop": pop if isinstance(pop, (int, float)) and 0 <= pop <= most else most}


def _given(c):
    if not link(c.get("link")): raise ValueError("the link must be https")
    return {"link": link(c["link"])}


def _add(c):
    name = text(c.get("name"), 60)
    if not name: raise ValueError("who is it?")
    return {"name": name, "email": email(c.get("email"))}


def _call(c):
    plain = lambda k, n: text(re.sub(r"[\"\u201c\u201d]", "", str(c.get(k) or "")), n)   # whoever joined typed the name: it stays inside its quotes
    name, title = plain("name", 60) or "Someone", plain("title", 80)
    words = CALL_ME["text"].format(name=f"\u201c{name}\u201d", call=f"\u201c{title}\u201d" if title and title != "Call" else "your call")
    return {**CALL_ME, "text": words, "call": text(c.get("call"), 80), "who": text(c.get("who"), 40)}


KINDS = {"connect": _connect, "signin": _signin, "show": _show, "add": _add, "call": _call,
         "done": _done, "given": _given, "finished": lambda c: {}}


def _path(cid, kind=None): return os.path.join(DIR + CALLS if kind == "call" else DIR, cid + ".json")


def _write(path, obj):
    """Atomically, never through a name a worker put there first; on a hosted Lotus the worker's group can change it too."""
    import keys
    os.makedirs(os.path.dirname(path), exist_ok=True)
    keys.place(path, json.dumps(obj), 0o660 if keys.hosted() else 0o600)


def read(path, dir_fd=None):
    """The JSON in the regular file at `path` (keys.read_regular: never through a link); None if there's none."""
    import keys
    try: return json.loads(keys.read_regular(path, dir_fd))
    except (OSError, ValueError): return None


def open(card):
    """Puts a card on the screen: its id. ValueError, in words a worker can act on, when it won't do."""
    kind = card.get("kind")
    if kind not in KINDS: raise ValueError(f"no such card: {kind!r}")
    cid = card.get("id") or secrets.token_hex(6)
    if not ID.fullmatch(cid): raise ValueError("bad card id")
    ttl, minutes = TTL[kind], card.get("minutes")
    if kind == "show" and minutes is not None:
        if not (isinstance(minutes, int) and 1 <= minutes <= SHOW_MOST): raise ValueError(f"--minutes: from 1 to {SHOW_MOST}")
        ttl = minutes * 60
    now = time.time()
    c = {"id": cid, "kind": kind, "at": now, "until": now + ttl, **KINDS[kind]({**card, "at": now})}
    live = [o for o in cards() if o["id"] != cid]   # never itself: `lotus signin --`'s owner picks its card's id first
    for o in live:
        if kind == "show" and o["kind"] == "signin" and repeats(c, o):
            raise ValueError(f"that sign-in is already on their screen (card {o['id']}) with its link and code: don't repeat it")
    _write(_path(cid, kind), c)
    for o in live:
        if replaces(c, o): close(o["id"])
    if kind == "done":
        for o in [o for o in cards() if o["kind"] == "done"][:-DONE]: close(o["id"])
    return cid


def host_label(url):
    """A link's registrable host label: "github" for https://github.com/login/device. No suffix list: a two-letter country
    after co, com, org, net, ac, gov or edu counts as one suffix ("example" for login.example.co.uk)."""
    h = (urllib.parse.urlsplit(url or "").hostname or "").split(".")
    if len(h) >= 3 and len(h[-1]) == 2 and h[-2] in ("co", "com", "org", "net", "ac", "gov", "edu"): return h[-3]
    return h[-2] if len(h) >= 2 else h[0]


def topic(c):
    """A signin card's topic words: its tool's name (when one was given, not the stand-ins) and its link's host label."""
    return {w for w in (str(c.get("tool") or "").lower(), host_label(c.get("url"))) if len(w) > 1 and w not in ("a sign-in", "tool")}


def words(c):
    """A show card's text, lower-case: title, text, link and steps."""
    return " ".join(map(str, [c.get("title") or "", c.get("text") or "", c.get("link") or "", *(c.get("steps") or [])])).lower()


def has(text, w): return re.search(r"(?<![a-z0-9])" + re.escape(w.lower()) + r"(?![a-z0-9])", text) is not None


def place(url):
    u = urllib.parse.urlsplit(str(url or ""))
    return (u.hostname or "", u.path.rstrip("/"))


def links(text):
    """The distinct https links in a text, in order, without the brackets and punctuation around them. An apostrophe inside one
    is written %27: cut there, it would be another link."""
    out = []
    for u in re.findall(r"https://[^\s\"<>\\|—]+", text.replace("`", " ")):
        for i, ch in enumerate(u):   # up to a bracket that was opened before the link
            if ch in PAIRS and u.count(ch, 0, i + 1) > u.count(PAIRS[ch], 0, i): u = u[:i]; break
        u = link(re.sub(r"['’]s$", "", u.rstrip(".,;:!?*…’”'")).replace("'", "%27"))
        if u and u not in out: out.append(u)
    return out


def repeats(show, signin):
    """Whether a show card gives a live sign-in's code, or links to its page (the same link, or host and path)."""
    text = words(show)
    found = ([show["link"]] if show.get("link") else []) + links(" ".join([show["title"], show["text"], *show["steps"]]))
    return bool(signin.get("code") and has(text, str(signin["code"]))) or any(place(u) == place(signin.get("url")) for u in found)


def replaces(new, old):
    """Whether opening `new` takes `old` down: see the top of this file."""
    if new["kind"] == "signin" and old["kind"] == "show": return any(has(words(old), w) for w in topic(new))
    if new["kind"] == "signin" and old["kind"] == "signin":
        tool = new["tool"].lower() not in ("a sign-in", "tool") and new["tool"].lower() == str(old.get("tool") or "").lower()
        return tool or place(new["url"])[0] == place(old.get("url"))[0]
    if new["kind"] == "show" and old["kind"] == "show":
        return new["title"].casefold() == str(old.get("title") or "").casefold() or bool(new["link"] and new["link"] == old.get("link"))
    if new["kind"] == "add" and old["kind"] == "add": return new["name"].casefold() == str(old.get("name") or "").casefold()
    if new["kind"] == old["kind"] == "done": return new["link"] == old.get("link")
    return new["kind"] == old["kind"] and new["kind"] in ("given", "finished")


def close(cid):
    if ID.fullmatch(str(cid or "")):
        for kind in (None, "call"):
            with contextlib.suppress(OSError): os.remove(_path(cid, kind))   # gone already, not a file, or (a worker) not theirs to take


def cards():
    """The cards on the screen now, oldest first. Expired ones are removed as they're read."""
    out, now = [], time.time()
    for d in (DIR, DIR + CALLS):
        try: files = [f for f in os.listdir(d) if f.endswith(".json")]
        except OSError: continue   # none yet, or a worker asks, and the call cards aren't its to read
        for f in files:
            c = read(os.path.join(d, f))
            # a worker can write one by hand: anything may be in it
            if not isinstance(c, dict) or not all(isinstance(c.get(k), str) for k in ("id", "kind")) or not ID.fullmatch(c["id"]): continue
            if c["kind"] not in KINDS or (c["kind"] == "call") != (d != DIR): continue
            if not all(isinstance(c.get(k, 0), (int, float)) and abs(c.get(k, 0)) < 1e12 for k in ("at", "until")): continue   # nor NaN, nor one no float holds
            if c.get("until", 0) < now: close(c["id"]); continue
            if d == DIR:   # its own fields, as open() would have written them
                try: c = {**c, **KINDS[c["kind"]](c)}
                except (ValueError, TypeError, KeyError, AttributeError): continue
            out.append(c)
    return sorted(out, key=lambda c: (c.get("at", 0), c["id"]))


def card(cid, kind):
    """The open card with this id and kind, or None (no id, or one that isn't a card's, matches nothing)."""
    if not ID.fullmatch(str(cid or "")): return None
    return next((c for c in cards() if c["id"] == cid and c["kind"] == kind), None)


def tapped(cid):
    """The person tapped a call card's button, signed in as themself (signin.py): the card, or None if it's gone."""
    c = card(cid, "call")
    if c: _write(_path(c["id"], "call"), {**c, "me": time.time()})
    return c


def take_down(cid=None):
    """Takes the card with this id off the screen, or with none every show, given and finished card: the ids taken down. A
    done card stays in the day's list, and only stops opening by itself."""
    if c := card(cid, "done"): _write(_path(c["id"]), {**c, "pop": 0}); return [c["id"]]
    gone = [c["id"] for c in cards() if (c["id"] == cid if cid else c["kind"] in ("show", "given", "finished"))]
    for i in gone: close(i)
    return gone


def note(n):
    """Leaves the brain a note, in a file of its own that nothing rewrites: its id."""
    nid = secrets.token_hex(6)
    _write(os.path.join(DIR + NOTES, nid + ".json"), {**n, "id": nid, "at": time.time()})
    return nid


def take_notes():
    """The notes left for the brain, each removed as it's read, so it is told once (listener.Room.look_screen). A file
    that isn't a note goes too."""
    d, out = DIR + NOTES, []
    try: files = [f for f in os.listdir(d) if f.endswith(".json")]
    except OSError: return []
    for f in files:
        n = read(os.path.join(d, f))
        with contextlib.suppress(OSError): os.remove(os.path.join(d, f))
        if isinstance(n, dict): out.append(n)
    return out


def close_connect(name):
    """Every connect card asking for this connection (it was saved)."""
    for c in cards():
        if c["kind"] == "connect" and c.get("name") == name: close(c["id"])


# ---------------------------------------------------------------- tools signed in with `lotus signin --`

# What a CLI's sign-in may have written: HOME's own dot-files (.netrc) and files under .config and .local/share. Never Lotus's
# own (the Claude and Codex sign-ins), installs or caches: forgetting a tool must never touch them.
SCAN = (".config", os.path.join(".local", "share"))
NEVER = {".claude", ".claude.json", ".codex", ".cache", ".npm", ".npm-global", "bin", "node_modules", "site-packages",
         ".bash_history", ".python_history", ".lesshst", ".wget-hsts", ".viminfo"}
SCAN_MOST, SCAN_DEPTH = 5000, 4


def tools_file(path, home):
    """Whether `path` (real, inside `home`) is a file a sign-in may own: a dot-file in HOME itself, or under SCAN, and
    nowhere in NEVER."""
    rel = os.path.relpath(path, home)
    parts = rel.split(os.sep)
    if rel.startswith("..") or set(parts) & NEVER: return False
    return (len(parts) == 1 and rel.startswith(".")) or any(rel.startswith(s + os.sep) for s in SCAN)


def snapshot(home):
    """{path: (mtime, size)} for the regular files a sign-in may own under home (tools_file), links never followed."""
    out = {}
    def add(p):
        try: st = os.lstat(p)
        except OSError: return
        if os.path.isfile(p) and not os.path.islink(p) and tools_file(p, home): out[p] = (st.st_mtime, st.st_size)
    for f in os.listdir(home) if os.path.isdir(home) else ():
        add(os.path.join(home, f))
    for sub in SCAN:
        top = os.path.join(home, sub)
        for root, dirs, files in os.walk(top) if os.path.isdir(top) else ():
            deep = os.path.relpath(root, top).count(os.sep) + (root != top)
            dirs[:] = [d for d in dirs if d not in NEVER and deep < SCAN_DEPTH and not os.path.islink(os.path.join(root, d))]
            for f in files: add(os.path.join(root, f))
            if len(out) >= SCAN_MOST: return out
    return out


def _tool_path(tool): return os.path.join(DIR, TOOLS, tool + ".json")


def tool_name(v):
    import keys
    t = re.sub(r"[^a-z0-9-]", "-", os.path.basename(str(v or "")).lower()).strip("-")[:40]
    return t if keys.CONNECTION.fullmatch(t) else "tool"


def remember(tool, home, before):
    """A tool signed in: the files it wrote or changed under home since `before` (snapshot), added to its record. A
    dot-file in HOME itself counts only if the sign-in made it: one it only edited (a token line added to ~/.npmrc) is
    shared, and forgetting the tool mustn't delete it."""
    after = snapshot(home)
    paths = sorted(p for p, st in after.items() if before.get(p) != st and (p not in before or os.path.dirname(p) != home))
    if not paths: return []
    old = next((t for t in signed_in() if t["tool"] == tool), {"paths": []})
    _write(_tool_path(tool), {"tool": tool, "at": time.time(), "home": home, "paths": sorted(set(old["paths"]) | set(paths))})
    return paths


def signed_in():
    """[{"tool", "at", "home", "paths"}]: the tools signed in through `lotus signin --`."""
    try: d = os.open(os.path.join(DIR, TOOLS), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)   # tools/ itself, not a link in its place
    except OSError: return []
    try: found = [read(f, d) for f in sorted(os.listdir(d))]
    finally: os.close(d)
    return [t for t in found if isinstance(t, dict) and t.get("tool") and isinstance(t.get("paths"), list)]


def forget(tool):
    """Signs a tool out by removing the files its sign-in wrote: only regular files, never through a link, only inside the
    HOME it was signed in under, and only where tools_file allows. False when there's no such tool."""
    rec = next((t for t in signed_in() if t["tool"] == tool), None)
    if rec is None: return False
    # this machine's own HOME, never the record's: a worker can write the record, and the person's tap must not delete
    # a dot-file somewhere else (a sign-in's credentials beside claude-home, say)
    home = os.path.realpath(os.environ.get("LOTUS_TOOLS_HOME") or os.path.expanduser("~"))
    if os.path.realpath(rec.get("home") or "/nonexistent") != home: rec = {**rec, "paths": []}
    for p in rec["paths"]:
        real = os.path.join(os.path.realpath(os.path.dirname(p)), os.path.basename(p))
        if real.startswith(home + os.sep) and tools_file(real, home): unlink_in(home, os.path.relpath(real, home))
    unlink_in(os.path.realpath(DIR), os.path.join(TOOLS, tool + ".json"))   # never through a tools/ swapped for a link
    return True


def unlink_in(home, rel):
    """Removes the regular file home/rel, opening each folder on the way without following a link: a worker owns HOME,
    and could swap a folder for a link between a check and the removal. Anything else there is left alone."""
    parts = rel.split(os.sep)
    if any(p in ("", ".", "..") for p in parts): return
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for p in parts[:-1]:
            nfd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd); os.close(fd); fd = nfd
        if stat.S_ISREG(os.stat(parts[-1], dir_fd=fd, follow_symlinks=False).st_mode): os.unlink(parts[-1], dir_fd=fd)
    except OSError: pass
    finally: os.close(fd)


# ---------------------------------------------------------------- `lotus signin -- CLI`

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r")
URL_IN = re.compile(r"https://[^\s\"'<>\\]+")
CODE_IN = re.compile(r"(?i)code(?:\s+is\s*:)?\W{0,40}?(?<![A-Za-z0-9])([A-Z0-9]{3,16}(?:[-_][A-Z0-9]{3,16}){1,7}|(?=[A-Z]{0,79}[0-9])[A-Z0-9]{1,80})(?![A-Za-z0-9_-])")
CODE_LINK = re.compile(r"(?i)[?&](?:user_?)?code=([A-Z0-9_-]+)(?=&|$)")   # a link that carries the code itself (vercel)
ENTER = re.compile(r"(?i)press (?:enter|return)|\[enter\]|hit enter")
# What tells a program that an agent runs it: some then print their link and exit instead of waiting for a person (stripe 1.56)
AGENT = re.compile(r"CLAUDECODE|CLAUDE_CODE_(ENTRYPOINT|SESSION_ID|CHILD_SESSION)|CODEX_(CI|THREAD_ID|SANDBOX\w*)|AI_AGENT")
UP_S = 90          # how long a CLI may take to show its link
OWN_S = 15 * 60    # how long the owner keeps a CLI that hasn't finished (as long as the card lasts)
CODE_WAIT_S = 2    # after the link shows, how long its code may take


def found(out):
    """(link, code) in a CLI's output, either may be None."""
    m = URL_IN.search(out)
    url = m.group(0).rstrip(".,);]'\"") if m else None
    c = CODE_IN.search(URL_IN.sub(" _ ", out)) or (CODE_LINK.search(url) if url else None)   # not a link's own words: response_type=code&redirect_uri
    code = c.group(1) if c and len(c.group(1)) >= 6 and CODE.fullmatch(c.group(1)) else None
    return url, code


def own(argv, tool, cid, tell, home, job=None):
    """The detached owner: runs the CLI under a pseudo-terminal, answers its "press Enter", opens the signin card once its
    link shows and tells the waiting `lotus` (tell: a pipe) in a line; then keeps the terminal until the CLI exits (or
    OWN_S), closes the card and remembers what it wrote. Its output is never logged. job: the worker that waits for it
    (signin_cli). (whether it ended without an error, the end of what it said if that's still to be told)."""
    import pty, keys
    def say(words):
        nonlocal tell
        if tell is not None:
            with contextlib.suppress(OSError): os.write(tell, (words + "\n").encode()); os.close(tell)
            tell = None
    def end(): return keys.redact(out.strip())[-300:]   # cut last: part of a saved value isn't recognised
    before = snapshot(home)
    master, slave = pty.openpty()
    env = {**{k: v for k, v in os.environ.items() if not AGENT.fullmatch(k)}, "LOTUS_SIGNIN_CARD": cid}   # `lotus URL` (BROWSER) then prints the link here instead of opening a card
    try: p = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True)
    except OSError as e:
        say(f"Couldn't start {argv[0]}: {e.strerror}."); return False, ""
    finally: os.close(slave)
    out, answered, url_at, up = "", 0, None, False
    start = time.time()
    while True:
        r, _, _ = select.select([master], [], [], 0.3)
        if r:
            try: chunk = os.read(master, 65536)
            except OSError: chunk = b""
            if not chunk: break   # the CLI closed its terminal: it has exited
            out = (out + ANSI.sub("", chunk.decode(errors="replace")))[-20000:]
            prompts = len(ENTER.findall(out))
            if prompts > answered:
                answered = prompts
                with contextlib.suppress(OSError): os.write(master, b"\r")
        if not up:
            if url_at is None and URL_IN.search(out): url_at = time.time()
            waited = url_at is not None and time.time() - url_at >= CODE_WAIT_S
            url, code = found(out if waited else re.sub(r"(?<!\S)\S+\Z", "", out))   # its last word may still be arriving
            if url and (code or waited):
                try: open({"id": cid, "kind": "signin", "tool": tool, "url": url, "code": code, "job": job})
                except ValueError as e: say(f"Couldn't put it on their screen: {e}."); p.kill(); break
                up = True
                say(f"The sign-in for {tool} is on their screen" + (" with its code" if code else "") +
                    f" (card {cid}). It finishes by itself once they approve it there; it gives up after "
                    f"{OWN_S // 60} minutes." + (" Wait for this command to end, then carry on with the task: if you stop "
                    "first, the sign-in stops too." if job else ""))
            elif time.time() - start > UP_S:
                say(f"{tool} didn't show a sign-in link within {UP_S} s; nothing is on their screen. The end of what it said: "
                    + end())
                p.kill(); break
        if p.poll() is not None and not r: break
        if time.time() - start > OWN_S: p.kill(); break
    try: p.wait(max(1, start + (OWN_S if up else UP_S) - time.time()))   # one that closed its terminal may still run
    except subprocess.TimeoutExpired: p.kill(); p.wait()
    with contextlib.suppress(OSError): os.close(master)
    close(cid)
    if p.returncode == 0 and up: remember(tool, home, before); return True, ""
    if not up:
        say(f"{tool} ended (exit {p.returncode}) without showing a sign-in link. The end of what it said: " + end())
    return False, end() if up else ""


def end_job(job):
    """The worker `job` has ended, and any sign-in it waited for with it: their cards go."""
    for c in cards():
        if c["kind"] == "signin" and c.get("job") == job: close(c["id"])


def signin_cli(argv, tool):
    """`lotus signin -- CLI`: forks the owner (a new session, its stdio on /dev/null, so the worker's shell isn't held
    open by it) and waits for its one line: the card is up, or why not. With LOTUS_SIGNIN_JOB it is the owner itself."""
    cid = secrets.token_hex(6)
    home = os.environ.get("HOME") or os.path.expanduser("~")
    if job := os.environ.get("LOTUS_SIGNIN_JOB"):
        ok, end = own(argv, tool, cid, os.dup(1), home, job)
        if ok: print(f"The sign-in for {tool} ended without an error. Check with {tool} itself that it's signed in, then carry on.")
        elif end: print(f"The sign-in to {tool} didn't go through, and its card is gone. The end of what it said: {end}")
        return 0 if ok else 1
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(r); os.setsid()
            null = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2): os.dup2(null, fd)
            if os.fork() == 0: own(argv, tool, cid, w, home)   # a grandchild: never a zombie of the worker's shell
        finally: os._exit(0)
    os.close(w); os.waitpid(pid, 0)   # the middle one exits at once
    said, end = b"", time.time() + UP_S + 15
    while time.time() < end and b"\n" not in said:
        ready, _, _ = select.select([r], [], [], 1)
        if ready:
            chunk = os.read(r, 4096)
            if not chunk: break
            said += chunk
    os.close(r)
    line = said.decode(errors="replace").strip() or f"{tool} didn't answer; nothing is on their screen."
    print(line)
    return 0 if " is on their screen" in line else 1


# ---------------------------------------------------------------- feature requests (a hosted Lotus, through Lotus ID)

def lotus_id(method, path, body=None):
    """(status, JSON) from Lotus ID (LOTUS_ID_URL) with this machine's device token (data/device.json); (0, {error}) when
    there's no Lotus ID here or it can't be reached."""
    import urllib.error, urllib.request
    base = (os.environ.get("LOTUS_ID_URL") or "").rstrip("/")
    try:
        with io.open(os.path.join(HERE, "data", "device.json")) as f: token = json.load(f).get("token")
    except PermissionError: return ask(body)   # a hosted worker: the token is root's, and requests are all it asks for
    except (OSError, ValueError, AttributeError): token = None
    if not (base and token): return 0, {"error": "feature requests go through a hosted Lotus; this one isn't connected to Lotus ID"}
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                          "Accept": "application/json", "User-Agent": "lotus-command/1"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r: return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read() or b"{}")
        except ValueError: return e.code, {}
    except (OSError, ValueError) as e: return 0, {"error": f"Lotus ID couldn't be reached ({type(e).__name__})"}


# On a hosted Lotus a worker can't read the device token, so `lotus request` and `lotus requests` ask signin.py (root) over
# a Unix socket (LOTUS_ASK, in a folder only the worker's group gets into): {"text"} files one, {} lists them. It can't be
# asked for anything else.
ASK_MAX = 64 * 1024


def ask(body=None):
    """lotus_id's answer about feature requests, through signin.py."""
    import socket
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(30); s.connect(os.environ.get("LOTUS_ASK") or "/nonexistent")
            s.sendall(json.dumps(body or {}).encode()); s.shutdown(socket.SHUT_WR)
            status, answer = json.loads(b"".join(iter(lambda: s.recv(65536), b"")))
            return status, answer
    except (OSError, ValueError) as e: return 0, {"error": f"Lotus couldn't pass it on ({type(e).__name__})"}


def serve_requests(path):
    """signin.py's side of ask(), on a thread of its own: a connection at a time, each bounded in size and time."""
    import socket, threading
    with contextlib.suppress(FileNotFoundError): os.remove(path)
    s = socket.socket(socket.AF_UNIX); s.bind(path); s.listen(8)
    os.chown(path, -1, os.stat(os.path.dirname(path)).st_gid); os.chmod(path, 0o660)
    def one(c):
        c.settimeout(10)
        got, end = b"", time.time() + 10
        while len(got) <= ASK_MAX and time.time() < end and (chunk := c.recv(65536)): got += chunk
        q = json.loads(got) if len(got) <= ASK_MAX else None
        if not isinstance(q, dict): return
        out = lotus_id("POST", "/device/requests", {"text": str(q["text"])}) if "text" in q else lotus_id("GET", "/device/requests")
        c.sendall(json.dumps(out).encode())
    def loop():
        while s.fileno() >= 0:
            try:
                c, _ = s.accept()
                with c: one(c)
            except Exception as e:   # one bad request, or Lotus ID's answer: never the end of it
                if s.fileno() >= 0: print(f"signin: a worker's request wasn't passed on ({type(e).__name__})", flush=True); time.sleep(0.2)
    threading.Thread(target=loop, daemon=True).start()
    return s


# What the person's Lotus tells them when a request moves on, by status (WHO is Lotus ID's name for whoever reviews them)
REQUEST_NEWS = {"triaging": "WHO is looking at your idea", "question": "WHO has a question about your idea and will be in touch",
                "pr": "your idea is built and waiting for review", "declined": "WHO decided not to build your idea for now",
                "shipped": "your idea is live in Lotus now", "reply": "WHO has a note for you about your idea"}


REQUEST_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def request_news(n):
    """The sentence for a request-news note, or None when it isn't one: from its status and a short name only. Workers
    can write notes too, so no free text from one ever reaches the brain."""
    said = REQUEST_NEWS.get(n.get("status"))
    if not said: return None
    words = re.sub(r"[^A-Za-z .'-]", "", text(n.get("who"), 30)).split()
    who = " ".join(words) if 0 < len(words) <= 3 else "The Lotus team"   # a name, three words at most, or the default
    return said.replace("WHO", who)


def request_reply(rid):
    """The team's reply to one of the person's requests, from Lotus ID, or None."""
    if not REQUEST_ID.fullmatch(rid or ""): return None
    s, b = lotus_id("GET", "/device/requests")
    mine = next((r for r in (b.get("requests") or []) if r.get("id") == rid), None) if s == 200 else None
    return text((mine or {}).get("reply"), 500) or None


def request(text):
    """`lotus request TEXT`: files it; what to tell the person."""
    s, b = lotus_id("POST", "/device/requests", {"text": text})
    if s == 200: return 0, f"Filed with the Lotus team (request {b.get('id', '')[:8]}). Tell them it's filed; they'll hear when it moves."
    return 1, f"Not filed: {b.get('error') or s}"


def requests():
    """`lotus requests`: the person's latest requests and where each stands (the status only)."""
    s, b = lotus_id("GET", "/device/requests")
    if s != 200: return 1, f"Couldn't read them: {b.get('error') or s}"
    rows = b.get("requests") or []
    if not rows: return 0, "No feature requests filed yet."
    return 0, "\n".join(f"{str(r.get('created') or '')[:10]}: \"{text(r.get('text'), 160)}\" is {text(r.get('said'), 80)}"
                        + (f" ({r['pr']})" if link(r.get("pr")) else "")
                        + (f". The Lotus team says: {text(r.get('reply'), 500)}" if r.get("reply") else "") for r in rows)


# ---------------------------------------------------------------- the `lotus` command

def field(spec):
    """ENV[:Label][:secret] -> {"env", "label", "secret"}."""
    secret = spec.endswith(":secret")
    env, _, label = (spec[: -len(":secret")] if secret else spec).partition(":")
    return {"env": env.strip(), "label": label.strip(), "secret": secret}


def main(argv=None):
    import argparse
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and link(argv[0]): argv = ["open", *argv]   # BROWSER: `lotus https://...`
    if argv[:1] == ["signin"] and "--" in argv:
        i = argv.index("--")
        cli, opts = argv[i + 1:], argv[1:i]
        if not cli: print("lotus signin -- needs the command to run"); return 2
        tool = opts[opts.index("--tool") + 1] if "--tool" in opts[:-1] else cli[0]
        return signin_cli(cli, tool_name(tool))
    ap = argparse.ArgumentParser(prog="lotus", description="Lotus's screen: what a worker puts in front of the person.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("connect"); c.add_argument("name"); c.add_argument("--field", action="append", default=[], required=True)
    c.add_argument("--why", default=""); c.add_argument("--where", default="")
    s = sub.add_parser("signin"); s.add_argument("--url"); s.add_argument("--code", default=""); s.add_argument("--tool", default="")
    s.add_argument("--done", nargs="?", const="all")
    w = sub.add_parser("show"); w.add_argument("--title", required=True); w.add_argument("--link", default=""); w.add_argument("--text", default="")
    w.add_argument("--step", action="append", default=[]); w.add_argument("--minutes", type=int)
    d = sub.add_parser("done"); d.add_argument("id")
    sub.add_parser("keys")
    o = sub.add_parser("open"); o.add_argument("url")
    q = sub.add_parser("request"); q.add_argument("text", nargs="+")
    sub.add_parser("requests")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "connect":
            cid = open({"kind": "connect", "name": a.name, "why": a.why, "where": a.where, "fields": [field(f) for f in a.field]})
            print(f"On their screen (card {cid}): a card asking for {a.name.lower()}. Stop here and say in your report what "
                  "you asked for; once they save it, the task comes back to you with the names in your environment.")
        elif a.cmd == "signin" and a.done:
            for c_ in cards():
                if c_["kind"] == "signin" and a.done in ("all", c_["id"]): close(c_["id"])
            print("Closed.")
        elif a.cmd == "signin":
            cid = open({"kind": "signin", "url": a.url, "code": a.code, "tool": a.tool})
            print(f"On their screen (card {cid}). Close it with `lotus signin --done {cid}` once the sign-in is through.")
        elif a.cmd == "show":
            cid = open({"kind": "show", "title": a.title, "text": a.text, "link": a.link, "steps": a.step, "minutes": a.minutes})
            print(f"On their screen for {a.minutes or TTL['show'] // 60} minutes (card {cid}). Take it down with "
                  f"`lotus done {cid}` once they're through with it.")
        elif a.cmd == "done":
            if not take_down(a.id): print(f"No card {a.id} is on their screen."); return 1
            print("Taken off their screen.")
        elif a.cmd == "keys":
            import keys
            have = keys.names()
            print("\n".join(f"{c}: {', '.join(n)}" for c, n in have.items()) or "No keys saved yet.")
        elif a.cmd in ("request", "requests"):
            code, said = request(" ".join(a.text)) if a.cmd == "request" else requests()
            print(said); return code
        elif a.cmd == "open":
            if os.environ.get("LOTUS_SIGNIN_CARD"): print(f"Open {a.url}"); return 0   # inside `lotus signin --`: its owner reads this
            cid = open({"kind": "signin", "url": a.url})
            print(f"On their screen (card {cid}).")
    except ValueError as e:
        print(f"lotus: {e}", file=sys.stderr); return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
