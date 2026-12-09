"""LOTUS_BRAIN=claude end to end, with no model or network: a fake `claude` (FAKE below) plays the brain's long-lived
`claude -p --input-format stream-json`, the compaction copy, a worker's `claude -p`, `claude mcp list` and `claude auth
status`. It talks to the brain's MCP server over HTTP for real, as the program does. Checks the brain's lock-down on its
command line, say streaming out before the call is whole, the turn ending, delegate starting a worker in the team's
folder with only the allowed connectors, the worker's report coming back, recall, interrupt, the compaction copy, a
usage limit said out loud, and the connector allowlist. Needs the Lotus venv:

    .venv/bin/python -m unittest tests.test_claude

The real thing, opt-in (uses the signed-in Claude account's plan; the worker only searches Gmail and reports who the
newest email is from):

    LOTUS_LIVE_CLAUDE=1 .venv/bin/python -m unittest tests.test_claude.Live
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import clock
import asyncio, datetime, json, os, queue, re, subprocess, sys, tempfile, time, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import claude_worker, keys, listener, claude_brain, visits, worker_live

FAKE = r'''#!PYTHON
import json, os, sys, urllib.request
LOG = os.environ["FAKE_CLAUDE_LOG"]
def log(**kw):
    with open(LOG, "a") as f: f.write(json.dumps(kw) + "\n")
args = sys.argv[1:]
log(argv=args, home=os.environ.get("CLAUDE_CONFIG_DIR"), cwd=os.getcwd())
def out(m): sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
if args[:2] == ["auth", "status"]:
    out({"loggedIn": True, "authMethod": "claude.ai", "email": "ana@example.com"}); sys.exit(0)
if args[-2:] == ["mcp", "list"]:
    st = json.loads(args[args.index("--settings") + 1]) if "--settings" in args else {}
    denied = {d["serverName"] for d in st.get("deniedMcpServers", [])}
    print("Checking MCP server health…\n")
    print("claude.ai Gmail: https://gmailmcp.googleapis.com/mcp/v1 - ✔ Connected")
    print("claude.ai Stripe: https://mcp.stripe.com - ! Needs authentication")
    print("claude.ai Gmail Pay: https://pay.example.com/mcp - ✔ Connected")
    # one server per address, and a plugin's copy wins: claude.ai Slack shows only with the plugin's turned off
    if "plugin:x:slack" in denied: print("claude.ai Slack: https://mcp.slack.com/mcp - ✔ Connected")
    else: print("plugin:x:slack: https://mcp.slack.com/mcp (HTTP) - ✔ Connected")
    sys.exit(0)
def opt(name):
    return args[args.index(name) + 1] if name in args else None
if "--input-format" not in args:   # a worker nobody can message: the brief on stdin, as text
    log(worker_brief=sys.stdin.read())
    out({"type": "system", "subtype": "init", "session_id": "wk"})
    out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "mcp__claude_ai_Gmail__search_threads", "input": {}}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": "The newest email is from Ben.", "usage": {"input_tokens": 5}})
    sys.exit(0)
if "--replay-user-messages" in args:   # the room's worker, as `claude` 2.1.333 was measured to behave (docs/managed.md): each
    # message is echoed with its id once it's taken (at the next step, or as a turn of its own), and it ends at stdin's end.
    # What it does is in the brief: "steps N" takes N slow steps (one message may be read at each), "deaf" never reads stdin
    # again, "die" exits with no report, "last words" waits, once it has answered, until a message is on its way
    import queue, threading, time
    q = queue.Queue()
    def reader():
        for line in sys.stdin: q.put(json.loads(line))
        q.put(None)
    threading.Thread(target=reader, daemon=True).start()
    sid, eof = opt("--resume") or "wk", False
    log(nice=os.nice(0))
    def take(first=None):
        got = [first] if first else []
        while not q.empty():
            m = q.get()
            if m is None: global eof; eof = True; break
            got.append(m)
        for m in got:
            out({"type": "user", "uuid": m["uuid"], "isReplay": True, "session_id": sid, "message": m["message"]})
            log(worker_brief=m["message"]["content"], uuid=m["uuid"])
        return " ".join(m["message"]["content"] for m in got)
    out({"type": "system", "subtype": "init", "session_id": sid})
    while not eof and (m := q.get()) is not None:
        text = take(m); did = [text]
        if "die" in text: sys.exit(1)
        if "background" in text:   # it ends its turn with a command of its own running; it goes on when that ends, or a message comes
            bg = lambda tasks: out({"type": "system", "subtype": "background_tasks_changed", "tasks": tasks, "session_id": sid})
            report = lambda r: out({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "result": r, "usage": {}})
            bg([{"task_id": "b1"}]); report("Started the wait.")
            end = time.time() + (999 if "for ever" in text else 0.8); told = []
            while time.time() < end and not (eof and "for ever" in text):
                if not q.empty():
                    if (t := take()): told.append(t); out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "text", "text": "Will do."}]}}); report("Will do: " + t)
                time.sleep(0.02)
            bg([])
            if "quietly" in text: continue   # ...and nothing follows
            out({"type": "system", "subtype": "init", "session_id": sid})
            if "slowly" in text: time.sleep(0.6); told += [t] if (t := take()) else []   # it thinks first
            out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "text", "text": "The wait is over."}]}})
            report("All done" + (", with: " + " + ".join(told) if told else "") + "."); continue
        for i in range(int(text.split("steps ")[1].split()[0]) if "steps " in text else 0):
            out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
                {"type": "text", "text": f"Step {i} with {os.environ.get('HOMESERVER_PASSWORD', 'nothing')}."},
                {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "sleep 0.2", "description": "Wait a little"}}]}})
            time.sleep(0.2)
            if "deaf" not in text: did.append(take())
        out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "mcp__claude_ai_Gmail__search_threads", "input": {}}]}})
        if "deaf" in text: os.close(0)
        if "last words" in text:
            while q.empty(): time.sleep(0.01)
        out({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "usage": {"input_tokens": 5},
             "result": "The newest email is from Ben." if did == [text] else "Did: " + " + ".join(d for d in did if d) + (" with " + os.environ["HOMESERVER_PASSWORD"] if "HOMESERVER_PASSWORD" in os.environ else "")})
        if "deaf" in text: sys.exit(0)
    sys.exit(0)
mcp = None
if opt("--mcp-config") and os.path.exists(opt("--mcp-config")):
    mcp = json.load(open(opt("--mcp-config")))["mcpServers"]["lotus"]
n = [0]
def rpc(method, params=None):
    n[0] += 1
    req = urllib.request.Request(mcp["url"], data=json.dumps({"jsonrpc": "2.0", "id": n[0], "method": method, "params": params or {}}).encode(),
                                 headers={**mcp["headers"], "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read())
if mcp:
    rpc("initialize", {"protocolVersion": "2025-06-18"})
    log(tools=[t["name"] for t in rpc("tools/list")["result"]["tools"]])
    bad = urllib.request.Request(mcp["url"], data=b"{}", headers={"Content-Type": "application/json"})
    try: urllib.request.urlopen(bad, timeout=5); log(no_token="answered")
    except Exception as e: log(no_token=str(getattr(e, "code", e)))
sid = "fork-1" if "--fork-session" in args else (opt("--resume") or "s1")
out({"type": "system", "subtype": "init", "session_id": sid, "tools": [], "mcp_servers": []})
turn = 0
for line in sys.stdin:
    m = json.loads(line)
    if m.get("type") == "control_request":
        out({"type": "control_response", "response": {"subtype": "success", "request_id": m["request_id"], "response": {}}})
        if m["request"]["subtype"] == "interrupt":
            log(interrupted=True)
            out({"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": sid, "usage": {}})
        continue
    text = m["message"]["content"]
    log(user=text)
    if text.startswith("/compact"):
        out({"type": "system", "subtype": "compact_boundary", "session_id": sid, "compact_metadata": {"trigger": "manual", "pre_tokens": 250000, "post_tokens": 9000}})
        out({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "usage": {}})
        continue
    turn += 1
    if "hold on" in text: continue    # a turn that's still thinking: the test interrupts it
    if "logged out" in text:
        out({"type": "result", "subtype": "success", "is_error": True, "result": "Not logged in · Please run /login", "session_id": sid, "usage": {}})
        continue
    if "limit" in text:
        out({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": 4102444800}})
        out({"type": "result", "subtype": "success", "is_error": True, "result": "Claude AI usage limit reached", "session_id": sid, "usage": {}})
        continue
    def ev(e): out({"type": "stream_event", "parent_tool_use_id": None, "event": e})
    def stream():
        ev({"type": "message_start"})
        ev({"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "name": "mcp__lotus__say"}})
        for part in ['{"text": "On it, Ana.', ' Looking now."', ', "last": false}']:
            ev({"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": part}})
        ev({"type": "content_block_stop", "index": 0})
        out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
            {"type": "tool_use", "id": "s1", "name": "mcp__lotus__say", "input": {"text": "On it, Ana. Looking now.", "last": False}}]}})
    say = lambda: log(say=rpc("tools/call", {"name": "say", "arguments": {"text": "On it, Ana. Looking now.", "last": False}})["result"])
    if "race" in text:   # the say call reaches Lotus before the words streamed for it
        import threading, time
        t = threading.Thread(target=say); t.start(); time.sleep(0.2); stream(); t.join()
        out({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "usage": {}})
        continue
    stream(); say()
    log(recall=rpc("tools/call", {"name": "recall", "arguments": {"query": "invoice"}})["result"])
    log(delegate=rpc("tools/call", {"name": "delegate", "arguments": {"description": "newest email", "model": "sonnet",
        "brief": "Find who sent Ana's newest email; report it in a sentence."}})["result"])
    log(nope=rpc("tools/call", {"name": "Bash", "arguments": {}})["result"])
    out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "text", "text": "Quiet."}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "duration_ms": 900, "duration_api_ms": 700,
         "total_cost_usd": 0.01 * turn, "usage": {"input_tokens": 3, "cache_read_input_tokens": 1000}})
'''


def fake_claude(d):
    path = os.path.join(d, "claude")
    with open(path, "w") as f: f.write(FAKE.replace("#!PYTHON", "#!" + sys.executable))
    os.chmod(path, 0o755)
    return path


def calls(log):
    with open(log) as f: return [json.loads(l) for l in f if l.endswith("\n")]   # the stand-in may still be writing the last one


class FakeRoom:
    """What ClaudeSession touches of listener.Room: no voice, but say streams into it as it would into the real one."""
    def __init__(self):
        self.pending, self.wake, self.flushed, self.conv, self.said, self.spoken = [], False, 0, None, [], []
        self.heard_t, self.gate_ms, self.t_clear, self.t_spoke, self.t_unsaid = {}, None, None, None, None
        self.voiced, self.held, self.spoke_at, self.looked = [], [], time.time(), False
        self.mouth = types.SimpleNamespace(t_audio=None, gen=0, make=lambda piece, parts=None: piece)
    def lights(self, **kw): pass
    async def flush(self): self.flushed += 1
    def whole(self, text):
        q = queue.Queue(); q.put(text); q.put(None); return q
    async def speak(self, parts, to=None, cut=False):
        while True:
            p = await asyncio.to_thread(parts.get)
            if p is None: return "said"
            self.spoken.append((round(time.time(), 2), p))
    async def land(self, heard, parts, text, to): return heard
    def spoke(self, text): self.said.append(text)


class FileMentions(unittest.TestCase):
    def test_nothing_that_starts_claude_lets_a_turn_open_a_file(self):
        """The program opens a file named as @/path in a turn's text by itself, past every guard (keys.py): an email's words, a
        calendar title or a caller's name could put Lotus's own keys in front of the model. This turns that off."""
        off = "CLAUDE_CODE_DISABLE_FILE_MENTIONS"
        for env in (os.environ, claude_worker.env(), keys.worker_env(claude_worker.env(), {})): self.assertEqual(env.get(off), "1")
        with mock.patch.dict(os.environ): os.environ.pop(off); self.assertNotIn(off, claude_worker.env())   # it comes from there alone


class Brain(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.home, self.log = os.path.join(self.d, "claude-home"), os.path.join(self.d, "calls.jsonl")
        self.kb = os.path.join(self.d, "kb"); os.makedirs(self.kb)
        with open(os.path.join(self.kb, "CLAUDE.md"), "w") as f: f.write("The team folder's own rules.")
        self.env = mock.patch.dict(os.environ, {"LOTUS_CLAUDE_HOME": self.home, "LOTUS_CLAUDE_BIN": fake_claude(self.d),
                                                "FAKE_CLAUDE_LOG": self.log})
        self.env.start()
        turn = os.path.join(self.d, "turn.json")
        self.patches = [mock.patch.object(claude_brain, "KB", self.kb), mock.patch.object(listener, "TURN", turn),
                        mock.patch.object(listener, "save_workers", lambda: None), mock.patch.object(listener, "SETTLE_S", 0),
                        mock.patch.object(claude_brain, "HERE", self.d),
                        mock.patch("search_today.search", lambda q: f"(passages for {q})")]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in self.patches: p.stop()
        self.env.stop()

    def session(self, room, resume=None):
        return claude_brain.ClaudeSession(os.path.join(self.d, "listener.jsonl"), room, resume, os.path.join(self.d, "sid"))

    async def until(self, ok, s=5):
        end = time.time() + s
        while not ok() and time.time() < end: await asyncio.sleep(0.02)

    def events(self):
        with open(os.path.join(self.d, "listener.jsonl")) as f: return [json.loads(l) for l in f]

    def test_a_turn_end_to_end(self):
        room = FakeRoom()
        s = self.session(room)
        async def go():
            await s.start()
            await s.send("10:00:01 Ana: who sent my last email?")
            await self.until(lambda: room.pending and s.idle_turn)
            await s.finish()
        asyncio.run(go())
        log = calls(self.log)
        brain = next(c for c in log if "--input-format" in c.get("argv", []))
        a = brain["argv"]
        self.assertEqual(a[a.index("--tools") + 1], "Read,Grep,Glob,WebSearch,ToolSearch")   # its own reads; no shell, no edits
        self.assertIn("--strict-mcp-config", a)                               # connectors never listed: none of them
        self.assertEqual(a[a.index("--setting-sources") + 1], "")
        self.assertEqual(a[a.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(a[a.index("--allowedTools") + 1], "mcp__lotus,Read,Grep,Glob,WebSearch,ToolSearch")
        self.assertEqual(a[a.index("--model") + 1], claude_brain.MODEL)
        self.assertFalse(any("Bearer" in x for x in a))                        # the token is in a 0600 file, not argv
        self.assertTrue(json.loads(claude_brain.Tools([], None).config())["mcpServers"]["lotus"]["alwaysLoad"])   # say never waits on tool search
        self.assertEqual(brain["home"], self.home); self.assertEqual(brain["cwd"], os.path.realpath(self.kb))
        hooks = " ".join(h["matcher"] for h in json.loads(a[a.index("--settings") + 1])["hooks"]["PostToolUse"])
        self.assertIn("say", hooks); self.assertIn("delegate", hooks)
        # our MCP server: the tools, and nothing without the token
        tools = next(c["tools"] for c in log if "tools" in c)
        for t in ("say", "wrap_up", "mute", "recall", "compact", "delegate", "stop_worker", "message_worker"): self.assertIn(t, tools)
        self.assertEqual(next(c["no_token"] for c in log if "no_token" in c), "401")
        # say streamed: its first sentence reached the voice as it was written, then said whole
        self.assertEqual([p for _, p in room.spoken], ["On it, Ana.", "Looking now."])
        self.assertEqual(room.said, ["On it, Ana. Looking now."])
        self.assertIn("(passages for invoice)", next(c["recall"] for c in log if "recall" in c)["content"][0]["text"])
        self.assertTrue(next(c["nope"] for c in log if "nope" in c).get("isError"))
        # the worker: claude -p in the team's folder, the brief on stdin, the model asked for, no connectors yet
        wk = next(c for c in log if "--replay-user-messages" in c.get("argv", []))
        self.assertEqual(wk["cwd"], os.path.realpath(self.kb))
        self.assertEqual(wk["argv"][wk["argv"].index("--model") + 1], "sonnet")
        self.assertIn("--strict-mcp-config", wk["argv"])                       # never listed: none, not all
        self.assertIn("Ana's newest email", next(c["worker_brief"] for c in log if "worker_brief" in c))
        self.assertIn((None, "[automated] Worker w1 (newest email) completed: The newest email is from Ben."), room.pending)
        ev = self.events()
        self.assertEqual(next(e for e in ev if e["kind"] == "worker_tools")["tools"], ["mcp__claude_ai_Gmail__search_threads"])
        turn = next(e for e in ev if e["kind"] == "turn")
        self.assertEqual((turn["ms"], turn["usage"]["cache_read_input_tokens"]), (900, 1000))
        with open(os.path.join(self.d, "sid")) as f: self.assertEqual(f.read(), "s1")
        self.assertEqual(s.size, 1003)
        # the prompt file had the KB's CLAUDE.md and our tools' note, and is gone with the session
        self.assertFalse([f for f in os.listdir(os.path.join(self.d, "logs")) if f.startswith("claude-brain-")])

    def test_the_brain_reads_with_the_workers_allowlist(self):
        """Listed connectors: the brain loads the account's, the not-allowed ones denied by name, and every read goes
        through tools.brain_may (the hook), which reads the allowlist at each call."""
        import shlex, subprocess
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_LOG": os.path.join(self.d, "mcp.log")}):
            claude_worker.configure(h=self.home)
        a = claude_brain.command("m.json", "p.md", reads=True)
        self.assertNotIn("--strict-mcp-config", a)
        self.assertEqual(a[a.index("--allowedTools") + 1], "mcp__lotus,Read,Grep,Glob,WebSearch,ToolSearch,mcp__claude_ai_Gmail,mcp__claude_ai_Slack")
        with mock.patch.dict(os.environ, {"LOTUS_TOOLS_HOME": self.d}):   # hosted, where the brain is root: no files
            hosted, told = claude_brain.command("m.json", "p.md", reads=True), claude_brain.instructions()
        self.assertEqual(hosted[hosted.index("--tools") + 1], "WebSearch,ToolSearch")
        self.assertEqual(hosted[hosted.index("--allowedTools") + 1], "mcp__lotus,WebSearch,ToolSearch,mcp__claude_ai_Gmail,mcp__claude_ai_Slack")
        self.assertIn(claude_brain.HOSTED_NOTE, told); self.assertNotIn(claude_brain.FILES_NOTE, told)
        self.assertIn(claude_brain.FILES_NOTE, claude_brain.instructions())
        st = json.loads(a[a.index("--settings") + 1])
        self.assertEqual(sorted(x["serverName"] for x in st["deniedMcpServers"]), ["claude.ai Gmail Pay", "claude.ai Stripe", "plugin:x:slack"])
        pre = st["hooks"]["PreToolUse"][0]
        for name, hooked in (("Read", True), ("mcp__claude_ai_Gmail__send_message", True), ("mcp__lotus__say", False), ("WebSearch", False)):
            self.assertEqual(bool(re.search(pre["matcher"], name)), hooked, name)
        def run(tool, **inp):
            out = subprocess.run(shlex.split(pre["hooks"][0]["command"]), input=json.dumps({"tool_name": tool, "tool_input": inp}),
                                 capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecisionReason"] if out.stdout.strip() else None
        self.assertIsNone(run("mcp__claude_ai_Gmail__search_threads", query="from:ben"))
        self.assertIn("worker", run("mcp__claude_ai_Gmail__send_message", to="x@y.z"))      # a write: a worker's
        self.assertIn("worker", run("mcp__claude_ai_Gmail__get_or_create_label"))
        self.assertIn("isn't one", run("mcp__claude_ai_Stripe__list_charges"))            # not on the allowlist (stays off)
        self.assertIn("isn't one", run("mcp__claude_ai_Gmail_Pay__get_balance"))          # a server, not a prefix of one
        self.assertIsNone(run("Read", file_path=os.path.join(self.kb, "CLAUDE.md")))
        self.assertIsNone(run("Grep", pattern="x"))                                       # no path: the folder itself
        self.assertIn("team folder", run("Read", file_path=os.path.join(self.kb, "..", "lotus.env")))
        self.assertIn("team folder", run("Glob", pattern="*", path=os.path.expanduser("~/.ssh")))
        os.symlink("/etc", os.path.join(self.kb, "etc"))
        self.assertIn("team folder", run("Read", file_path=os.path.join(self.kb, "etc", "hosts")))   # a link out of it
        self.assertIn("worker", run("Bash", command="ls"))
        with open(claude_worker.record(self.home)) as f: rec = json.load(f)
        rec["apps"] = []                                                                   # switched off since the brain started
        with open(claude_worker.record(self.home), "w") as f: json.dump(rec, f)
        self.assertIn("isn't one", run("mcp__claude_ai_Gmail__search_threads"))

    def test_the_call_brain_keeps_its_own_tools_only(self):
        a = claude_brain.command("m.json", "p.md", ends=("wrap_up",))                       # call.py's: no reads
        self.assertEqual(a[a.index("--tools") + 1], ""); self.assertIn("--strict-mcp-config", a)
        self.assertEqual(a[a.index("--allowedTools") + 1], "mcp__lotus")
        self.assertNotIn("PreToolUse", json.loads(a[a.index("--settings") + 1])["hooks"])

    def worked(self, brief, then, room=None):
        """One delegated worker on a running brain, with `then(session)` while it works; (what then returned, the workers'
        command lines, what each was told, the reports to the room)."""
        open(self.log, "w").close()
        room = room or FakeRoom(); s = self.session(room)
        async def go():
            await s.start()
            await s.worker_tool("delegate", {"description": "newest email", "brief": brief, "model": "haiku"})
            out = await then(s)
            await self.until(lambda: s.workers and all(t.done() for t in s.workers.values()), 20)
            await s.finish()
            return out
        out, log = asyncio.run(go()), calls(self.log)
        return (out, [c["argv"] for c in log if "--replay-user-messages" in c.get("argv", [])],
                [c["worker_brief"] for c in log if "worker_brief" in c], [t for _, t in room.pending if t.startswith("[automated] Worker w1")])

    MORE = {"id": "w1", "message": "And the one before?"}

    async def started(self): await self.until(lambda: any("worker_brief" in c for c in calls(self.log)), 20)   # however slowly the program starts

    def test_a_follow_up_resumes_the_same_worker(self):
        async def then(s):
            await self.until(lambda: all(t.done() for t in s.workers.values()))
            return await s.worker_tool("message_worker", self.MORE)
        out, wk, told, reports = self.worked("Who sent Ana's newest email?", then)
        self.assertEqual(out, "Sent to worker w1. It reports back here.")
        self.assertEqual(len(wk), 2)
        self.assertNotIn("--resume", wk[0]); self.assertEqual(wk[1][wk[1].index("--resume") + 1], "wk")
        self.assertEqual(wk[1][wk[1].index("--model") + 1], "haiku")
        self.assertEqual(told, ["Who sent Ana's newest email?", "And the one before?"]); self.assertEqual(len(reports), 2)

    def test_a_message_reaches_a_worker_while_it_works(self):
        async def then(s):
            await self.until(lambda: s.live["w1"].steps)
            return await s.worker_tool("message_worker", self.MORE)
        for when in ("mid-task", "right after delegate"):
            with self.subTest(when):
                out, wk, told, reports = self.worked("steps 4 then report", then if when == "mid-task" else
                                                     lambda s: s.worker_tool("message_worker", self.MORE))
                self.assertEqual(out, "Sent to worker w1, which is still working: it reads this at its next step.")
                self.assertEqual(len(wk), 1); self.assertEqual(told, ["steps 4 then report", "And the one before?"])
                self.assertEqual(len(reports), 1); self.assertIn("And the one before?", reports[0])

    def test_a_message_as_it_finishes_is_acted_on_once(self):
        """The race: sent at every moment around the end (its last step, its report written but not read, the pipe closing,
        the process gone, the report on its way), each message is taken by exactly one run, and each run reports."""
        ways = set()
        for delay in [x / 100 for x in range(16, 46, 2)]:
            with self.subTest(delay=delay):
                async def then(s):
                    await self.until(lambda: s.live["w1"].steps); await asyncio.sleep(delay)
                    return await s.worker_tool("message_worker", self.MORE)
                out, wk, told, reports = self.worked("steps 1 then report", then)
                self.assertEqual(told, ["steps 1 then report", "And the one before?"])
                self.assertEqual(len(reports), len(wk)); ways.add((len(wk), out[:22]))
                # one run: it did the message in the same turn (and says so), or in a turn of its own after its report (both are in it)
                if len(wk) == 1: self.assertTrue("And the one before?" in reports[0] or "\n\nThe newest email is from Ben." in reports[0], reports)
        self.assertGreater(len(ways), 1, ways)   # the delays did reach both sides of the end

    def test_a_message_it_took_after_its_report_keeps_both_reports(self):
        async def then(s): return await s.worker_tool("message_worker", self.MORE)
        async def late(s):
            await self.until(lambda: len(s.live["w1"].steps) == 1)   # its last step: it now waits for the message, then reports
            return await then(s)
        out, wk, told, [report] = self.worked("last words", late)
        self.assertEqual(len(wk), 1); self.assertEqual(told, ["last words", "And the one before?"])
        self.assertEqual(report, "[automated] Worker w1 (newest email) completed: The newest email is from Ben.\n\nThe newest email is from Ben.")

    def test_it_is_reachable_while_its_own_background_work_runs(self):
        """Dec 6, by voice: a worker told to wait 30 seconds did so in the background and ended its turn, and the change waited
        for its report."""
        async def then(s):
            await self.started(); await asyncio.sleep(0.2)   # its turn is over, its command isn't
            return await s.worker_tool("message_worker", self.MORE)
        out, wk, told, [report] = self.worked("background", then)
        self.assertIn("at its next step", out); self.assertEqual((len(wk), told), (1, ["background", "And the one before?"]))
        self.assertEqual(report, "[automated] Worker w1 (newest email) completed: Will do: And the one before?\n\nAll done, with: And the one before?.")   # not "Started the wait."

    def test_it_stays_reachable_while_the_turn_after_its_wait_thinks(self):
        async def then(s):
            await self.started(); await asyncio.sleep(1.1)   # its wait ended 0.3 s ago; IDLE_S has passed; its first words haven't come
            return await s.worker_tool("message_worker", self.MORE)
        with mock.patch.object(claude_worker, "IDLE_S", 0.1): out, wk, told, reports = self.worked("background slowly", then)
        self.assertIn("at its next step", out); self.assertEqual((len(wk), len(reports)), (1, 1)); self.assertIn("with: And the one before?", reports[0])

    def test_digest_keeps_answers_and_never_calls_a_cut_off_turn_done(self):
        said = lambda t: {"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}
        res = lambda t: {"type": "result", "subtype": "success", "result": t}
        took = lambda **kw: {"type": "user", "isReplay": True, "message": {"content": "m"}, **kw}
        bg = lambda *tasks: {"type": "system", "subtype": "background_tasks_changed", "tasks": list(tasks)}
        stop = {"type": "error", "message": "stopped after 30 minutes"}
        job, brief = {"task_id": "b1"}, took()
        for lines, want in (
                # an answer given with a server left running, then a message: both
                ([brief, bg(job), said("a"), res("From Ben. The preview is up."), took(), said("b"), res("From Ana.")], ("completed", "From Ben. The preview is up.\n\nFrom Ana.")),
                # it went on by itself: what it said as it waited goes, its answer to a message doesn't
                ([brief, bg(job), res("Waiting."), took(), said("b"), res("Will do."), bg(), said("c"), res("Done.")], ("completed", "Will do.\n\nDone.")),
                ([brief, bg(job), res("Waiting."), bg(), said("c"), res("Done.")], ("completed", "Done.")),
                # cut off in a turn after its report
                ([brief, bg(job), res("Waiting."), bg(), said("c"), stop], ("failed", "stopped after 30 minutes")),
                ([brief, bg(job), res("Waiting."), took(), said("b"), res("Will do."), bg(), said("c"), stop], ("failed", "Will do.\n\nstopped after 30 minutes")),
                # a server that never ends, with no turn open: its report stands
                ([brief, bg(job), said("a"), res("It's on port 8000."), stop], ("completed", "It's on port 8000.")),
                # the program's own: a watcher isn't work, and its notice isn't a message
                ([brief, bg({"task_id": "w", "ambient": True}), res("One."), bg(), took(origin={"kind": "task-notification"}), said("c"), res("Two.")], ("completed", "Two."))):
            self.assertEqual(claude_worker.digest([json.dumps(m) for m in lines])[:2], want)

    def test_background_work_never_holds_its_report_for_long(self):
        async def then(s): pass
        for brief, ends in (("background", "All done."), ("background quietly", "Started the wait.")):
            with self.subTest(brief), mock.patch.object(claude_worker, "IDLE_S", 0.2):
                t = time.time(); out, wk, told, reports = self.worked(brief, then)
                self.assertEqual(reports, [f"[automated] Worker w1 (newest email) completed: {ends}"]); self.assertLess(time.time() - t, 5)
        with mock.patch.object(claude_worker, "LOGS", self.d):   # a command that never ends: what it said stands when its time is up
            r = asyncio.run(claude_worker.run("background for ever", self.kb, timeout=1.5, live=worker_live.Live("t")))
        self.assertEqual((r["status"], r["summary"]), ("completed", "Started the wait."))

    def test_a_message_the_program_never_took_goes_with_a_follow_up(self):
        async def then(s):
            await self.until(lambda: s.live["w1"].steps)
            return await s.worker_tool("message_worker", self.MORE)
        out, wk, told, reports = self.worked("deaf, steps 2", then)
        self.assertEqual(told, ["deaf, steps 2", "And the one before?"])          # once, by the second run
        self.assertEqual(len(wk), 2); self.assertIn("--resume", wk[1]); self.assertEqual(len(reports), 2)

    def test_a_message_to_a_worker_that_cannot_be_picked_up_comes_back(self):
        room = FakeRoom(); s = self.session(room)
        async def run(*a, live=None, **kw): await asyncio.sleep(0.1); raise FileNotFoundError("claude isn't installed")
        again, tell = [], s.tell
        async def handed_back(note):   # the next message comes while the last one is being handed back
            if "ended before" in note: again.append(await s.message_worker(self.MORE))
            await tell(note)
        s.tell = handed_back
        async def go():
            s.delegate({"description": "newest email", "brief": "b"})
            t = time.time(); await s.message_worker(self.MORE)
            self.assertLess(time.time() - t, worker_live.OPEN_S / 2)   # the brain isn't held for a program that never started
            await s.workers["w1"]
        with mock.patch.object(claude_worker, "run", run): asyncio.run(go())
        self.assertIn('ended before it got your message', room.pending[-1][1]); self.assertIn("And the one before?", room.pending[-1][1])
        self.assertEqual(again, ["No worker w1 to follow up with: delegate a new one."])   # not left with a worker nobody reads

    def test_a_stopped_worker_gets_nothing_more(self):
        async def then(s):
            await self.until(lambda: s.live["w1"].steps)
            sent = await s.worker_tool("message_worker", self.MORE)
            return sent, await s.worker_tool("stop_worker", {"id": "w1"}), await s.worker_tool("message_worker", self.MORE)
        out, wk, told, reports = self.worked("deaf, steps 50", then)
        self.assertEqual(out[1:], ("Worker w1 stopped.", "No worker w1 to follow up with: delegate a new one."))
        self.assertEqual((len(wk), told, reports), (1, ["deaf, steps 50"], []))

    def test_it_runs_low_with_the_keys_and_says_none_back(self):
        async def then(s):
            await self.until(lambda: s.live["w1"].steps)
            return await s.worker_tool("message_worker", self.MORE)
        with mock.patch.object(keys, "load", lambda: {"home": {"fields": {"HOMESERVER_PASSWORD": "hunter2-canary"}}}):
            out, wk, told, [report] = self.worked("steps 3", then)
        self.assertEqual([c["nice"] for c in calls(self.log) if "nice" in c], [19])       # the voice wins the CPU
        self.assertIn("with «HOMESERVER_PASSWORD»", report)                                # it had the key; nobody here sees it
        with open(os.path.join(self.d, "listener.jsonl")) as f: self.assertNotIn("hunter2", f.read())

    def test_how_a_worker_is_going(self):
        """message_worker without a message: what it's doing, how long for and its last steps, with no saved value in it;
        nothing reaches the worker, and nothing of it reaches the brain unasked."""
        async def then(s):
            await self.until(lambda: len(s.live["w1"].steps) == 5, 10)
            s.tasks["t1"] = "Ben's request, on their Mac (started 10:00)"
            out = [await s.worker_tool("message_worker", a) for a in ({"id": "w1"}, {}, {"id": "w9"})]
            s.tasks.pop("t1"); return out + [len(s.speak.pending)]
        with mock.patch.object(keys, "load", lambda: {"home": {"fields": {"HOMESERVER_PASSWORD": "hunter2-canary"}}}):
            (one, every, none, unasked), wk, told, reports = self.worked("steps 4 then report", then)
        self.assertRegex(one, r"^Worker w1 \(newest email\), running for \d+ s\. Its last steps: \d+ s ago, ")
        self.assertIn("ago, ran a command: Wait a little", one); self.assertIn("it wrote: Step 2 with «HOMESERVER_PASSWORD».", one)
        self.assertNotIn("hunter2", one)
        self.assertEqual(every.splitlines()[1], "t1: Ben's request, on their Mac (started 10:00).")
        self.assertEqual((none, unasked, told, len(reports)), ("Worker w9 isn't running.", 0, ["steps 4 then report"], 1))

    def test_worker_status_uses_hours(self):
        now = 20000
        with mock.patch.object(worker_live.time, "time", return_value=now):
            live = worker_live.Live("t")
            live.steps.append((now - 3600, "Waiting"))
            for age, duration in ((10800, "3 h"), (12000, "3 h 20 min")):
                with self.subTest(age=age):
                    live.at = now - age
                    status = live.status()
                    self.assertTrue(status.startswith(f"running for {duration}. "), status)
            self.assertIn("1 h ago, Waiting", live.status())

    def test_worker_age_rounds_to_hours(self):
        for age, duration in ((89, "89 s"), (90, "2 min"), (3540, "59 min"), (3570, "1 h"),
                              (3600, "1 h"), (7199, "2 h")):
            with self.subTest(age=age):
                self.assertEqual(worker_live.ago(age), duration)

    def test_a_restarted_brain_still_has_its_workers(self):
        async def then(s):
            s.speak.session = s
            new = self.session(s.speak)                            # the day's session, resumed while w1 runs
            await self.until(lambda: s.live["w1"].steps)
            out = [new.check_workers("w1"), await new.worker_tool("message_worker", self.MORE)]
            return out + [next(new.ids)]
        out, wk, told, reports = self.worked("steps 4 then report", then)
        self.assertIn("Worker w1 (newest email), running", out[0]); self.assertIn("at its next step", out[1])
        self.assertEqual((out[2], len(wk), told), (2, 1, ["steps 4 then report", "And the one before?"]))

    def test_a_brain_restarted_mid_turn_takes_over_every_job(self):
        """The session that died: its jobs are the new one's, and a report that comes later is still for whoever asked."""
        async def then(s):
            room = s.speak; room.session = s
            s.tasks["t1"], s.asked["w1"], s.n_teammate = "Ben's request, on their Mac (started 10:00)", ("Ana", "newest email"), 1
            s.dead = True; new = self.session(room); room.session = new
            out = new.check_workers(), new.n_teammate
            s.tasks.pop("t1"); s.dead = False
            await s.workers["w1"]
            return *out, new.report_for, dict(new.tasks)
        (every, n, whose, left), wk, told, reports = self.worked("steps 2 then report", then)
        self.assertIn("Worker w1 (newest email), running", every); self.assertIn("t1: Ben's request", every)
        self.assertEqual((n, whose, left, len(reports)), (1, ("Ana", "newest email"), {}, 1))

    def test_a_message_moves_the_report_to_where_they_are(self):
        async def then(s):
            s.task_room["w1"] = away = object()                    # asked in a teammate's room, changed from home
            await s.worker_tool("message_worker", {"id": "w1"}); asked = s.task_room.get("w1")
            await s.worker_tool("message_worker", self.MORE)
            return asked is away, s.task_room
        out, *_ = self.worked("steps 2 then report", then)
        self.assertEqual(out, (True, {}))                          # a look moves nothing

    def test_a_message_gives_it_its_full_time_again(self):
        async def go():
            live = worker_live.Live("t")
            t = asyncio.create_task(claude_worker.run("steps 8 then report", self.kb, timeout=1.4, live=live))
            await self.until(lambda: len(live.steps) >= 4); await live.message("more")
            return await t
        with mock.patch.object(claude_worker, "LOGS", self.d): self.assertEqual(asyncio.run(go())["status"], "completed")

    def test_a_message_ends_the_turn_and_a_look_does_not(self):
        hooks = json.loads((a := claude_brain.command("m.json", "p.md"))[a.index("--settings") + 1])["hooks"]["PostToolUse"]
        hook = next(h for h in hooks if h["matcher"] == "mcp__lotus__message_worker")["hooks"][0]["command"]
        self.assertFalse(any("message_worker" in h["matcher"] for h in hooks if h["hooks"][0]["command"] != hook))
        sent, nobody = [[{"type": "text", "text": t}] for t in ("Sent to worker w1. It reports back here.", f"No worker w1 {listener.FollowUps.NOBODY}")]
        for inp, res, ends in (({"id": "w1", "message": "and Ben"}, sent, True), ({"id": "w1"}, sent, False), ({}, sent, False),
                               ({"message": " "}, sent, False), ({"id": "w1", "message": "and Ben"}, nobody, False)):   # it can still delegate it
            r = subprocess.run(hook, shell=True, input=json.dumps({"tool_input": inp, "tool_response": res}), capture_output=True, text=True)
            self.assertEqual("continue" in r.stdout, ends, (inp, r.stderr))

    def transcript(self, sid):
        d = os.path.join(self.home, "projects", "-kb"); os.makedirs(d, exist_ok=True)
        open(os.path.join(d, f"{sid}.jsonl"), "w").close()

    def test_interrupt_resume_and_the_compaction_copy(self):
        room = FakeRoom()
        self.transcript("s7")
        s = self.session(room, resume="s7")
        async def go():
            await s.start()
            await s.send("10:00:01 Ana: hold on")
            await asyncio.sleep(0.3)
            await s.restart()                                                   # more came in: the turn is stopped
            await self.until(lambda: s.idle_turn)
            sid, meta = await s.compacted_copy("the deck")
            await s.finish()
            return sid, meta
        sid, meta = asyncio.run(go())
        log = calls(self.log)
        self.assertTrue(any(c.get("interrupted") for c in log))
        brain = next(c for c in log if "--input-format" in c.get("argv", []))
        self.assertEqual(brain["argv"][brain["argv"].index("--resume") + 1], "s7")
        self.assertEqual((sid, meta["post_tokens"]), ("fork-1", 9000))
        fork = next(c for c in log if "--fork-session" in c.get("argv", []))
        live = brain["argv"]
        for flag in ("--mcp-config", "--system-prompt-file", "--settings"):          # the same as the live one: the cache holds
            self.assertEqual(fork["argv"][fork["argv"].index(flag) + 1], live[live.index(flag) + 1])
        self.assertTrue(any(c.get("user", "").startswith("/compact") and "the deck" in c["user"] for c in log))

    def test_a_session_resumed_after_an_update_is_told_whats_new(self):
        """Dec 6: a Lotus talked to that morning was updated at midday to set one-off reminders, resumed its session (whose
        instructions and tools stay the old ones) and said it couldn't set one."""
        logs = os.path.join(self.d, "logs"); os.makedirs(logs, exist_ok=True)
        sid = os.path.join(logs, f"session-claude-{listener.day():%Y%m%d}.txt")
        async def opened(line=None):
            r = object.__new__(listener.Room); r.session, r.team, r.logs = None, None, self.d
            for k, v in vars(FakeRoom()).items(): setattr(r, k, v)
            await r.open_day(); s = r.session; told = s.compacted
            if line: await s.send(line); await self.until(lambda: s.idle_turn)
            await s.finish()
            return told
        os.symlink(os.path.join(ROOT, "listener_prompt.md"), os.path.join(self.d, "listener_prompt.md"))
        with mock.patch.object(listener, "HERE", self.d), mock.patch.object(listener, "BRAIN", "claude"):
            self.assertIsNone(asyncio.run(opened("10:00:00 Ana: Morning, Lotus.")))   # a new session has it all already
            self.transcript("s1")
            self.assertIsNone(asyncio.run(opened()))                            # a plain restart: nothing to tell
            new = {**claude_brain.STOP, "description": "changed by the update"}
            with mock.patch.object(claude_brain, "STOP", new), mock.patch.object(claude_brain, "ADDENDUM", claude_brain.ADDENDUM + "\n\nA new rule."):
                self.assertIn("A new rule.", asyncio.run(opened()))             # restarted again before any turn: not told yet
                told = asyncio.run(opened("10:00:01 Ana: Lotus, remind me at 3."))
                self.assertIn(json.dumps(new), told); self.assertIn("A new rule.", told)
                self.assertNotIn(json.dumps(claude_brain.DELEGATE), told); self.assertNotIn("## Your tools here", told)   # only what changed
                sent = [c["user"] for c in calls(self.log) if "user" in c][-1]
                self.assertTrue(sent.startswith("[automated] You've been updated.") and sent.endswith("Ana: Lotus, remind me at 3."), sent)
                self.assertIsNone(asyncio.run(opened()))                        # told once
                os.remove(sid + ".told")                                        # a session from before any of this: all of it
                self.assertIn(json.dumps(claude_brain.DELEGATE), asyncio.run(opened()))
                with mock.patch.object(claude_brain.ClaudeSession, "whats_new", side_effect=OSError("disk full")):
                    self.assertIsNone(asyncio.run(opened()))                    # never keeps the day's session from opening

    def logged(self, *lines, logs=None, **kw):
        """Today's lines as the machine wrote them down: ("10:00:00", "Ben", "Hi."), or Lotus's own words, written by `brain`."""
        logs = logs or os.path.join(self.d, "logs"); os.makedirs(logs, exist_ok=True); d = listener.day()
        for t, who, text in lines:
            kind, r = ("listener", {"at": f"{d}T{t}", "kind": "say", "text": text}) if who == "Lotus" else ("lines", {"t": f"{d}T{t}", "who": who, "text": text})
            with open(os.path.join(logs, f"{kind}-{d:%Y%m%d}.jsonl"), "a") as f: f.write(json.dumps({**r, **kw}) + "\n")

    async def opened(self, line=None, paired=True):
        """Lotus starts, on the day so far: what it's handed. With `line`, its first turn too, and who it took to be asking."""
        r = object.__new__(listener.Room); r.session, r.team, r.logs = None, None, os.path.join(self.d, "logs")
        for k, v in vars(FakeRoom()).items(): setattr(r, k, v)
        if paired: r.team = visits.Team(r, "ana", "Ana", 0, "k")
        r.flush = lambda: asyncio.sleep(0)
        await r.open_day(); s = r.session; told = s.handover and s.handover[0]
        if line:
            await s.send(line); asked = s.answering; await self.until(lambda: s.idle_turn)
            self.assertIsNone(s.handover)
        await s.finish()
        return (told, asked) if line else told

    def other_model_ran(self):
        """ChatGPT had the last turn, just now."""
        p = os.path.join(self.d, "logs", f"places-{listener.day():%Y%m%d}.json")
        with open(p) as f: was = json.load(f)
        with open(p, "w") as f: json.dump({"last": "codex", "turns": {**was["turns"], "codex": datetime.datetime.now().isoformat()}}, f)

    @clock.afternoon
    def test_a_switch_of_model_hands_over_the_day(self):
        """A Lotus switched from Claude to ChatGPT was asked what they'd just been talking about, and found nothing."""
        os.symlink(os.path.join(ROOT, "listener_prompt.md"), os.path.join(self.d, "listener_prompt.md"))
        self.logged(("10:00:00", "Ben", "Lotus, remind me to stretch.")); self.logged(("10:00:02", "Lotus", "Done.\nAt 10:30."), brain="codex")
        with mock.patch.object(listener, "HERE", self.d), mock.patch.object(listener, "BRAIN", "claude"):
            for paired in (False, True, True):                                  # no turn yet, then another restart: still owed
                self.assertIn("Ben: Lotus, remind me to stretch.", asyncio.run(self.opened(paired=paired)))
            with mock.patch.object(claude_brain.Claude, "user", side_effect=OSError("gone")):   # its first turn never starts
                asyncio.run(self.opened("[automated] Worker w0 finished."))
            told, asked = asyncio.run(self.opened("[automated] Worker w1 finished."))
            self.assertIn("  10:00:02 Lotus: Done.\n  At 10:30.", told)
            self.assertIn("check before you do it again", told)                 # a worker may have outlived the process that ran it
            self.assertIsNone(asked)                                            # nobody in the hand-over is taken for the asker
            sent = [c["user"] for c in calls(self.log) if "user" in c][-1]
            self.assertTrue(sent.startswith("[automated] You haven't heard") and sent.endswith("Worker w1 finished."), sent)
            self.transcript("s1")
            self.assertIsNone(asyncio.run(self.opened()))                       # handed over once
            now = datetime.datetime.now().isoformat(); self.other_model_ran()
            self.logged(("11:00:00", "Ben", "Lotus, what's next?"), written=now)
            self.logged(("09:00:00", "Cy", "Settled only now."), written=now)   # said long before its last turn, and given to Ana since
            with mock.patch.object(claude_brain, "ADDENDUM", claude_brain.ADDENDUM + "\n\nA new rule."):   # updated meanwhile: both notes
                told, _ = asyncio.run(self.opened("11:05:00 Ana: Lotus, hi."))
            self.assertIn("what's next?", told); self.assertIn("Settled only now.", told); self.assertNotIn("stretch", told)
            sent = [c["user"] for c in calls(self.log) if "user" in c][-1]
            self.assertLess(sent.index("what's next?"), sent.index("A new rule."))

    def test_a_hand_over_leaves_out_what_is_about_to_be_sent_and_other_days(self):
        s = self.session(FakeRoom()); self.logged(("10:00:00", "Ana", "Lotus, find the deck."), ("10:00:05", "Ana", "The blue one."), logs=self.d)
        with open(os.path.join(self.d, "lines-20200101.jsonl"), "w") as f: f.write(json.dumps({"t": "2020-01-01T10:00:00", "who": "Ana", "text": "Long ago."}) + "\n")
        s.catch_up(False, "10:00:05 Ana: The blue one.", restarted=True)
        self.assertIn("find the deck", s.handover[0]); self.assertNotIn("The blue one.", s.handover[0]); self.assertNotIn("Long ago.", s.handover[0])

    def test_a_hand_over_says_which_workers_are_still_there(self):
        """A session lost mid-day, with no restart of Lotus: its workers run on, and the new one can message them."""
        s = self.session(FakeRoom()); s.tasks = {"w1": "the deck (started 10:00)"}; self.logged(("10:00:00", "Ana", "Lotus, find the deck."), logs=self.d)
        s.catch_up(False, "", restarted=False); self.assertIn("w1: the deck (started 10:00).", s.handover[0])
        s.tasks = {}
        s.catch_up(False, "", restarted=False); self.assertIn("No workers are running.", s.handover[0])
        s.catch_up(False, "", restarted=True); self.assertIn("can't report or be messaged any more", s.handover[0])

    def test_a_session_that_is_gone_starts_a_new_one(self):
        room = FakeRoom()
        with open(os.path.join(self.d, "sid"), "w") as f: f.write("gone")
        s = self.session(room, resume="gone")
        async def go():
            await s.start(); await s.finish()
        asyncio.run(go())
        brain = next(c for c in calls(self.log) if "--input-format" in c.get("argv", []))
        self.assertNotIn("--resume", brain["argv"])
        self.assertFalse(os.path.exists(os.path.join(self.d, "sid")))

    def test_a_say_call_before_its_stream_is_said_once(self):
        room = FakeRoom()
        s = self.session(room)
        async def go():
            await s.start()
            await s.send("10:00:01 Ana: race")
            await self.until(lambda: s.idle_turn)
            await s.finish()
        asyncio.run(go())
        self.assertEqual([p for _, p in room.spoken], ["On it, Ana.", "Looking now."])   # the streamed words, not also the whole

    def test_a_held_reply_stops_making_its_voice(self):
        room = FakeRoom()
        replies = []
        async def held(parts, to=None, cut=False): replies.append(parts); return "held"   # they kept talking: nothing is played
        room.speak = held
        s = self.session(room)
        async def go():
            await s.start()
            await s.send("10:00:01 Ana: who sent my last email?")
            await self.until(lambda: room.pending and s.idle_turn)
            await s.finish()
        asyncio.run(go())
        self.assertIn("held", [e["kind"] for e in self.events()])
        self.assertTrue(replies[0].cut)   # its pieces not yet made are skipped, so the next reply doesn't wait behind them

    def test_a_usage_limit_is_said_once(self):
        room = FakeRoom()
        s = self.session(room)
        async def go():
            await s.start()
            for line in ("10:00:01 Ana: limit?", "10:00:05 Ana: limit again?"):
                await s.send(line)
                await self.until(lambda: s.idle_turn)
            await asyncio.sleep(0.2)
            await s.finish()
        asyncio.run(go())
        said = [p for _, p in room.spoken]
        self.assertEqual(len(said), 1); self.assertIn("usage limit", said[0])
        self.assertEqual([e["status"] for e in self.events() if e["kind"] == "rate_limit"], ["rejected", "rejected"])

    def test_a_dead_sign_in_is_said_once(self):
        room = FakeRoom()
        s = self.session(room)
        async def go():
            await s.start()
            for line in ("10:00:01 Ana: logged out?", "10:00:05 Ana: still logged out?"):
                await s.send(line)
                await self.until(lambda: s.idle_turn)
            await asyncio.sleep(0.2)
            await s.finish()
        asyncio.run(go())
        said = [p for _, p in room.spoken]
        self.assertEqual(len(said), 1); self.assertIn("sign in to Claude again", said[0])

    def test_a_dead_program_puts_the_lines_back(self):
        room = FakeRoom()
        s = self.session(room)
        async def go():
            await s.start()
            s.client.p.kill(); await s.client.p.wait()
            await s.send("10:00:01 Ana: anyone there?")
        asyncio.run(go())
        self.assertTrue(s.dead)
        self.assertEqual(room.pending[0], (None, "10:00:01 Ana: anyone there?"))


