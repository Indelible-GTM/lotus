"""Lotus with GPT as its brain: LOTUS_BRAIN=codex. The managed Lotus default (a ChatGPT sign-in is all it needs);
Opus stays the default for a plain install.

The day's session runs on `codex app-server` (JSON-RPC over stdio), signed in with the install's Codex (ChatGPT) login,
on GPT-6.2-Sol at the Ultrafast tier when the account offers it, else the account's default model (model/list) at its
standard tier. Everything else is Lotus as it is: the room, the gate, turn-taking, the voice, and the same say /
wrap_up / mute / quiet_for_call / name_speaker / recall tools (listener.Session's own, handed to Codex as dynamic tools).

Workers (LOTUS_WORKERS): "codex" runs each one with `codex exec` on the same ChatGPT sign-in, with the account's
connectors limited to an allowlist (codex_worker.py), so a ChatGPT-only Mac runs tasks end to end. "claude" keeps the
Claude Code workers (on Fly, one per person with that person's own accounts, as partner.py defines them). The default
is codex, except on a portal-run machine (partner.py), which keeps its Claude workers.

Sign-in: one Codex home per install (codex_worker.home(): LOTUS_CODEX_HOME, which wizard.py sets to codex-home/ beside
the code, signed in with `codex login`). Older setups: on a Mac the Mac's own ~/.codex login, linked into logs/codex-home;
on Fly its own login on the volume ($LOTUS_HOME/codex-home, `codex login --device-auth`). The home's config.toml is the
workers'; the brain's lock-down is passed per process (BRAIN_OVERRIDES), so both share one login and one refresh token.

When the context fills: the Opus session's compaction (compact, the hot swap onto a compacted fork) is Opus-only. A Codex
day compacts itself: Codex summarises the thread inline when it passes LOTUS_CODEX_COMPACT_AT tokens (280k; the turn
that crosses it waits for the summary), and Lotus is told at its next turn which workers are still running, since their
ids may not survive the summary. recall (search_today.py) works as on Opus, so nothing said today, or saved on earlier days, is lost for good.

Measured 2026-11-19 from a laptop, not on Fly (docs/codex-brain.md; logs/eval/codex-brain-20261119): faster than Opus on
the model alone, about the same as Opus that morning in the whole loop.

Where it differs from the Opus session:
- say arrives whole: Codex doesn't stream a tool call's arguments, so Lotus starts speaking once the whole reply is
  written, not after its first sentence. At Ultrafast that is still sooner on short replies.
- The turn isn't cut off after say: interrupting a Codex turn rewrites the tool's result ("aborted by user"), so Lotus
  would never learn it was held or talked over. It ends by itself about a second later; lines heard meanwhile wait.
- Locked down from Codex's side to reads (BRAIN_OVERRIDES, reads()). Of the account's connected apps, only those the
  workers may use (codex_worker's allowlist in config.toml; ChatGPT's own built-in apps and the stay-off ones never), and
  of those only the tools the app itself marks read-only: each allowed app's tools are off (default_tools_enabled), and
  the thread's config turns on its read-only ones by name, from the tool list (mcpServerStatus/list). Checked
  2026-12-03 with Gmail and Calendar: the thread found their 21 read tools and none of send_email, create_draft,
  create_event; with every tool on it found 33. If the list can't be had, no app tool at all. Under it all, no app tool
  is pre-approved (never default_tools_approval_mode "approve", which the workers have), approvals are "never" (a tool
  that wants one is refused), and any request that reaches us is declined. Web search answers from OpenAI's cache
  (web_search "cached"): no page is fetched live, so nothing the brain read can be sent out in a URL. No plugins,
  browser or computer use, a read-only sandbox with no network, and no AGENTS.md (the KB's CLAUDE.md is added to the
  instructions instead, as Claude Code would load it). Codex's own commands, patches and file views are off and have no
  machine to run on (Codex.turn). Its sub-agents stay offered, held the same way; the prompt tells it not to, and any
  use is printed and logged (codex_item). An app switched off during the day leaves the workers at once, and the brain's reads when the
  thread is loaded again: its config is fixed until then. So is what a new app brings (apps_take).

Settings: LOTUS_CODEX_MODEL (gpt-6.2-sol), LOTUS_CODEX_TIER (ultrafast; "priority" is Fast, "default" standard),
LOTUS_CODEX_EFFORT (low), LOTUS_CODEX_COMPACT_AT (280000), LOTUS_WORKERS (codex | claude).
"""
import asyncio, contextlib, datetime, json, os, re, threading, time, types
import apptools, background, brain_shell, claude_worker, codex_worker, keys, listener, plan_usage, team, teamshare, tools, voicelevels
from listener import Session, HERE, KB, TURN, RUNNING, AGENTS, PARTNER, save_workers

