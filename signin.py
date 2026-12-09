"""Sign-in on a person's own Lotus machine, from the website: Claude (`claude auth login`) and ChatGPT (`codex login
--device-auth`), each on Anthropic's or OpenAI's own page. The sign-in that results is kept by the program itself on
this machine (LOTUS_CLAUDE_HOME or ~/.claude, LOTUS_CODEX_HOME): never sent anywhere, never seen by the website.

    python3 signin.py        # on a hosted Lotus, beside service.py and listen.py (docs/claude-brain.md)

A hosted Lotus has no way in, so this calls out: it long-polls Lotus ID (LOTUS_ID_URL) with the machine's device token
(data/device.json, as pairing writes it) for jobs the website queued, does each one here, and posts the answer back
(the website's sign-in jobs are the other side):

    claude-start         -> {"url"}: Anthropic's sign-in page. The person approves there and is shown a code.
    claude-code {code}   -> {"email", "org", "connectors"}: the code goes into the waiting `claude auth login`.
    codex-start          -> {"url", "code"}: OpenAI's device page and the one-time code to type there.
    status               -> {"claude", "codex", "connectors", "using"}: who is signed in (Claude's email and
                            organization), which connectors arrived, and the sign-in Lotus thinks with.
    keys                 -> {"keys", "tools", "cards", "signins"}: the keys saved for the workers (names only, keys.py),
                            the tools signed in with `lotus signin`, and the connect and signin cards open on the
                            screen (screen.py).
    routines             -> {"routines": [{name, steps, when, next}]}: the routines in the person's notes (routines.py), for
                            the dashboard's "Your routines". Read only: they're taught and changed by voice.
    home {since}         -> the dashboard's Home page (home.view): today's numbers, latest lines, conversations and jobs. `since` is
                            when the person's day began.
    home-talk {talk, since} -> a transcript to read there (home.talk): one of today's conversations, or all of today.
    key-set {connection, fields, card, via} -> the same: keys.put. From the room page (via "room") only to fill the
                            connect card it showed, with exactly that card's fields; the values go nowhere else.
    key-delete {name}    -> the same, with that connection and its values forgotten.
    person-add {card, done, emailed} -> {}: the room page's Send on an add card (screen.py). Refused unless the card is
                            open; with done, the invite went: the card closes and the brain is told.
    call-me {card}       -> {"call", "who"}: "That's me" on a call card (screen.py), tapped on the room page or the account
                            page: which call, and which participant of it they said they are. Refused unless it's open.
    invite {events, lotus, email} -> {"answers"}: did they invite Lotus to these meetings (invitecheck.py). Asked by Lotus ID only.
    voice                -> {"voices", "current", "free", "picked", "problem"}: the voices Lotus can speak with, the one in use,
                            whether they chose it, and why it isn't speaking, if it isn't (voicepick.view).
    voice-set {voice}    -> the same, with that voice in use from the next reply.
    about                -> {"state", "file", "notes", "asks"}: what Lotus knows about them from their setup answers (about.view).
    about-write {words, name} -> the same: the answers' words, for their Claude or ChatGPT to write it from, now or once signed in.
    about-set {file}     -> the same, as they typed it.   about-delete -> the same, with it gone.
    tool-forget {name}   -> the same, with that tool's sign-in files removed (screen.forget).
    tool-signin {tool}   -> {"url", "code"}: a command-line tool's own sign-in page and code, for one of tool_catalog.py's
                            cli tiles, run here with `lotus signin` (tool_signin); {"done": True} when it's signed in.
    request-news {status, who, request} -> {}: a feature request the person filed (`lotus request`) moved on. It leaves the
                            brain a note (screen.note), and Lotus tells them in a sentence built from the status alone.
    tool-setup {app}     -> {"message"}: "Ask Lotus to set it up", for a switched-on app with none connected behind it
                            (tools.overview's "waiting"). It leaves the brain a note (screen.note) to have a worker set
                            it up another way (its own command-line tool or API); the switch stays as it is.

The code from Anthropic's page goes from the job into the program and nowhere else: it isn't logged or kept (five
tries per sign-in). Nothing here logs a URL, code or email. While a sign-in is under way the machine is kept awake
(logs/awake-until, session E's sleeper).

Once a sign-in completes, lotus.env gets that sign-in's settings (wizard.signin_values: Claude's login drives the
`claude` program, ChatGPT's the Codex brain) and LOTUS_RESTART_CMD, if set, restarts Lotus with them at once; the
account's apps are listed after that, since ChatGPT's can take a minute. The page follows a ChatGPT sign-in by its
stage (status: waiting, finishing, done, failed), which costs nothing to read.
"""
import contextlib, datetime, json, os, pty, re, select, shlex, shutil, subprocess, sys, threading, time
import about, claude_worker, codex_worker, home, invitecheck, keys, plan_usage, routines, screen, tool_catalog, tools, visits, voicepick, wizard
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "machine"))
import idle   # machine/idle.py: no worker, turn, mute or recent talk

