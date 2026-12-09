"""Lotus's brain on Anthropic's own `claude` program: LOTUS_BRAIN=claude, and the brain for any Claude sign-in that
isn't an API key (listener.brain()). The hosted Lotus runs this for Claude users.

Why not the Agent SDK: Anthropic's terms say apps built on the Agent SDK use API keys, and that a person may sign in to
the unmodified Claude Code program with their own subscription, including where a platform hosts it for them
(docs/claude-brain.md, "Why"). So with a subscription login Lotus runs that program as it is,
signed in by the person, and talks to it the way its own headless mode documents: `claude -p` with stream-json in and
out. Learned from OpenClaw (MIT; THIRD_PARTY_NOTICES.md), which drives the Claude CLI the same way.

The day's session is one long-lived `claude -p --input-format stream-json` process (resumed with --resume after a
restart, from logs/session-claude-YYYYMMDD.txt). Everything else is Lotus as it is: the room, the gate, turn-taking,
the voice and listener.Session's own tools (say, wrap_up, mute, quiet_for_call, name_speaker, teammate_task, recall,
compact), which reach `claude` through a small MCP server of ours on 127.0.0.1 (Tools below: a random bearer token,
in a 0600 config file, never on a command line), plus delegate and stop_worker for workers.

Locked down from the command line to reads (command(reads=True)): of the built-in tools only web search and reading the
team folder's files (hosted, not those either: command()); of the account's claude.ai connectors only those the person's workers may use (claude_worker's
allowlist, with its stay-off apps denied), and of those only the tools that read; no settings or plugins of the
machine's (--setting-sources ""), and nothing else allowed (--permission-mode dontAsk, --allowedTools). A PreToolUse
hook (tools.brain_may) checks every read: inside the folder, an app on the allowlist as it is now (one switched off is
gone at once), a tool whose name only reads. Before the connectors are listed there are none (--strict-mcp-config).
Workers do everything else; a follow-up resumes the worker's own session (listener.FollowUps).

How it matches the Agent SDK brain:
- Speech streams out early: --include-partial-messages streams say's arguments as they're written, and
  listener.Session.stream speaks each sentence as it ends (checked: the first words arrive ~1 s after the line is sent).
- The turn ends after say (unless last is false), wrap_up, mute, quiet_for_call or delegate: a PostToolUse hook in
  --settings answers continue: false, as the SDK brain's end_turn hook does.
- Interrupting: a control_request {"subtype": "interrupt"} on stdin, as the program's stream-json protocol has it.
- A stuck turn: Room.watch_turn, unchanged (this session keeps `alive` current from every line the program writes).
- A long day: Lotus's compact tool and the code's backstop at AUTO_HOT work as on Opus: a copy (`--resume <id>
  --fork-session`, then /compact) is compacted in the background and swapped in (Room.compact). --autocompact keeps
  the ceiling at AUTO_COMPACT_WINDOW.
- A usage limit is said out loud once (rate_limit_event "rejected"), instead of Lotus going silent as on Nov 30.

Workers: `claude -p` with the person's own login and the claude.ai connectors on the allowlist (claude_worker.py).

Settings: LOTUS_CLAUDE_MODEL (listener.MODEL), LOTUS_CLAUDE_EFFORT (low), LOTUS_CLAUDE_HOME (the program's config
directory; a hosted Lotus keeps it on its volume), LOTUS_CLAUDE_BIN.
"""
import asyncio, contextlib, datetime, glob, hmac, json, os, secrets, shutil, socket, sys, tempfile, time, types
from aiohttp import web
import apptools, brain_shell, claude_worker, keys, listener, plan_usage, roomy, team, teamshare, tools, voicelevels
from listener import Session, HERE, KB, AGENTS, AUTO_COMPACT_WINDOW