MODEL = os.environ.get("LOTUS_CODEX_MODEL", "gpt-6.2-sol")
TIER = os.environ.get("LOTUS_CODEX_TIER", "ultrafast")
EFFORT = os.environ.get("LOTUS_CODEX_EFFORT", "low")
COMPACT_AT = int(os.environ.get("LOTUS_CODEX_COMPACT_AT") or 280_000)
WORKERS = "codex" if keys.hosted() else os.environ.get("LOTUS_WORKERS") or ("claude" if PARTNER else "codex")   # hosted: never the Agent SDK's, as root
HOME = codex_worker.home()
FILES = ["shell_tool", "unified_exec", "view_image"]   # Codex's own tools that open a file: see Codex.turn
# The brain's lock-down, per process: the home's config.toml is the workers' (codex_worker.config), which enables the
# allowed apps; reads() narrows each to its read-only tools, per thread. Never apps._default.default_tools_approval_mode.
BRAIN_OVERRIDES = ['web_search="cached"', "project_doc_max_bytes=0", "features.apps=true", "apps._default.enabled=false",
                   "apps._default.destructive_enabled=false", *(f"features.{f}=false" for f in codex_worker.OFF + FILES),
                   f"model_auto_compact_token_limit={COMPACT_AT}"]
ADDENDUM = """

## Your tools here

Your tools are say, drop_owed, wrap_up, mute, quiet_for_call, name_speaker, show_on_screen, take_off_screen, add_person, recall, delegate, message_worker and stop_worker, and
join_call and cancel_join where calls are set up. For a quick read of your own you also have web search and the person's connected
apps' tools that read (searching mail, reading an event or a doc){cmds}, and anything
that sends, writes or changes something is refused to you: hand it to a worker. To hand a task to a worker, call
delegate with the brief, which worker (whose accounts it needs, as above) and {how}. A follow-up on what a worker did,
or a change to what a running one is doing, goes to that same worker with message_worker; stop_worker is for work nobody
wants any more. message_worker without a message says how a worker is going. A worker's report reaches you as an
[automated] message. After say (unless you set last to false), wrap_up, mute, quiet_for_call, delegate or a message to a
worker, your turn is over: write nothing more.

If message_worker isn't among your tools (a session started before it existed), delegate a follow-up to a new worker
with everything it needs.

There is no compact tool here, whatever the rest of this prompt says: your session summarises itself when it gets big, and
you're told when it has. recall still searches everything said today and the conversations saved before."""
CODEX_WORKERS = """

Workers here run on Codex with the account's own connected apps (email, calendar, documents, chat, notes, CRM, tasks: the
ones its owner connected in ChatGPT). If a task needs an app that isn't connected, the worker says so; tell whoever asked,
once, that it needs connecting in ChatGPT's settings."""
DELEGATE = {"type": "function", "name": "delegate", "description":
            "Hand one task to a background worker: a Claude Code session in the KB. You keep listening; it reports back here "
            "when it's done.", "inputSchema": {"type": "object", "required": ["description", "brief"], "properties": {
                "worker": {"type": "string", "enum": list(AGENTS), "description": "Which worker: " + "; ".join(
                           f"{k}: {a.description}" for k, a in AGENTS.items())},
                "description": {"type": "string", "description": "A few words on the task, for the dashboard."},
                "brief": {"type": "string", "description": "Self-contained, since the worker hears nothing of the room: what was "
                          "asked and by whom, the context from the conversation it needs, what done looks like, and to report "
                          "back in a sentence or two the room can hear."},
                "model": {"type": "string", "enum": ["haiku", "sonnet", "opus"], "description": "haiku for quick lookups and "
                          "arithmetic, sonnet for routine checks and drafts, opus (the default) for research, client work and "
                          "anything that needs judgment."}}}}