HERE = os.path.dirname(os.path.abspath(__file__))
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r")
CLAUDE_URL = re.compile(r"https://claude\.(?:com|ai)/\S*oauth/authorize\?\S+")
CODEX_URL = re.compile(r"https://auth\.openai\.com/\S+")
CODEX_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,6}\b")
CODE = re.compile(r"^[A-Za-z0-9_\-#.~]{10,512}$")   # what Anthropic's page shows: base64url, with '#' and the state
SIGNIN_TTL_S = 900
TRIES = 5
STALE_S = 300   # "Your tools" lists the apps again when the listing is older: one connected in Claude or ChatGPT directly
WORKER = {"claude": claude_worker, "codex": codex_worker}
# One listing or switch at a time, Claude's or ChatGPT's: twenty switches in a few seconds ran several `claude mcp list`
# at once and froze a 2 GB machine (Dec 4). A stale listing waits its turn, however long.
LISTING = threading.Lock()
LISTING_WAIT_S = 50              # how long a switch, or a listing someone asked for, waits for the one running
restart_at = 0.0                 # a restart is waiting until then (0: none): each new reason pushes it on, so a run of switches makes one
RESTART = threading.Lock()       # guards restart_at (switches finish in their own threads)
SETTLE_S, IDLE_CHECK_S = 20, 30


def connectors():
    """Which of the person's connectors Lotus's workers may use, by sign-in, and the kinds still missing."""
    def summary(seen, settings):
        if seen is None: return None
        apps = [{"name": claude_worker.bare(a["name"]), "kind": a["kind"]} for a in seen.get("apps", [])]
        have = {a["kind"] for a in apps}
        return {"apps": apps, "missing": [{"kind": k, "label": label} for k, (label, _) in codex_worker.GROUPS.items() if k not in have],
                "settings": settings, "at": seen.get("at")}
    return {"claude": summary(claude_worker.configured(), claude_worker.SETTINGS),
            "chatgpt": summary(codex_worker.configured(), codex_worker.SETTINGS["chatgpt"])}


def read(fd, seconds, until=None, alive=lambda: True):
    """What a program writes to fd within `seconds`, colour codes stripped; stops early once until(text) is true, or when
    it closes the pipe or (alive false) has exited."""
    out, end = b"", time.time() + seconds
    while fd is not None and time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.3)
        if not r:
            if not alive(): break
            continue
        try: chunk = os.read(fd, 65536)
        except OSError: break
        if not chunk: break
        out += chunk
        if until and until(ANSI.sub("", out.decode(errors="replace"))): break
    return ANSI.sub("", out.decode(errors="replace"))