MODEL = os.environ.get("LOTUS_CLAUDE_MODEL") or listener.MODEL
EFFORT = os.environ.get("LOTUS_CLAUDE_EFFORT", "low")
ENDS_TURN = ("wrap_up", "mute", "quiet_for_call", "delegate")   # and say, unless its last is false, and message_worker, if it sent one
READS = [*tools.READ_TOOLS, "ToolSearch"]   # the built-ins the brain reads with (command(reads=True)): ToolSearch
# loads a connector's tools only when needed (ENABLE_TOOL_SEARCH, claude_worker.env); without it the account's connectors
# put ~470k tokens of tool definitions in every turn, and the session compacted itself at each line (checked 2026-12-03).
# The PostToolUse hooks: {"continue": false} ends the turn. say's and message_worker's read the call (stdin): for last, and
# for a message that went to a worker (without one it's a look at how it's going, to be told next; with nobody to take it,
# it's still to be delegated). The others need only echo.
TURN_OVER = json.dumps({"continue": False, "stopReason": "Turn over."})
END_TURN = ("import json,sys; i=json.load(sys.stdin).get('tool_input') or {}; "
            f"print('' if i.get('last') is False else {TURN_OVER!r})")
END_IF_SENT = ("import json,sys; d=json.load(sys.stdin); i=d.get('tool_input') or {}; "
               f"print({TURN_OVER!r} if str(i.get('message') or '').strip() and {listener.FollowUps.NOBODY!r} not in json.dumps(d.get('tool_response')) else '')")
FILES_NOTE = """WebSearch, Read, Grep and Glob (the team folder's files only), and the person's connected apps' tools that read
(searching mail, reading an event or a doc)."""
HOSTED_NOTE = """WebSearch, and the person's connected apps' tools that read (searching mail, reading an event or a doc). You can't
open files yourself: hand that to a worker."""
ADDENDUM = """

## Your tools here

Your tools are say, drop_owed, wrap_up, mute, quiet_for_call, name_speaker, show_on_screen, take_off_screen, teammate_task, room_code, remove_from_room, add_person, recall, compact, delegate,
message_worker and stop_worker, and join_call and cancel_join where calls are set up. For a quick read of your own you also have
""" + FILES_NOTE + """ Anything that sends, writes or changes something is refused to you: hand it
to a worker. To hand a task to a worker, call delegate with the brief, which worker and its model. A follow-up on what a
worker did, or a change to what a running one is doing, goes to that same worker with message_worker; stop_worker is for
work nobody wants any more. message_worker without a message says how a worker is going. A worker's report reaches you as
an [automated] message. After say (unless you set last to false), wrap_up, mute, quiet_for_call, delegate or a message to
a worker, your turn is over: write nothing more.

Workers use the connectors this person added at claude.ai (email, calendar, documents, chat, notes, CRM, tasks). If a
task needs one that isn't connected, the worker says so; tell whoever asked, once, that it needs connecting in Claude's
settings."""
RUN_NOTE = """

You also have run, for one quick command that only reads (Quick commands, above): it's your own, unlike the files and
apps above it isn't limited to the team folder, and it's checked before it runs."""
DELEGATE = {"name": "delegate", "description": "Hand one task to a background worker: a Claude Code session in the team's "
            "folder, with the person's own connectors. You keep listening; it reports back here when it's done.",
            "inputSchema": {"type": "object", "required": ["description", "brief"], "properties": {
                "worker": {"type": "string", "enum": list(AGENTS), "description": "Which worker: " + "; ".join(
                           f"{k}: {a.description}" for k, a in AGENTS.items())},
                "description": {"type": "string", "description": "A few words on the task, for the dashboard."},
                "brief": {"type": "string", "description": "Self-contained, since the worker hears nothing of the room: what was "
                          "asked and by whom, the context from the conversation it needs, what done looks like, and to report "
                          "back in a sentence or two the room can hear."},
                "model": {"type": "string", "enum": list(claude_worker.MODELS), "description": "haiku for quick lookups and "
                          "arithmetic, sonnet for routine checks and drafts, opus (the default) for research, client work and "
                          "anything that needs judgment."}}}}
STOP = {"name": "stop_worker", "description": "Stop a running worker, e.g. when the room reversed what it was doing.",
        "inputSchema": {"type": "object", "required": ["id"], "properties": {
            "id": {"type": "string", "description": "The worker's id, as delegate returned it."}}}}