CODEX_DELEGATE = {**DELEGATE, "description": "Hand one task to a background worker: a Codex session in the team's folder, with "
                  "the account's connected apps. You keep listening; it reports back here when it's done.",
                  "inputSchema": {**DELEGATE["inputSchema"], "properties": {
                      **{k: v for k, v in DELEGATE["inputSchema"]["properties"].items() if k != "model"},
                      "effort": {"type": "string", "enum": list(codex_worker.EFFORTS), "description": "How hard it thinks: low "
                                 "for quick lookups and arithmetic, medium (the default) for routine checks and drafts, high "
                                 "for research, client work and anything that needs judgment."},
                      "model": {"type": "string", "enum": list(codex_worker.MODELS), "description": "Which model: sol (the "
                                "default) for nearly everything; astra only for hard, open-ended work (a problem nobody can "
                                "explain, a change across several parts). Astra costs about 4 times as much and is no better "
                                "at everyday tasks."}}}}
STOP = {"type": "function", "name": "stop_worker", "description": "Stop a running worker, e.g. when the room reversed what "
        "it was doing.", "inputSchema": {"type": "object", "required": ["id"], "properties": {
            "id": {"type": "string", "description": "The worker's id, as delegate returned it."}}}}


def codex_home():
    """The install's Codex home (codex_worker.home()). An older setup with no LOTUS_CODEX_HOME and no login of its own
    links the Mac's (~/.codex/auth.json). Its config.toml is the workers' (codex_worker.configure, from the account's
    connected apps); the brain's lock-down goes on its command line (BRAIN_OVERRIDES). With Codex workers and the apps
    never listed yet (the setup page or the service usually has), they're listed in the background: it can take a
    minute, and the brain needn't wait for it."""
    os.makedirs(HOME, exist_ok=True)
    link, mine = os.path.join(HOME, "auth.json"), os.path.expanduser("~/.codex/auth.json")
    if not os.environ.get("LOTUS_CODEX_HOME") and not os.path.lexists(link) and os.path.exists(mine): os.symlink(mine, link)
    if WORKERS == "codex" and codex_worker.configured(HOME) is None:
        def apps():   # tried again if it fails (the setup page's next visit also lists one that never was: signin)
            for wait in (0, 30, 120):
                time.sleep(wait)
                if codex_worker.configured(HOME) is not None or codex_worker.listing(HOME): return   # another got there
                try: codex_worker.configure(h=HOME); return
                except Exception as e: print(f"         (couldn't list the account's connectors: {type(e).__name__}: {str(e)[:120]}; workers start with none)")
        threading.Thread(target=apps, daemon=True).start()
    return HOME


def instructions():
    kb = ""
    with contextlib.suppress(OSError): kb = f"\n\n# {os.path.basename(KB)}/CLAUDE.md\n\n" + keys.read_text(os.path.join(KB, "CLAUDE.md"))
    how = "how hard it should think (effort; its model only when the job is unusually hard)" if WORKERS == "codex" else "its model"
    cmds = (", and run for one quick command that only reads (Quick commands, above). Your own shell and file edits stay "
            "unused: run is the one that reaches the network" if brain_shell.ON else ". You don't run commands or edit files")
    tools_here = ADDENDUM.format(how=how, cmds=cmds)
    if voicelevels.on(): tools_here = tools_here.replace("name_speaker, ", "name_speaker, check_voice, ", 1)
    if teamshare.on(): tools_here = tools_here.replace("add_person, ", "add_person, team_notes, ", 1)
    return listener.system_prompt() + kb + (apptools.RULE if WORKERS == "codex" else "") + tools_here + (CODEX_WORKERS if WORKERS == "codex" else "")