class ClaudeLogin:
    """`claude auth login --claudeai` under a pseudo-terminal: it prints Anthropic's link and waits at "Paste code here"."""
    def __init__(self): self.p = self.fd = None; self.at, self.tries, self.lock = 0.0, 0, threading.Lock()

    def env(self):
        e = claude_worker.env()
        for k in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"): e.pop(k, None)   # their own sign-in only
        return {**e, "BROWSER": "/usr/bin/false"}

    def stop(self):
        if self.p and self.p.poll() is None:
            with contextlib.suppress(ProcessLookupError): self.p.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired): self.p.wait(2)
        if self.fd is not None:
            with contextlib.suppress(OSError): os.close(self.fd)
        self.p = self.fd = None

    def start(self):
        cli = claude_worker.claude_bin()
        if not cli: raise RuntimeError("Claude Code isn't installed on this machine")
        with self.lock:
            self.stop()
            fd, tty = pty.openpty()   # a terminal of its own: it waits at "Paste code here" only on one
            try: self.p = subprocess.Popen([cli, "auth", "login", "--claudeai"], env=self.env(), stdin=tty, stdout=tty, stderr=tty,
                                           start_new_session=True)
            finally: os.close(tty)
            self.fd, self.at, self.tries = fd, time.time(), 0
            text = read(self.fd, 30, until=lambda t: "paste code" in t.lower() and CLAUDE_URL.search(t))
            m = CLAUDE_URL.search(text)
            if not m:
                self.stop()
                raise RuntimeError("Claude Code didn't show a sign-in link")
            return m.group(0)

    def finish(self, code):
        with self.lock:
            if self.fd is None or time.time() - self.at > SIGNIN_TTL_S:
                self.stop(); raise RuntimeError("That sign-in timed out: start again")
            if self.tries >= TRIES or self.p.poll() is not None:   # too many, or it gave up on the last one
                self.stop(); raise RuntimeError("That sign-in has ended: start again")
            self.tries += 1
            os.write(self.fd, code.encode() + b"\r")
            text = read(self.fd, 60, until=lambda t: re.search(r"(?i)success|logged in|invalid|error|try again", t[-400:]))
            if re.search(r"(?i)invalid|error|try again", text[-400:]) and not re.search(r"(?i)success|logged in", text[-400:]):
                raise RuntimeError("Anthropic didn't accept that code: copy all of it, or start again")
            self.stop()
        st = claude_worker.status()
        if not st["signed_in"]: raise RuntimeError("The sign-in didn't complete: start again")
        plan_usage.save("claude", None)   # it may be another account: its own number comes with the next turn
        return st