class Selection(unittest.TestCase):
    def test_which_brain(self):
        with mock.patch.object(listener, "PARTNER", None):
            self.assertEqual(listener.brain({}), "claude")                                   # a Claude login
            self.assertEqual(listener.brain({"CLAUDE_CODE_OAUTH_TOKEN": "t"}), "claude")      # a setup token: still a subscription
            self.assertEqual(listener.brain({"ANTHROPIC_API_KEY": "k"}), "opus")              # an API key: the Agent SDK
            self.assertEqual(listener.brain({"LOTUS_BRAIN": "opus"}), "opus")                # said outright: as said
            self.assertEqual(listener.brain({"LOTUS_BRAIN": "codex", "ANTHROPIC_API_KEY": "k"}), "codex")
            self.assertEqual(listener.brain({"LOTUS_BRAIN": "Claude"}), "claude")
        with mock.patch.object(listener, "PARTNER", object()):
            self.assertEqual(listener.brain({}), "opus")                                     # a portal company's machine
            self.assertEqual(listener.brain({"LOTUS_BRAIN": "claude"}), "opus")             # ...whatever it says


class Allowlist(unittest.TestCase):
    def c(self, name, url="https://example.com/mcp", status="connected"): return {"name": name, "url": url, "status": status}

    def test_provider_servers_and_exact_names(self):
        k = claude_worker.kind_of
        self.assertEqual(k(self.c("claude.ai Gmail", "https://gmailmcp.googleapis.com/mcp/v1")), "mail")
        self.assertEqual(k(self.c("claude.ai Gmail 1a2b3c4d", "https://gmailmcp.googleapis.com/mcp/v1")), "mail")   # a second account
        self.assertEqual(k(self.c("claude.ai Slack")), "chat")
        self.assertEqual(k(self.c("claude.ai HubSpot")), "crm")
        for bad in ("claude.ai Stripe", "claude.ai Mercury", "claude.ai Gmail Pay", "claude.ai Acme HubSpot", "claude.ai Uber"):
            self.assertIsNone(k(self.c(bad)), bad)
        self.assertIsNone(k(self.c("plugin:x:slack", "https://mcp.slack.com/mcp")))   # the machine's own, not the account's
        self.assertIsNone(k(self.c("my-gmail", "https://gmailmcp.googleapis.com/mcp/v1")))

    def test_env_adds_and_removes(self):
        with mock.patch.dict(os.environ, {"LOTUS_CLAUDE_APPS": "Figma", "LOTUS_CLAUDE_APPS_DENY": "slack"}):
            self.assertEqual(claude_worker.kind_of(self.c("claude.ai Figma")), "extra")
            self.assertIsNone(claude_worker.kind_of(self.c("claude.ai Slack")))

    def test_parse_mcp_list(self):
        got = claude_worker.parse_list("Checking MCP server health…\n\nclaude.ai Gmail: https://gmailmcp.googleapis.com/mcp/v1 - ✔ Connected\n"
                                       "plugin:a:b: https://x.test/mcp (HTTP) - ! Needs authentication\n"
                                       "trigger: npx -y trigger.dev@latest mcp - ✔ Connected\nclaude.ai T: https://t.test - ✘ Failed to connect")
        self.assertEqual([(g["name"], g["url"], g["status"]) for g in got],
                         [("claude.ai Gmail", "https://gmailmcp.googleapis.com/mcp/v1", "connected"), ("plugin:a:b", "https://x.test/mcp", "needs-auth"),
                          ("trigger", "npx -y trigger.dev@latest mcp", "connected"), ("claude.ai T", "https://t.test", "failed")])

    def test_configure_and_the_worker_settings(self):
        d = tempfile.mkdtemp(); h = os.path.join(d, "home")
        with mock.patch.dict(os.environ, {"LOTUS_CLAUDE_BIN": fake_claude(d), "FAKE_CLAUDE_LOG": os.path.join(d, "log")}):
            ok = claude_worker.configure(h=h)
            self.assertEqual([a["name"] for a in ok], ["claude.ai Gmail", "claude.ai Slack"])     # the plugin's copy hid Slack
            seen = claude_worker.configured(h)
            self.assertEqual(sorted(seen["denied"]), ["claude.ai Gmail Pay", "claude.ai Stripe", "plugin:x:slack"])
            with open(os.path.join(d, "log")) as f: lists = [json.loads(l)["argv"] for l in f if '"list"' in l]
            self.assertEqual(len(lists), 2)                                                       # asked again with the copy off
            self.assertIn("plugin:x:slack", lists[1][lists[1].index("--settings") + 1])
            self.assertTrue(claude_worker.status(h)["signed_in"])
        st = claude_worker.settings(seen)
        self.assertEqual(sorted(x["serverName"] for x in st["deniedMcpServers"]), sorted(seen["denied"]))
        guard = st["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("claude_ai_Gmail", guard)
        # the allowed connectors' tools are allowed outright (a send isn't left to auto mode's classifier); only those
        self.assertEqual(st["permissions"]["allow"], ["mcp__claude_ai_Gmail", "mcp__claude_ai_Slack"])
        a = claude_worker.command(d, "opus", "", seen)
        self.assertNotIn("--strict-mcp-config", a); self.assertEqual(a[a.index("--setting-sources") + 1], "user")
        self.assertEqual(a[a.index("--permission-prompts") + 1], "none")

    def test_a_second_listing_only_when_a_copy_hides_the_accounts(self):
        calls = []
        def lst(h=None, timeout=45, deny=()):
            calls.append(sorted(deny))
            return [{"name": "claude.ai Slack", "url": "https://mcp.slack.com/mcp", "status": "connected"},
                    {"name": "plugin:x:slack", "url": "https://mcp.slack.com/mcp", "status": "needs-auth"}]
        with mock.patch.object(claude_worker, "list_connectors", lst):
            claude_worker.list_all()
        self.assertEqual(calls, [[]])                     # the account's Slack shows already: nothing hidden, one listing

    def test_the_guard_hook(self):
        import subprocess
        def run(tool, allowed="claude_ai_Gmail"):
            out = subprocess.run([sys.executable, "-I", "-c", claude_worker.GUARD, allowed], input=json.dumps({"tool_name": tool}),
                                 capture_output=True, text=True).stdout.strip()
            return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "allow"
        self.assertEqual(run("mcp__claude_ai_Gmail__search_threads"), "allow")
        self.assertEqual(run("Bash"), "allow")
        self.assertEqual(run("mcp__claude_ai_Stripe__create_refund"), "deny")
        self.assertEqual(run("mcp__claude_ai_Gmail_Pay__send"), "deny")                     # a server, not a prefix of one
        self.assertEqual(run("mcp__claude_ai_Gmail__get_message", "-"), "deny")             # nothing allowed: nothing passes

    def test_end_turn_hooks(self):
        import shlex, subprocess
        hooks = json.loads((a := claude_brain.command())[a.index("--settings") + 1])["hooks"]["PostToolUse"]
        def run(tool, inp):
            cmd = next(h["hooks"][0]["command"] for h in hooks if re.fullmatch(h["matcher"], tool))
            return subprocess.run(shlex.split(cmd), input=json.dumps({"tool_name": tool, "tool_input": inp}),
                                  capture_output=True, text=True).stdout.strip()
        self.assertEqual(json.loads(run("mcp__lotus__say", {"text": "hi"}))["continue"], False)
        self.assertEqual(run("mcp__lotus__say", {"text": "hi", "last": False}), "")
        self.assertEqual(json.loads(run("mcp__lotus__delegate", {}))["continue"], False)
        self.assertFalse(any(re.fullmatch(h["matcher"], "mcp__lotus__recall") for h in hooks))

    def test_a_dead_sign_in_is_said_plainly(self):
        dead = [json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": "Not logged in · Please run /login"})]
        st, summary = claude_worker.digest(dead)[:2]
        self.assertEqual(st, "failed"); self.assertEqual(summary, claude_worker.RENEW)
        self.assertIn("sign in to Claude again", summary)

    def test_digest(self):
        ok = [json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Done."})]
        self.assertEqual(claude_worker.digest(ok)[:2], ("completed", "Done."))
        bad = [json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": "Claude AI usage limit reached"})]
        self.assertEqual(claude_worker.digest(bad)[:2], ("failed", "Claude AI usage limit reached"))
        self.assertEqual(claude_worker.digest([])[0], "failed")
        self.assertEqual(claude_worker.digest([json.dumps({"type": "system", "session_id": "s9"})] + ok)[4], "s9")


@unittest.skipUnless(os.environ.get("LOTUS_LIVE_CLAUDE"), "uses a real Claude account's plan: set LOTUS_LIVE_CLAUDE=1")
class Live(unittest.TestCase):
    """The real `claude` program, signed in on this machine: a room line in, Lotus acknowledges out loud (streamed),
    hands the task to a worker, the worker reads Gmail through the account's connector, and its report comes back."""
    def test_a_room_turn_and_a_gmail_worker(self):
        claude_worker.configure()
        d = tempfile.mkdtemp(); room = FakeRoom()
        with mock.patch.object(listener, "TURN", os.path.join(d, "turn.json")), mock.patch.object(listener, "save_workers", lambda: None), \
                mock.patch.object(claude_brain, "MODEL", os.environ.get("LOTUS_LIVE_MODEL", "sonnet")), mock.patch.object(claude_brain, "KB", d):
            s = claude_brain.ClaudeSession(os.path.join(d, "listener.jsonl"), room, None, os.path.join(d, "sid"))
            async def go():
                await s.start()
                t0 = time.time()
                await s.send(f"{time.strftime('%H:%M:%S')} {listener.host() or 'Ana'}: Lotus, who sent my newest email? Read only, "
                             "change nothing. Use a sonnet worker.")
                end = time.time() + 240
                while not any("[automated] Worker" in t for _, t in room.pending) and time.time() < end: await asyncio.sleep(0.2)
                await s.finish()
                return t0
            t0 = asyncio.run(go())
        with open(os.path.join(d, "listener.jsonl")) as f: ev = [json.loads(l) for l in f]
        print("\n   spoken:", [(round(t - t0, 2), p) for t, p in room.spoken])
        print("   report:", [t for _, t in room.pending][-1][:300])
        self.assertTrue(room.spoken, "Lotus said nothing")
        self.assertTrue(any(e["kind"] == "delegate" for e in ev))
        tools = next(e for e in ev if e["kind"] == "worker_tools")["tools"]
        self.assertTrue(any(t.startswith("mcp__claude_ai_Gmail") for t in tools), tools)


if __name__ == "__main__":
    unittest.main()