def reads(inventory, allowed):
    """The thread's config for the apps: every app's tools off (any config.toml enables: one switched on later, or one
    left from earlier workers), then each allowed app's read-only ones on by name (the tool's own annotations:
    readOnlyHint, and not destructiveHint). inventory: mcpServerStatus/list's tools, every app's ({} if it failed: then
    no allowed app's tool either); allowed: the app ids the workers may use."""
    every = {(t.get("_meta") or {}).get("connector_id") for t in inventory.values()} - {None}
    cfg = {f"apps.{i}.default_tools_enabled": False for i in sorted(every | set(allowed))}   # every app's tools off,
    for t in inventory.values():                                                            # whatever config.toml enables
        i, a, name = (t.get("_meta") or {}).get("connector_id"), t.get("annotations") or {}, str(t.get("title") or "")
        if i in allowed and a.get("readOnlyHint") is True and not a.get("destructiveHint") and name and "." not in name:
            cfg[f"apps.{i}.tools.{name}.enabled"] = True
    return cfg


def listing(inventory, names):
    """apptools' listing, from the same tools. names: {app id: its name}, the account's apps. An account's link_id is named only where there
    are several: only then do the tools take one. (2026-12-08: _meta has link_id, and with several accounts link_accounts, each with its
    name and address.)"""
    on = {a["id"] for a, _ in codex_worker.allowed([{"id": i, "name": n, "isAccessible": True} for i, n in names.items()])}
    out, flat = {}, apptools.flat
    for t in inventory.values():
        m = t.get("_meta") or {}; i = m.get("connector_id")
        if i not in names or i in out or (i not in on and tools.stay_off(names[i], i)): continue
        links = m.get("link_accounts") or []
        out[i] = {"name": flat(names[i], 80) or i, "on": i in on, "accounts": {
            (link := flat(a["link_id"])): f"{flat(a.get('link_name'), 80) or 'unnamed'}, {flat(a.get('profile_email'), 80) or 'no address'}, link_id {link}"
            for a in links if a.get("link_id")} if len(links) > 1 else {flat(m.get("link_id")): ""}}
    return dict(sorted(out.items()))


def names(inventory, seen):
    """{app id: its name} of every app with tools, ChatGPT's own left out. The name is the one its listing gave, if it had one."""
    known = {a["id"]: a["name"] for a in [*(seen or {}).get("apps", []), *(seen or {}).get("connected", [])] if a.get("id")}
    had = {m["connector_id"]: known.get(m["connector_id"]) or m.get("connector_name") or "" for t in inventory.values() if (m := t.get("_meta") or {}).get("connector_id")}
    return {i: n for i, n in had.items() if re.fullmatch(r"[\w-]+", str(i), re.A) and tools.stay_off(n, i) != "builtin"}   # an id goes into config.toml as it is


OFFERED = set()   # the model ids this account's model/list gave (listed): what a worker may be asked to run on


def listed(answer):
    """model/list's models, their ids kept in OFFERED."""
    models = answer.get("data") or []
    OFFERED.update(str(i) for m in models for i in (m.get("id"), m.get("model")) if i)
    return models


def pick(models, want=MODEL, tier=TIER):
    """(model, tier) this account can use: the one asked for if model/list has it, else the account's default; the tier
    only if that model offers it (Ultrafast was seen on a Pro account only), else None (standard)."""
    ms = [m for m in models if not m.get("hidden")] or models
    m = next((m for m in ms if want in (m.get("id"), m.get("model"))), None) or next((m for m in ms if m.get("isDefault")), None) \
        or (ms[0] if ms else None)
    if m is None: return want, tier
    tiers = [t.get("id") for t in m.get("serviceTiers") or []]
    return m.get("model") or m.get("id"), (tier if tier in tiers else None)


def content_items(content):
    """MCP tool content (text, and images as base64) as a dynamic tool's answer to Codex: its contentItems, an image
    as a data URL."""
    return [{"type": "inputText", "text": c["text"]} if c["type"] == "text" else
            {"type": "inputImage", "imageUrl": f"data:{c['mimeType']};base64,{c['data']}"} for c in content]