def instructions():
    """listener's prompt, the team folder's CLAUDE.md (the lock-down keeps the program from loading it), and the
    tools as they are here."""
    kb = ""
    with contextlib.suppress(OSError):
        kb = f"\n\n# {os.path.basename(KB)}/CLAUDE.md\n\n" + keys.read_text(os.path.join(KB, "CLAUDE.md"))
    tools_here = ADDENDUM.replace(FILES_NOTE, HOSTED_NOTE) if keys.hosted() else ADDENDUM
    if voicelevels.on(): tools_here = tools_here.replace("name_speaker, ", "name_speaker, check_voice, ", 1)
    if teamshare.on(): tools_here = tools_here.replace("add_person, ", "add_person, team_notes, ", 1)
    return listener.system_prompt() + kb + tools_here + (RUN_NOTE if brain_shell.ON else "") + apptools.RULE


def transcript(sid):
    """The program's own record of session `sid` on this machine (its config directory's projects/), or None."""
    home = claude_worker.home() or os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return next(iter(glob.glob(os.path.join(home, "projects", "*", f"{glob.escape(sid)}.jsonl"))), None)


def private_file(text, suffix):
    """A file only this user can read (the MCP config holds the bearer token), in logs/."""
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="claude-brain-", suffix=suffix, dir=os.path.join(HERE, "logs"))
    with os.fdopen(fd, "w") as f: f.write(text)   # mkstemp: mode 0600
    return path


def command(mcp=None, prompt=None, resume=None, fork=False, ends=ENDS_TURN, reads=False, builtin=(), deny=()):
    """The brain's `claude` command line. mcp: the MCP config file (ours); prompt: the system prompt's file; ends: the
    tools after which the turn is over, besides say (call.py's call brain has its own); reads: the room's brain reads
    for itself (READS, and its connectors' read tools, checked by tools.brain_may); without it, our tools and `builtin` only; deny: what
    --settings denies besides (guest.ClaudeGuest)."""
    py = shutil.which("python3") or sys.executable
    settings = {"hooks": {"PostToolUse": [
        {"matcher": "mcp__lotus__say", "hooks": [{"type": "command", "command": roomy.hook([py, "-I", "-c", END_TURN])}]},
        {"matcher": "mcp__lotus__message_worker", "hooks": [{"type": "command", "command": roomy.hook([py, "-I", "-c", END_IF_SENT])}]},
        {"matcher": "mcp__lotus__(" + "|".join(ends) + ")", "hooks": [{"type": "command", "command": roomy.hook(["echo", TURN_OVER])}]}]}}
    if deny: settings["permissions"] = {"deny": list(deny)}
    allowed, seen = ["mcp__lotus", *builtin], claude_worker.configured() if reads else None
    if reads:
        # Hosted, no files: the brain is root there, and a worker could swap a checked file for a link to our keys before it's read.
        builtin = ["WebSearch", "ToolSearch"] if keys.hosted() else READS; allowed += builtin
        guard = roomy.hook([py, "-I", os.path.abspath(tools.__file__), "brain-guard", KB, claude_worker.record()])
        settings["hooks"]["PreToolUse"] = [{"matcher": "Read|Grep|Glob|mcp__(?!lotus__).*", "hooks": [{"type": "command", "command": guard}]}]
    if seen is not None:   # the workers' allowlist: their connectors allowed (the hook still checks each call), the rest denied
        w = claude_worker.settings(seen)
        allowed += w["permissions"]["allow"]; settings["deniedMcpServers"] = w["deniedMcpServers"]
    args = [claude_worker.claude_bin() or "claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--include-partial-messages", "--model", MODEL, "--effort", EFFORT, "--tools", ",".join(builtin)]
    if seen is None: args += ["--strict-mcp-config"]   # none of the account's connectors: not listed yet, or not this brain's
    args += ["--mcp-config", mcp or '{"mcpServers": {}}', "--setting-sources", "", "--settings", json.dumps(settings),
             "--permission-mode", "dontAsk", "--allowedTools", ",".join(allowed), "--autocompact", str(AUTO_COMPACT_WINDOW)]
    if prompt: args += ["--system-prompt-file", prompt]
    if resume: args += ["--resume", resume] + (["--fork-session"] if fork else [])
    return args