class CodexLogin:
    """`codex login --device-auth`: OpenAI's page and a one-time code; it finishes by itself once the person approves.
    stage, for the page: waiting (for the person on OpenAI's page), finishing (signed in; Lotus switching over), done,
    failed (the code expired or wasn't approved), or None."""
    def __init__(self): self.p, self.stage = None, None

    def start(self):
        cli = codex_worker.codex_bin()
        if not cli: raise RuntimeError("Codex isn't installed on this machine")
        self.stop()
        self.p = subprocess.Popen([cli, "login", "--device-auth"], env=codex_worker.env(), stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        found = lambda t: (CODEX_URL.search(t), CODEX_CODE.search(t.rpartition("one-time code")[2]))
        p = self.p
        url, code = found(read(p.stdout.fileno(), 30, until=lambda t: all(found(t)), alive=lambda: p.poll() is None))
        if not (url and code):
            self.stop(); raise RuntimeError("Codex didn't show a sign-in code")
        self.stage = "waiting"
        threading.Thread(target=self.drain, daemon=True).start()
        return url.group(0), code.group(0)

    def drain(self):
        p = self.p
        with contextlib.suppress(Exception):
            for _ in p.stdout: pass
            p.wait(SIGNIN_TTL_S)
        with contextlib.suppress(Exception): p.kill()
        if p is not self.p: return   # stopped, or a newer sign-in started: that one reports
        if p.returncode != 0: self.stage = "failed"; return
        self.stage = "finishing"
        plan_usage.save("codex", None)   # it may be another account: its own number comes with the brain's next read
        switch("codex")
        self.stage = "done"
        list_apps("codex")

    def stop(self):
        if self.p and self.p.poll() is None:
            with contextlib.suppress(ProcessLookupError): self.p.terminate()
        self.p, self.stage = None, None


def switch(how):
    """A sign-in completed: its settings into lotus.env, and Lotus restarted with them (LOTUS_RESTART_CMD) at once, so
    it is usable before the slow part, listing the account's apps (list_apps)."""
    e = {**os.environ, **wizard.read_env()}
    wizard.write_env(wizard.signin_values(how, e))
    print(f"signin: {how} signed in", flush=True)
    recheck()
    restart()
    write_about()   # answers from before there was a sign-in


def write_about():
    """The file about the person, in the background, from answers that are waiting for it. The brain reads its notes when it starts."""
    if not about.due(): return
    def go():
        use = able()
        if not use: return about.write(None, [])   # they wait
        try: apps = [a["name"] for side in tools.overview(use).values() for a in side["on"]]
        except Exception as e: apps = []; print(f"signin: the apps to name in the notes weren't listed ({type(e).__name__})", flush=True)
        awake(); about.write(use, apps, restart_when_idle)
    threading.Thread(target=go, daemon=True).start()


def about_job(kind, job):
    try:
        if kind == "about-write": about.take(job.get("words"), job.get("name"), able()); write_about()
        if kind == "about-set": about.change(job.get("file")); restart_when_idle()
        if kind == "about-delete": about.delete(); restart_when_idle()
    except ValueError as e: raise RuntimeError(str(e))
    return about.view()


def recheck():
    """A hosted Lotus's sign-in health (cloud/health.py, on the machine's image only) looked at again now: a "needs
    renewing" left over from before this sign-in would otherwise make the restarted Lotus say so, and keep the account
    page's "Sign in again", until the next check minutes later."""
    h = os.path.join(HERE, "cloud", "health.py")
    if os.path.exists(h):
        with contextlib.suppress(Exception): subprocess.run([sys.executable, h], timeout=90, stdin=subprocess.DEVNULL, capture_output=True)


def restart():
    global restart_at
    with RESTART: restart_at = 0.0   # a restart waiting for idle is covered by this one
    if os.environ.get("LOTUS_RESTART_CMD"):
        with contextlib.suppress(Exception): subprocess.Popen(shlex.split(os.environ["LOTUS_RESTART_CMD"]), start_new_session=True,
                                                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def restart_when_idle():
    """restart(), once the asking has settled for SETTLE_S and Lotus is idle, so it never cuts into a conversation, a
    call or a task, and a run of changes makes one restart. One waits at a time."""
    global restart_at
    with RESTART: waiting, restart_at = restart_at > 0, time.time() + SETTLE_S
    if waiting: return
    def go():
        global restart_at
        while True:
            with RESTART:
                if not restart_at: return   # restarted meanwhile (a sign-in)
                left = restart_at - time.time()
                if left <= 0 and idle.idle(HERE): restart_at = 0.0; break
            time.sleep(min(left, IDLE_CHECK_S) if left > 0 else IDLE_CHECK_S)   # a later or cancelled time is seen soon
        restart()
    threading.Thread(target=go, daemon=True).start()


def stale(how):
    seen = WORKER[how].configured()
    return seen is not None and time.time() - (seen.get("at") or 0) >= STALE_S


def allowed(how):
    """The apps the workers may use now, by name (None: never listed)."""
    seen = WORKER[how].configured()
    return None if seen is None else sorted(a["name"] for a in seen.get("apps") or [])


def list_apps(how, only_stale=False, first=False):
    """The account's apps, for the workers' allowlist and the page. Claude's take ~7 s. ChatGPT's can take a minute or
    more: a Codex brain that starts with none listed lists them itself (codex_brain.codex_home), so a first listing is
    made here only when no process is making one (codex_worker.listing). Workers read the list afresh for each task, but the brain's
    allowed tools are fixed when it starts, so Lotus restarts when the list changed. One at a time (LISTING): a stale
    listing (always in the background, one per sign-in) waits for the other sign-in's. Skipped instead, ChatGPT's was
    never listed at a start on a Lotus with both (Dec 7: Claude's is always first)."""
    if first and able() != using(): return   # never listed, and nobody signed in yet (a new hosted Lotus is set to claude)
    lock = LISTING   # the one it took is the one it gives back (a test swaps LISTING; a listing outlives its question)
    if not lock.acquire(timeout=-1 if only_stale else LISTING_WAIT_S): return
    try:
        if only_stale and not stale(how): return   # another listed it since
        before, first = allowed(how), False
        try:
            if how == "claude": claude_worker.configure()
            elif before is not None: codex_worker.configure(force=True)
            elif not codex_worker.listing(): codex_worker.configure(); first = True   # never listed and nobody listing
        except Exception as ex: print(f"signin: couldn't list the {how} connectors: {type(ex).__name__}", flush=True); return
        after = allowed(how)
        if (before is not None and after != before) or (first and after):   # first: the brain started with none
            print(f"signin: the {how} apps changed; restarting Lotus so it can use them, once it's idle", flush=True)
            restart_when_idle()
    finally: lock.release()


def set_app(name, on):
    """The page's switch for one app (tools.set_and_apply), one at a time with the listings; Lotus restarts once
    things settle if what the brain may use changed."""
    if not LISTING.acquire(timeout=LISTING_WAIT_S): raise RuntimeError("Your Lotus is busy checking your apps. Try again in a minute.")
    try:
        before = {how: allowed(how) for how in WORKER}
        ok, words = tools.set_and_apply(name, on)
        changed = ok and any(allowed(how) != before[how] for how in WORKER)
    finally: LISTING.release()
    if not ok: raise RuntimeError(words)
    if changed: restart_when_idle()
    return words


QUEUED = []   # listings started in the background and not finished yet (the page's "refreshing")


def in_background(how, only_stale, first=False):
    """list_apps on its own thread: the page's question is answered from the last listing at once. A listing takes from
    seconds to over a minute (Dec 4, an account: 78 servers, listed twice; the page sat on "Checking" for 70 s)."""
    queued = QUEUED
    if how in queued: return   # one already on its way does it: coming back to the page twice lists once
    queued.append(how)
    def run():
        try: list_apps(how, only_stale, first)
        finally: queued.remove(how)
    threading.Thread(target=run, daemon=True).start()


def refreshing():
    """Whether a listing is under way or waiting: the page shows the last one meanwhile and asks again."""
    return bool(QUEUED) or LISTING.locked()


def how_used():
    """using() as a key of WORKER: whose apps Lotus's workers use (None: an API key, or nobody signed in yet)."""
    return {"codex": "codex", "claude": "claude", "token": "claude"}.get(using())


def list_stale():
    """Each sign-in's apps listed again, in the background, when the listing is older than STALE_S (an app connected in
    Claude or ChatGPT directly, not through Lotus's own link, is noticed this way)."""
    for how in WORKER:
        if stale(how): in_background(how, True)


def awake(minutes=15):
    """Keeps a hosted machine from sleeping while someone signs in, and through a call (call.py, every half minute;
    cloud/sleep.py reads logs/awake-until)."""
    visits.keep_awake(os.path.join(HERE, "logs"), minutes * 60)   # never shortening a later time already there (a visit's)


CLAUDE, CODEX = ClaudeLogin(), CodexLogin()


LAST = {}   # the last answer of each sign-in check, for status() when one is slow
CHECK_S = 5


def checked(name, fn):
    """fn's answer, or its last one when it takes over CHECK_S (a listing hogging the machine can slow `claude auth status`
    from 0.3 s to tens of seconds): the account page's status never waits long. Each check runs on its own thread."""
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("v", fn()), daemon=True); t.start()
    t.join(CHECK_S if name in LAST else 30)   # nothing to fall back on yet: wait for a real answer, never "signed out"
    v = box.get("v")
    if "v" in box and not (isinstance(v, dict) and v.get("error") and name in LAST): LAST[name] = v   # an answer that
    return LAST.get(name)                                     # couldn't tell (claude_worker.status's error) keeps the last one


def status():
    """Who is signed in, from both programs' own status, asked side by side and never waited on for long (checked); the
    apps from the last listing, never a new one. While a ChatGPT sign-in is under way (the page asks every few seconds),
    only its stage, which costs nothing to read."""
    st = CODEX.stage
    if st in ("waiting", "finishing"): return {"codex": {"signed_in": st == "finishing", "waiting": st == "waiting", "stage": st}}
    box = {}
    threads = [threading.Thread(target=lambda: box.setdefault("cx", checked("codex", lambda: codex_worker.login_status()
                                                                            if codex_worker.codex_bin() else (False, ""))), daemon=True),
               threading.Thread(target=lambda: box.setdefault("cl", checked("claude", claude_worker.status)), daemon=True)]
    for t in threads: t.start()
    for t in threads: t.join()
    cx, cl = box.get("cx") or (False, ""), box.get("cl") or {"signed_in": False}
    plan = plan_usage.load()   # how much of this week's plan is used, as the brain last heard it, or None
    return {"claude": {"signed_in": cl["signed_in"], "email": cl.get("email"), "org": cl.get("org"), "plan": plan_usage.get("claude", plan)},
            "codex": {"signed_in": cx[0], "waiting": False, "stage": st, "plan": plan_usage.get("codex", plan)},
            "connectors": connectors(), "using": using()}


def using():
    """The sign-in Lotus thinks and works with (wizard.signin_of): codex, claude, token, apikey or None."""
    return wizard.signin_of({**os.environ, **wizard.read_env()})


def able():
    """using(), or None while nobody is signed in to it: a new hosted Lotus is set to claude before anyone is. Asks the program itself."""
    use = using()
    if use == "codex": return use if codex_worker.login_status()[0] else None
    if use == "claude": return use if claude_worker.status()["signed_in"] else None
    return use


def keys_view():
    """What the account page's "Your keys" shows: names, never a value; the connect cards open on the screen, and the
    sign-ins (signins: kept apart, since a page from before them shows every card as a form)."""
    now = screen.cards()
    return {"keys": [{"name": c, "fields": n} for c, n in keys.names().items()],
            "tools": [{"name": t["tool"], "at": t.get("at")} for t in screen.signed_in()],
            "cards": [c for c in now if c["kind"] == "connect"], "signins": [c for c in now if c["kind"] == "signin"],
            "calls": [c for c in now if c["kind"] == "call"]}


def routines_view():
    """The person's routines. The folder is lotus.env's, as listen.py has it: this program's own environment lacks it."""
    kb, now = wizard.workspace(wizard.read_env()), datetime.datetime.now(routines.UTC)
    return {"routines": routines.overview(kb, routines.load(), now)}


def save_key(job):
    """A key-set job into keys.put, and nowhere else: not a log, not the answer, not an error's words."""
    fields = job.get("fields") if isinstance(job.get("fields"), dict) else {}
    name, cid = str(job.get("connection") or ""), str(job.get("card") or "")
    card = screen.card(cid, "connect")
    if cid and card is None: raise RuntimeError("That card has gone. Ask Lotus again.")
    if job.get("via") == "room" and card is None: raise RuntimeError("Your Lotus didn't ask for this here.")
    if card:
        if set(fields) != {f["env"] for f in card["fields"]}: raise RuntimeError("Fill in every field on the card.")
        name = card["name"]
    try: keys.put(name, fields)
    except ValueError as e: raise RuntimeError(str(e))


SIGNING_IN = threading.Lock()   # one tool sign-in starts at a time: a second tap waits, then gets the first one's card


def tool_card(tool):
    return next((c for c in screen.cards() if c["kind"] == "signin" and c.get("tool") == tool), None)


def tool_signin(tool):
    """A cli tile's sign-in (tool_catalog.py), started as a worker would: `lotus signin --tool ID -- <its login>`
    (screen.py) puts the program's link and code on the screen and returns while it waits for the person. The command
    comes from the catalog, never from the job. {"done": True} when the tool is signed in already, else its signin
    card's {"url", "code"}: a card already open for it is answered again, not a second login started."""
    run = tool_catalog.signin(tool)
    if run is None: raise RuntimeError("Lotus doesn't sign in to that from here.")
    (argv, extra), tile = run, tool_catalog.BY_ID[tool]
    lotus = os.path.join(keys.COMMANDS, "lotus")
    start = keys.worker(os.environ)
    env = start["env"] = {**start["env"], **extra, "BROWSER": lotus}
    if not shutil.which(tile["bin"], path=env["PATH"]): raise RuntimeError(f"{tile['name']} isn't on your Lotus yet.")
    said = ""
    with SIGNING_IN:
        if any(t["tool"] in (tool, tile["bin"]) for t in screen.signed_in()): return {"done": True}   # a worker's own sign-in is named for its program
        card = tool_card(tool)
        if card is None:   # its exit code says nothing (screen.signin_cli): the card is the answer
            with contextlib.suppress(subprocess.TimeoutExpired):
                said = subprocess.run(keys.lowest([lotus, "signin", "--tool", tool, "--", *argv]), stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, timeout=screen.UP_S + 25, **start).stdout
            card = tool_card(tool)
    if card is None:
        raise RuntimeError(" ".join(keys.redact(said).split())[:300] or f"{tile['name']} didn't show a sign-in link. Try again.")
    return {"url": card["url"], "code": card.get("code") or ""}


def handle(job):
    """One job from the website: its answer, {"ok": True, ...} or {"ok": False, "error"} in words for the person."""
    kind = job.get("kind")
    try:
        if kind == "claude-start": awake(); return {"ok": True, "url": CLAUDE.start()}
        if kind == "claude-code":
            code = str(job.get("code") or "").strip()
            if not CODE.match(code): raise RuntimeError("That doesn't look like the code from Claude's page: copy all of it")
            st = CLAUDE.finish(code)
            switch("claude"); list_apps("claude")   # Lotus restarts first; Claude's listing takes seconds
            return {"ok": True, "email": st.get("email"), "org": st.get("org"), "connectors": connectors()}
        if kind == "codex-start":
            awake(); url, code = CODEX.start()
            return {"ok": True, "url": url, "code": code}
        if kind == "status": return {"ok": True, **status()}
        if kind == "tools":   # the account page's "Your tools": the last listing at once, a new one in the background
            again, mine = job.get("again") == "1", how_used()
            if job.get("refresh") == "1":   # back from connecting one in ChatGPT or Claude
                for how, w in WORKER.items():
                    if w.configured() is not None: in_background(how, False)
            elif not again: list_stale()   # the page asking again while it refreshes doesn't start more
            # never listed and nobody listing (Dec 8: the page said ChatGPT had no apps): this visit starts the first
            if not again and mine and WORKER[mine].configured() is None and not codex_worker.listing(): in_background(mine, False, first=True)
            # asked before the apps are read, so a listing that ends in between is still "looking" and the page asks again; the
            # brain's first ChatGPT listing is in another process, which refreshing() alone can't see
            busy = refreshing() or (mine == "codex" and codex_worker.listing())
            return {"ok": True, "tools": tools.overview(using()), "refreshing": busy}
        if kind == "tools-set":   # its switch: the person, signed in to their account page, on their own machine
            words = set_app(str(job.get("app") or "")[:120], str(job.get("on")) != "false")
            return {"ok": True, "message": words, "tools": tools.overview(using())}
        if kind == "keys": return {"ok": True, **keys_view()}
        if kind == "routines": return {"ok": True, **routines_view()}
        if kind == "home": return {"ok": True, **home.view(job.get("since"))}
        if kind == "home-talk":
            if (t := home.talk(str(job.get("talk") or ""), job.get("since"))) is None: raise RuntimeError("That conversation isn't there any more.")
            return {"ok": True, **t}
        if kind == "key-set": save_key(job); return {"ok": True, **keys_view()}
        if kind == "key-delete":
            if not keys.delete(str(job.get("name") or "")): raise RuntimeError("There's no key saved by that name.")
            return {"ok": True, **keys_view()}
        if kind == "person-add":   # the room page's Send on an add card: is it there, then (done) the invite went
            card = screen.card(job.get("card"), "add")
            if card is None: raise RuntimeError("That card has gone. Ask Lotus again.")
            if job.get("done"):
                screen.close(card["id"])
                screen.note({"kind": "person-added", "card": card["id"], "emailed": bool(job.get("emailed"))})
            return {"ok": True}
        if kind == "call-me":
            card = screen.tapped(job.get("card"))
            if card is None: raise RuntimeError("That's gone. Ask Lotus again, in the call.")
            return {"ok": True, "call": card["call"], "who": card["who"]}
        if kind == "invite": return {"ok": True, **invitecheck.check(job, using())}   # did they invite Lotus to these meetings
        if kind == "voice": return {"ok": True, **voicepick.view()}
        if kind == "voice-set":
            try: voicepick.choose(str(job.get("voice") or ""))
            except ValueError as e: raise RuntimeError(str(e))
            return {"ok": True, **voicepick.view()}
        if kind in ("about", "about-write", "about-set", "about-delete"): return {"ok": True, **about_job(kind, job)}
        if kind == "tool-setup":
            app = " ".join(str(job.get("app") or "").split())
            if not tools.NAME.fullmatch(app): raise RuntimeError("Which app?")
            if (why := tools.stay_off(app)): raise RuntimeError(f"{app} stays off: {tools.REASONS[why]}.")
            screen.note({"kind": "tool-setup", "app": app, "account": "ChatGPT" if using() == "codex" else "Claude"})
            return {"ok": True, "message": f"Lotus is on it: it will set {app} up another way and tell you. If it needs you to "
                                           "sign in, that shows below under Your keys."}
        if kind == "request-news":
            if job.get("status") not in screen.REQUEST_NEWS: raise RuntimeError("no such status")
            rid = str(job.get("request") or "")
            screen.note({"kind": "request-news", "status": job["status"], "who": screen.text(job.get("who"), 30),
                         **({"request": rid} if screen.REQUEST_ID.fullmatch(rid) else {})})
            return {"ok": True}
        if kind == "tool-forget":
            if not screen.forget(str(job.get("name") or "")): raise RuntimeError("That tool isn't signed in.")
            return {"ok": True, **keys_view()}
        if kind == "tool-signin": awake(); return {"ok": True, **tool_signin(str(job.get("tool") or ""))}
        raise RuntimeError(f"Lotus doesn't know the job {kind!r}")
    except RuntimeError as e: return {"ok": False, "error": str(e)}
    except Exception as e: return {"ok": False, "error": f"Something went wrong on your Lotus ({type(e).__name__})"}


def run(base=None, token=None, once=False):
    """The long poll: jobs from Lotus ID, each done in its own thread (a code can take a minute), answers posted back."""
    base = (base or os.environ.get("LOTUS_ID_URL") or "").rstrip("/")
    token = token or wizard.device().get("token")
    if not (base and token): sys.exit("signin: needs LOTUS_ID_URL and a paired machine (data/device.json)")
    auth = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if os.environ.get("LOTUS_ASK"): screen.serve_requests(os.environ["LOTUS_ASK"])   # a hosted worker's `lotus request`
    try: keys.forget_voice()   # a Cartesia key from before Lotus had voices of its own
    except Exception as e: print(f"signin: the old voice key wasn't emptied ({type(e).__name__})", flush=True)   # tried again at the next start
    write_about()   # cut short by a restart
    list_stale()   # at start (a new machine image, a restart): apps connected meanwhile
    def one(job):
        out = handle(job)
        st, _ = wizard._http(f"{base}/device/jobs/{job.get('id')}", auth, json.dumps(out).encode(), "POST", timeout=30)
        print(f"signin: {job.get('kind')} {'done' if out.get('ok') else 'refused'}" + ("" if st == 200 else f" (answer not taken: {st})"), flush=True)
    while True:
        about.due()   # setup answers nobody signed in for go after 30 days
        st, body = wizard._http(f"{base}/device/jobs?wait=20", auth, timeout=40)
        if st == 401:   # revoked or deleted: ask again rarely, not every time this is restarted
            print("signin: this machine's device token was refused", flush=True)
            if once: return
            time.sleep(300); continue
        if st != 200:
            print(f"signin: Lotus ID unreachable ({st})", flush=True)
            if once: return
            time.sleep(5); continue
        try: jobs = json.loads(body).get("jobs") or []
        except (ValueError, AttributeError): jobs = []
        for job in jobs:
            if isinstance(job, dict): threading.Thread(target=one, args=(job,), daemon=True).start()
        if once: return


if __name__ == "__main__":
    print("signin: polling Lotus ID for sign-in jobs", flush=True)
    run()