class Codex(codex_worker.Rpc):
    """The brain's `codex app-server`."""
    async def start(self, overrides=(), env=None, first=()):
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        err = open(os.path.join(HERE, "logs", "codex-app-server.log"), "a")
        args = [*first, codex_worker.codex_bin() or "codex", "app-server"]
        for o in (*BRAIN_OVERRIDES, *overrides): args += ["-c", o]
        self.p = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                      stderr=err, env=env or codex_worker.env(codex_home()), limit=1 << 24)

    async def turn(self, sid, text):
        """A turn with no machine under it ("environments": []; its sub-agents too): no command, patch or file. The read-only
        sandbox isn't enough: it reads anything this process can, and on a hosted Lotus that is root, with our keys. Said at
        every turn, since a resumed thread can't be told."""
        return await self.call("turn/start", {"threadId": sid, "input": [{"type": "text", "text": text}], "effort": EFFORT, "environments": []})


class CodexSession(apptools.AppWatch, listener.FollowUps, Session):
    """listener.Session with GPT behind it. Room uses it exactly as it uses the Opus session."""
    @property
    def program(self): return "codex" if WORKERS == "codex" else "sdk"   # what runs its workers (telemetry): see work()

    def make_client(self, resume, end_turn):
        self.turn_id, self.usage, self.jobs = None, None, {}
        self.follow_ups()
        self.model, self.tier = MODEL, TIER   # until start() has asked model/list what this account has
        return Codex()

    def brain_tools(self):
        return self.tools + [self.opus_tools[1]] + ([self.check_apps()] if WORKERS == "codex" else [])   # recall is a plain search: it needs nothing from the Agent SDK

    def rules(self): return instructions()

    def specs(self):
        work = [CODEX_DELEGATE if WORKERS == "codex" else DELEGATE, STOP, self.MESSAGE] if self.WORKER_TOOLS else []
        return [{"type": "function", **t} for t in super().specs() + work]

    async def launch(self):   # guest.CodexGuest has its own
        """Starts the app-server; what of the person's a thread of it has: (the apps it may read, more of thread/start's params)."""
        await self.client.start()
        return [a["id"] for a in (codex_worker.configured(HOME) or {}).get("apps", []) if a.get("id")] if WORKERS == "codex" else [], {"cwd": KB}

    async def start(self):
        allowed, more = await self.launch()
        self.pump = asyncio.create_task(self.read())
        await self.client.hello()
        background.start(self.read_plan())
        try: self.model, self.tier = pick(listed(await self.client.call("model/list", {})))
        except Exception as e: print(f"         (model/list failed: {e}; trying {MODEL})")   # make_client set MODEL, TIER
        if (self.model, self.tier) != (MODEL, TIER): print(f"         (this account has no {MODEL} at {TIER}: using {self.model} at {self.tier or 'standard'})")
        try: inventory = await self.inventory()
        except Exception as e: inventory = {}; print(f"         (couldn't list the apps' tools: {e}; the brain reads none of the allowed ones)")
        apps = reads(inventory, allowed)
        common = self.common = {"model": self.model, **more, "sandbox": "read-only", "approvalPolicy": "never", "config": apps,
                  "baseInstructions": await asyncio.to_thread(self.rules), **({"serviceTier": self.tier} if self.tier else {})}
        th, asked = None, self.sid
        if self.sid:
            try: th = await self.client.call("thread/resume", {**common, "threadId": self.sid, "excludeTurns": True})
            except Exception as e: print(f"         (couldn't resume GPT thread {self.sid}: {e}; starting a new one)")
        if th is None:
            th = await self.client.call("thread/start", {**common, "config": {**apps, "model_reasoning_effort": EFFORT}, "dynamicTools": self.specs()})
            self.sid = th["thread"]["id"]
            with open(self.sidfile, "w") as f: f.write(self.sid)
        if WORKERS == "codex": self.apps_begin(listing(inventory, names(inventory, self.apps_record())), self.sid == asked)
        n = sum(k.endswith(".enabled") for k in apps)
        print(f"         (GPT brain: {th.get('model')} at {th.get('serviceTier')}, effort {EFFORT}, thread {self.sid}; {WORKERS} workers; "
              f"reads {n} tools of {len(allowed)} apps)")

    async def inventory(self):
        """Every app's tools, from Codex's own copy on disk: app/installed with forceRefresh is what asks ChatGPT."""
        data = (await self.client.call("mcpServerStatus/list", {"detail": "toolsAndAuthOnly"}, timeout=10)).get("data") or [{}]
        return next((d for d in data if d.get("name") == "codex_apps"), data[0]).get("tools") or {}

    def apps_record(self): return codex_worker.configured(HOME)

    async def apps_look(self):
        seen = self.apps_record()
        if seen is None: return None   # never listed: codex_home is doing it
        await self.client.call("app/installed", {"forceRefresh": True}, timeout=30)
        inventory = await self.inventory(); has = names(inventory, seen)
        return (listing(inventory, has), (inventory, has)) if has else None   # none: a listing that went wrong, far more often than someone disconnecting everything

    async def apps_take(self, raw):
        """First the workers' allowlist, when an app came or went: from the tools, about a second (app/list took 37 s, 2026-12-08). Then
        this thread: it gets an app's new definitions with a refresh but keeps its config, so only one that was let go takes another
        (0.03 s, Codex 0.170 and 0.174). Every app allowed by now is named in it: an unnamed one would bring its writes too."""
        inventory, has = raw
        was = {a["id"]: a for a in (self.apps_record() or {}).get("connected", [])}
        if set(has) != {i for i, a in was.items() if tools.stay_off(a["name"], i) != "builtin"}:
            await asyncio.to_thread(codex_worker.configure, [{**was.get(i, {"id": i, "name": n}), "isAccessible": True} for i, n in has.items()], h=HOME)
        for _ in range(3):
            seen = self.apps_record() or {}; allowed = [a["id"] for a in seen.get("apps", []) if a.get("id")]
            await self.client.call("thread/unsubscribe", {"threadId": self.sid}, timeout=10)
            await self.client.call("thread/resume", {**self.common, "config": reads(inventory, allowed), "threadId": self.sid, "excludeTurns": True}, timeout=15)
            if (self.apps_record() or {}).get("at") == seen.get("at"): return
        raise RuntimeError("the apps kept changing")   # apps_settle closes the session: never one with an app it doesn't name

    async def messages(self):
        await self.client.pump(self.on)

    async def on(self, m):
        meth, p = m.get("method", ""), m.get("params") or {}
        if "id" in m:                                        # a request from Codex
            if meth == "item/tool/call":
                t = asyncio.create_task(self.tool(m["id"], p)); self.jobs[m["id"]] = t   # say blocks while it plays: never in the pump
                t.add_done_callback(lambda _, k=m["id"]: self.jobs.pop(k, None))
            else: self.client.refuse(m); self.event("codex_declined", what=meth)
            return
        self.last = self.alive = time.time()
        if meth == "turn/started":
            self.turn_id = p["turn"]["id"]
        elif meth.endswith("/delta") or meth == "item/started":
            item = p.get("item") or {}
            if self.ours and item.get("type") != "userMessage": self.t.setdefault("first_token", time.time())
            if meth == "item/started" and item.get("type") == "contextCompaction": self.compacted_now(); return
            if meth == "item/started" and item.get("type") not in ("userMessage", "agentMessage", "reasoning", "dynamicToolCall"):
                print(f"         (GPT used {item.get('type')}: {json.dumps(item)[:200]})"); self.event("codex_item", item=item)
            if item.get("type") in ("dynamicToolCall", "webSearch", "mcpToolCall"): self.acted = True   # spoke or looked: restart() leaves it be
            if meth == "item/started" and item.get("type") in ("webSearch", "mcpToolCall"):
                self.own(item.get("tool") or item.get("type"), item.get("arguments") if isinstance(item.get("arguments"), dict) else {"query": item.get("query")})
        elif meth == "item/completed" and (p.get("item") or {}).get("type") == "agentMessage":
            text = (p["item"].get("text") or "").strip()
            if text:
                if text != "Quiet.": print(f"         (not spoken: {text[:200]})")
                self.event("text", text=text)
        elif meth == "item/completed" and (p.get("item") or {}).get("type") == "mcpToolCall":
            if "link_id" in json.dumps([p["item"].get("error"), p["item"].get("result") if p["item"].get("status") == "failed" else None]):
                self.apps_soon(60)   # an app has several accounts now, and the model called it as if there were one
        elif meth == "thread/compacted":
            self.compacted_now()
        elif meth == "thread/tokenUsage/updated":
            self.usage = p.get("tokenUsage") or p
        elif meth == "turn/completed":
            self.turn_done(p.get("turn") or {})
        elif meth == "error":
            print(f"         (GPT error: {json.dumps(p)[:200]})"); self.event("codex_error", error=p)

    def compacted_now(self):
        """Codex summarised the thread itself (past COMPACT_AT). Lotus's next turn is told so, with the workers still
        running: their ids may not survive the summary, and their reports will still come."""
        if self.compacted: return   # one note per compaction (the item and the older notification both say it)
        print("         (GPT's session compacted itself)"); self.event("compact_boundary", trigger="codex_auto")
        running = "; ".join(f"{w}: {d}" for w, d in self.tasks.items())
        self.compacted = (f"[automated] Your session was summarised at {datetime.datetime.now():%H:%M} because it had grown big. "
                          + (f"Workers still running: {running}. " if running else "") + "recall finds anything said today or saved before.")

    def turn_done(self, turn):
        """What listener.Session does on a ResultMessage."""
        self.idle_turn, ms = True, round((time.time() - self.t.get("sent", time.time())) * 1000)
        if self.ours and self.t.get("sent"): self.timing(types.SimpleNamespace(duration_ms=ms, duration_api_ms=None))
        self.speech, self.saying, self.ours, self.sent_text, self.turn_id = [], False, False, None, None
        with contextlib.suppress(OSError): os.remove(TURN)
        self.speak.lights(addressed=False)
        self.turn_room_over()
        err = turn.get("error")
        self.event("turn", brain=f"{self.model} {self.tier} {EFFORT}", ms=ms, status=turn.get("status"), usage=self.usage, **({"error": err} if err else {}))
        asyncio.create_task(self.speak.flush())
        background.start(self.read_plan())

    plan_read = 0.0
    async def read_plan(self):
        """This week's share of the ChatGPT plan, for the Tools page (plan_usage): asked at the start and
        after turns, at most every 5 minutes. Its rolling notifications can leave out which window they are, so it asks."""
        if time.time() < self.plan_read + 300: return
        self.plan_read = time.time()
        try: snap = (await self.client.call("account/rateLimits/read", {}, timeout=10)).get("rateLimits")
        except Exception: self.plan_read = 0.0; return   # slow at the start, say: tried again after the next turn
        plan_usage.codex(snap)

    async def tool(self, rid, p):
        name, args = p.get("tool"), p.get("arguments") or {}
        self.acted, self.alive = True, time.time()
        if name == "say" and self.ours: self.t.setdefault("say", time.time())
        try:
            if name in self.WORKER_TOOLS: text = await self.worker_tool(name, args)
            else:
                t = next((t for t in self.brain_tools() if t.name == name), None)
                if t is None: raise ValueError(f"no tool {name}")
                text = (await t.handler(args))["content"][0]["text"]
            self.client.reply(rid, {"contentItems": [{"type": "inputText", "text": text}], "success": True})
        except Exception as e:
            print(f"         ({name} failed: {type(e).__name__}: {str(e)[:160]})")
            self.client.reply(rid, {"contentItems": [{"type": "inputText", "text": f"Failed: {e}"}], "success": False})
        self.alive = time.time()

    async def ask(self, text):
        try:
            r = await self.client.turn(self.sid, text)
            self.turn_id = (r.get("turn") or {}).get("id") or self.turn_id
        except Exception as e:
            # No turn started (a usage limit, the app-server gone): listener.send has already marked one open, and nothing
            # would close it, so Lotus would hear nothing until the 3-minute restart. Close this session, put the lines
            # back, and the next line opens a new session and tries again.
            print(f"         (GPT turn didn't start: {type(e).__name__}: {str(e)[:160]}; the lines wait for the next try)")
            self.event("codex_error", error=f"turn/start: {e}")
            self.idle_turn, self.ours, self.sent_text, self.closing, self.dead = True, False, None, True, True
            self.turn_gone()
            self.give_back(text)
            await self.client.disconnect()

    async def interrupt(self):
        if self.turn_id: await self.client.call("turn/interrupt", {"threadId": self.sid, "turnId": self.turn_id})

    # Workers: Codex with the account's allowed connectors (WORKERS "codex", codex_worker.py), or Claude Code
    # sessions in the KB as the Opus listener's are (WORKERS "claude"), run here instead of by the Agent SDK's Task tool.
    # Starting, following up and stopping them is listener.FollowUps'.

    def choose(self, args):
        agent = args.get("worker") if args.get("worker") in AGENTS else "worker" if "worker" in AGENTS else next(iter(AGENTS))
        if WORKERS == "codex": return agent, codex_worker.choice(args.get("effort"), args.get("model"), OFFERED)
        return agent, args.get("model") if args.get("model") in ("haiku", "sonnet", "opus") else "opus"

    def worker(self, agent): return {"cwd": KB, "instructions": team.WORKER_PROMPT}   # guest.CodexGuest has its own

    async def work(self, wid, agent, desc, model, brief, resume, live):
        """One worker, or a follow-up to it (resume: its session). Codex: codex_worker.run in the KB with the worker's
        instructions (team.WORKER_PROMPT) and the account's allowed connectors; model is its effort. Claude: as the Opus
        listener's Task tool would run AGENTS[agent]: its prompt, its MCP servers (on Fly, the person's own), and the
        listener's guard as it treats that worker (partner.guard keys on agent_type). Returns its session id."""
        session = None
        if WORKERS == "codex":
            try:
                effort, m = codex_worker.chosen(model)
                r = await codex_worker.run(brief, effort=effort, model=m, resume=resume, live=live, **self.worker(agent))
                status, summary, session = r["status"], r["summary"], r.get("session")
                self.event("worker_tools", worker=wid, tools=r["tools"], usage=r["usage"])
            except asyncio.CancelledError:
                status, summary = "stopped", "Stopped."
            except Exception as e:
                status, summary = "failed", f"{type(e).__name__}: {str(e)[:300]}"
            await self.reported(wid, agent, desc, status, summary)
            return session
        live.close()   # query() can't be reached mid-task: a message goes once it has reported
        from claude_agent_sdk import query, ClaudeAgentOptions, AssistantMessage, TextBlock, ToolUseBlock, ResultMessage, HookMatcher
        ag = AGENTS[agent]
        async def guard(inp, tool_use_id, context):
            return await listener.guard({**inp, "agent_id": wid, "agent_type": agent}, tool_use_id, context)
        status, summary = "completed", ""
        try:
            opts = ClaudeAgentOptions(model=model, effort=ag.effort or "high", max_turns=ag.maxTurns or 60, cwd=KB, permission_mode="auto",
                                      system_prompt={"type": "preset", "preset": "claude_code", "append": ag.prompt},
                                      mcp_servers={k: v for d in (ag.mcpServers or []) for k, v in d.items()},
                                      setting_sources=["user", "project", "local"], resume=resume,
                                      env={"ENABLE_TOOL_SEARCH": "true", **(PARTNER.env() if PARTNER else {})},
                                      hooks={"PreToolUse": [HookMatcher(hooks=[guard])]})
            async for m in query(prompt=brief, options=opts):
                if isinstance(m, AssistantMessage) and not m.parent_tool_use_id:
                    for b in m.content:
                        if isinstance(b, TextBlock): live.step("it wrote: " + b.text)
                        elif isinstance(b, ToolUseBlock): live.step(claude_worker.in_words(b.name, b.input))
                if isinstance(m, ResultMessage):
                    summary, session = str(m.result or ""), m.session_id; status = "failed" if m.is_error else "completed"
        except asyncio.CancelledError:
            status, summary = "stopped", "Stopped."
        except Exception as e:
            status, summary = "failed", f"{type(e).__name__}: {str(e)[:300]}"
        await self.reported(wid, agent, desc, status, summary)
        return session