class Tools:
    """Lotus's tools for the `claude` program: a small MCP server (streamable HTTP, plain JSON answers) on 127.0.0.1.
    Every request needs the bearer token, and one carrying an Origin header (a web page) is refused. `call(name, args)`
    answers (text, ok), or with `content` (call.CallBrain.tool) (MCP content, ok): a picture as well as text."""
    def __init__(self, specs, call, content=False):
        self.specs, self.call, self.token, self.runner, self.port = specs, call, secrets.token_urlsafe(32), None, None
        self.content = content

    async def start(self):
        app = web.Application(client_max_size=4 << 20)
        app.router.add_post("/mcp", self.handle)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        sock = socket.socket(); sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        await web.SockSite(self.runner, sock).start()

    def config(self):
        # alwaysLoad: say and the rest stay in every turn, never behind tool search (which the brain's connectors need):
        # deferred, Lotus's acknowledgement waited ~1.7 s for a ToolSearch call first (checked 2026-12-03)
        return json.dumps({"mcpServers": {"lotus": {"type": "http", "url": f"http://127.0.0.1:{self.port}/mcp", "alwaysLoad": True,
                                                     "headers": {"Authorization": f"Bearer {self.token}"}}}})

    async def handle(self, req):
        if req.headers.get("Origin") or not hmac.compare_digest(req.headers.get("Authorization", ""), f"Bearer {self.token}"):
            return web.Response(status=401)
        try: m = await req.json()
        except ValueError: return web.Response(status=400)
        if not isinstance(m, dict): return web.Response(status=400)
        mid, meth, p = m.get("id"), m.get("method"), m.get("params") or {}
        if mid is None: return web.Response(status=202)   # a notification
        if meth == "initialize":
            res = {"protocolVersion": p.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {}},
                   "serverInfo": {"name": "lotus", "version": "1"}}
        elif meth == "tools/list": res = {"tools": self.specs}
        elif meth == "tools/call":
            out, ok = await self.call(p.get("name"), p.get("arguments") or {})
            res = {"content": out if self.content else [{"type": "text", "text": out}], **({} if ok else {"isError": True})}
        elif meth == "ping": res = {}
        else: return web.json_response({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no {meth}"}})
        return web.json_response({"jsonrpc": "2.0", "id": mid, "result": res})

    async def stop(self):
        if self.runner: await self.runner.cleanup()


class Claude:
    """One `claude -p` process, stream-json both ways: user messages and control requests in; its messages out."""
    def __init__(self): self.p, self.n, self.waiting, self.closers = None, 0, {}, []

    async def start(self, args, env, cwd=None):
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        with open(os.path.join(HERE, "logs", "claude-brain.log"), "a") as err:
            self.p = await asyncio.create_subprocess_exec(*args, cwd=cwd or KB, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                          stderr=err, env=env, limit=1 << 24)

    def send(self, obj):
        if not self.p or self.p.returncode is not None or self.p.stdin.is_closing(): raise ConnectionError("claude isn't running")
        self.p.stdin.write((json.dumps(obj) + "\n").encode())

    def user(self, text):
        self.send({"type": "user", "message": {"role": "user", "content": text}})

    async def control(self, subtype, timeout=10, **kw):
        self.n += 1; rid = f"lotus-{self.n}"
        f = asyncio.get_running_loop().create_future(); self.waiting[rid] = f
        try:
            self.send({"type": "control_request", "request_id": rid, "request": {"subtype": subtype, **kw}})
            return await asyncio.wait_for(f, timeout)
        finally: self.waiting.pop(rid, None)

    async def lines(self):
        """Its messages, as dicts. Answers to our control requests resolve control(); a control request of its own (it
        asks nothing with these settings) is refused."""
        while line := await self.p.stdout.readline():
            try: m = json.loads(line)
            except ValueError: continue
            if not isinstance(m, dict): continue
            t = m.get("type")
            if t == "control_response":
                r = m.get("response") or {}
                f = self.waiting.get(r.get("request_id"))
                if f and not f.done(): f.set_result(r)
            elif t == "control_request":
                with contextlib.suppress(ConnectionError):
                    self.send({"type": "control_response", "response": {"subtype": "error", "request_id": m.get("request_id"),
                                                                        "error": "Lotus doesn't answer this."}})
            elif t != "keep_alive": yield m

    async def disconnect(self):
        if self.p and self.p.returncode is None:
            with contextlib.suppress(Exception): self.p.stdin.close()
            try: await asyncio.wait_for(self.p.wait(), 5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError): self.p.terminate()
                try: await asyncio.wait_for(self.p.wait(), 5)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError): self.p.kill()
        for close in self.closers:
            with contextlib.suppress(Exception): await close()
        self.closers = []


def listing(connectors):
    """apptools' listing: a second account of an app is a connector of its own ("claude.ai Gmail e6125a25"). Its address is in what
    the connector tells the model, not in the list. One whose sign-in ran out is still theirs."""
    out, on = {}, tools.switched_on()
    for c in sorted(connectors, key=lambda c: c["name"]):
        if c.get("status") == "failed" and not claude_worker.kind_of(c, on): continue   # the workers are denied it while it's down: a change once it's back
        name, ok = claude_worker.bare(c["name"]), bool(claude_worker.kind_of({**c, "status": "connected"}, on))
        expired = c.get("status") == "needs-auth"
        if not ok and (expired or not c["name"].startswith("claude.ai ") or tools.stay_off(name)): continue
        app = out.setdefault(name, {"name": apptools.flat(name, 80), "on": ok, "accounts": {}})
        app["accounts"][c["name"]] = f"{apptools.flat(c['name'], 80)} has to be connected again in Claude's settings" if expired else ""
    return out


class ClaudeSession(apptools.AppWatch, listener.FollowUps, Session):
    """listener.Session with the `claude` program behind it. Room uses it exactly as it uses the Opus session."""
    EVERY_S, RESTARTS = 300, True   # `claude mcp list` takes about 8 s; a running program never reads the account's connectors again
    limited = 0.0           # until when the plan's usage limit was said out loud (rate_limit)
    signed_out_told = 0.0   # when a dead sign-in was last said out loud

    def make_client(self, resume, end_turn):
        self.follow_ups()
        self.says, self.says_taken = 0, 0   # say calls seen in the program's messages; say calls handled (tool)
        return Claude()

    def rules(self): return instructions()
    def brain_tools(self): return super().brain_tools() + [self.check_apps()]
    def specs(self): return super().specs() + ([DELEGATE, STOP, self.MESSAGE] if self.WORKER_TOOLS else [])
    def launch(self, mcp, prompt): return command(mcp, prompt, self.sid, reads=True), claude_worker.env()   # guest.ClaudeGuest has its own

    async def start(self):
        if self.sid and not transcript(self.sid):
            # resuming a session the program can't find makes it exit at once, every time: Lotus would stay deaf all day
            print(f"         (Claude session {self.sid} isn't on this machine any more: starting a new one)")
            self.event("claude_error", error=f"no session {self.sid} to resume")
            self.sid = None
            with contextlib.suppress(OSError): os.remove(self.sidfile)
        tools = Tools(self.specs(), self.tool)
        await tools.start()
        mcp, prompt = private_file(tools.config(), ".json"), private_file(await asyncio.to_thread(self.rules), ".md")
        async def tidy():
            await tools.stop()
            for f in (mcp, prompt):
                with contextlib.suppress(OSError): os.remove(f)
        self.client.closers.append(tidy)
        self.files = mcp, prompt   # the compaction copy runs with the same tools and prompt, so it reads from the cache
        try: await self.client.start(*self.launch(mcp, prompt))
        except Exception:
            await tidy(); raise
        self.pump = asyncio.create_task(self.read())
        if self.apps_in is None:
            seen = self.apps_record() or {}; self.apps_begin(listing(seen.get("found") or seen.get("apps", [])), bool(self.sid))
        print(f"         (Claude brain: the claude program, {MODEL} at {EFFORT} effort, session {self.sid or 'new'})")

    def apps_record(self): return claude_worker.configured()

    async def apps_look(self):
        seen = self.apps_record()
        if seen is None: return None   # never listed
        found = await asyncio.to_thread(claude_worker.list_all)
        if not any(c["name"].startswith("claude.ai ") for c in found): return None   # a listing that went wrong (claude_worker.configure)
        had = {c["name"]: c["status"] for c in seen.get("found") or seen.get("apps", [])}
        found = [{**c, "status": had.get(c["name"], "failed")} if c["status"] == "failed" else c for c in found]   # down for a moment: as it was
        return listing(found), found

    async def apps_take(self, raw):
        """The workers' allowlist, then the program again, on the same session: it reads the account's connectors only as it starts.
        Its workers are programs of their own, in this session's books, and run on."""
        await asyncio.to_thread(claude_worker.configure, raw)
        self.closing = True   # not a death (read)
        await self.client.disconnect(); self.pump.cancel()
        await asyncio.gather(self.pump, return_exceptions=True)
        self.client, self.closing, self.says, self.says_taken, self.cost = Claude(), False, 0, 0, 0.0   # it counts its cost from zero
        await self.start()

    async def messages(self):
        async for m in self.client.lines():
            t = m.get("type")
            if m.get("parent_tool_use_id"): continue
            if t == "stream_event":
                self.alive = time.time(); self.stream(m.get("event") or {}); continue
            if t == "rate_limit_event": self.rate_limit(m.get("rate_limit_info") or {}); continue
            if t == "system":
                if m.get("subtype") == "compact_boundary": self.boundary(m.get("compact_metadata") or {})
                self.alive = time.time(); continue
            if t not in ("assistant", "result"): continue   # its echo of our lines, tool results, summaries
            self.last = self.alive = time.time()
            self.idle_turn = t == "result"
            if t == "assistant":
                for b in (m.get("message") or {}).get("content") or []:
                    if b.get("type") == "tool_use" and b.get("name") == "mcp__lotus__say": self.says += 1
                    elif b.get("type") == "tool_use" and b.get("name") != "ToolSearch" and not str(b.get("name", "")).startswith("mcp__lotus__"):   # a read of its own
                        self.own(b.get("name"), b.get("input"))
                    if b.get("type") == "text" and b.get("text", "").strip():
                        text = b["text"].strip()
                        if text != "Quiet.": print(f"         (not spoken: {text[:200]})")
                        self.event("text", text=text)
            else:
                self.says = self.says_taken = 0   # a say announced but never called (an interrupt) mustn't skew the next turn
                err = (str(m.get("result") or "")[:300], m.get("subtype")) if claude_worker.failed(m) else None
                if err and "No conversation found" in err[0] and self.sid:   # its transcript went missing after all
                    with contextlib.suppress(OSError): os.remove(self.sidfile)
                    self.sid = m["session_id"] = None
                if err and claude_worker.SIGNED_OUT.search(err[0]) and time.time() >= self.signed_out_told + 3600:
                    self.signed_out_told = time.time()   # no turn can run: said by code, once an hour (Dec 4)
                    print("         (Claude's sign-in has stopped working on this machine)")
                    asyncio.create_task(self.announce("My Claude sign-in has stopped working, so I can't answer. Please sign in to Claude again."))
                self.turn_over(m.get("session_id"), types.SimpleNamespace(duration_ms=m.get("duration_ms"), duration_api_ms=m.get("duration_api_ms")),
                               m.get("total_cost_usd"), m.get("usage"), err)

    def rate_limit(self, info):
        """The plan's usage: logged when it's close, and said once when it has run out (on Nov 30 Lotus just went
        quiet at 22:34 and nobody knew why)."""
        st = info.get("status") or ""
        plan_usage.claude(info)   # on every turn: Tools shows it
        if st == "allowed": return
        self.event("rate_limit", **{k: info.get(k) for k in ("status", "rateLimitType", "resetsAt", "utilization") if k in info})
        if st != "rejected" or time.time() < self.limited: return
        reset = info.get("resetsAt")
        self.limited = reset if isinstance(reset, (int, float)) and reset > time.time() else time.time() + 3600
        when = datetime.datetime.fromtimestamp(self.limited).strftime("%-I:%M %p").lower()
        text = f"I've hit the usage limit on this Claude plan, so I can't answer until about {when}."
        print(f"         (usage limit reached: {info.get('rateLimitType')}, until {when})")
        asyncio.create_task(self.announce(text))

    async def tool(self, name, args):
        """A call from `claude` to one of our tools: (text, ok). A say call comes over HTTP while its streamed words come
        on stdout: it waits (a second at most) until the pump has read this say's whole message, so the stream's speech is
        the one used, never both."""
        self.acted, self.alive = True, time.time()
        if name == "say":
            self.says_taken += 1
            end = time.time() + 1
            while self.says < self.says_taken and time.time() < end: await asyncio.sleep(0.01)
        try:
            if name in self.WORKER_TOOLS: text = await self.worker_tool(name, args)
            else:
                t = next((t for t in self.brain_tools() if t.name == name), None)
                if t is None: raise ValueError(f"no tool {name}")
                text = (await t.handler(args))["content"][0]["text"]
            ok = True
        except Exception as e:
            print(f"         ({name} failed: {type(e).__name__}: {str(e)[:160]})")
            text, ok = f"Failed: {e}", False
        self.alive = time.time()
        return text, ok

    async def ask(self, text):
        try:
            self.client.user(text)
            await self.client.p.stdin.drain()
        except (ConnectionError, OSError, AttributeError) as e:
            # The program is gone: listener.send has marked a turn open that nothing would close. Close this session,
            # put the lines back, and the next line opens a new one (resumed) and tries again.
            print(f"         (Claude turn didn't start: {type(e).__name__}: {str(e)[:160]}; the lines wait for the next try)")
            self.event("claude_error", error=f"send: {e}")
            self.idle_turn, self.ours, self.sent_text, self.closing, self.dead = True, False, None, True, True
            self.turn_gone()
            self.give_back(text)
            await self.client.disconnect()

    async def interrupt(self):
        with contextlib.suppress(Exception): await self.client.control("interrupt")

    def reports_since(self, t0):
        return []   # workers report through send(), which note_since already keeps

    async def compacted_copy(self, keep):
        """Room.compact's copy: `claude --resume <id> --fork-session` (this session's tools and prompt, so the prompt
        cache holds; /compact calls no tool), /compact, and the fork's id. This session is untouched."""
        c, sid, meta = Claude(), None, None
        await c.start(command(*self.files, resume=self.sid, fork=True, reads=True), claude_worker.env())
        try:
            c.user(listener.compact_prompt(keep))
            async for m in c.lines():
                if m.get("type") == "system" and m.get("subtype") == "compact_boundary": meta = m.get("compact_metadata") or {}
                elif m.get("type") == "result": sid = m.get("session_id"); break
        finally:
            await c.disconnect()
        return listener.compacted(self.sid, sid, meta)

    # Workers: `claude -p` with the person's login and allowed connectors (claude_worker.py); starting, following up
    # and stopping them is listener.FollowUps'.

    def choose(self, args):
        return (args.get("worker") if args.get("worker") in AGENTS else next(iter(AGENTS)),
                args.get("model") if args.get("model") in claude_worker.MODELS else "opus")

    def worker(self, agent): return {"cwd": KB, "instructions": AGENTS[agent].prompt or team.WORKER_PROMPT}   # guest.ClaudeGuest has its own

    async def work(self, wid, agent, desc, model, brief, resume, live):
        session = None
        try:
            r = await claude_worker.run(brief, model=model, resume=resume, live=live, **self.worker(agent))
            status, summary, session = r["status"], r["summary"], r.get("session")
            self.event("worker_tools", worker=wid, tools=r["tools"], usage=r["usage"])
        except asyncio.CancelledError:
            status, summary = "stopped", "Stopped."
        except Exception as e:
            status, summary = "failed", f"{type(e).__name__}: {str(e)[:300]}"
        await self.reported(wid, agent, desc, status, summary)
        return session
