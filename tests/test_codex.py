"""LOTUS_BRAIN=codex end to end, with no model or network: a fake `codex` (FAKE below) plays the app-server the brain
talks to, the one each of the room's workers runs on, and the `codex exec` of a worker nobody messages. Checks the brain's lock-down on its command line, the model fallback
on an account without Sol Ultrafast, a line going in, delegate starting a Codex worker in the team's folder, the worker's
report coming back to the room, recall, Codex's own compaction, and the connector allowlist. Needs the Lotus venv
(listener imports the Agent SDK):

    .venv/bin/python -m unittest tests.test_codex

The real thing, opt-in (acts for real on the signed-in ChatGPT account: it only searches Gmail, then prints who the
newest email is from):

    LOTUS_LIVE_CODEX=1 LOTUS_CODEX_HOME=<a signed-in home> .venv/bin/python -m unittest tests.test_codex.Live
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, json, os, sys, tempfile, textwrap, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import codex_worker, listener, codex_brain, worker_live

LISTING = ["app-server", "-c", "features.plugins=true"]   # codex_worker.list_apps's own process: the only one with plugins on

FAKE = r'''#!PYTHON
import json, os, sys
LOG = os.environ["FAKE_CODEX_LOG"]
def log(**kw):
    with open(LOG, "a") as f: f.write(json.dumps(kw) + "\n")
args = sys.argv[1:]
SLACK = os.path.join(os.environ.get("CODEX_HOME") or "", "plugins", "cache", "remote", "slack")
log(argv=args, home=os.environ.get("CODEX_HOME"))
if args[:2] == ["login", "status"]:
    print("Logged in using ChatGPT"); sys.exit(0)
if args[:1] == ["exec"]:
    for m in [{"type": "thread.started", "thread_id": "x"}, {"type": "turn.started"},
              {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": "codex_apps", "tool": "gmail.search_emails",
                                                 "arguments": {"max_results": 1}, "status": "completed"}},
              {"type": "item.completed", "item": {"type": "agent_message", "text": "The newest email is from Ana."}},
              {"type": "turn.completed", "usage": {"input_tokens": 10}}]:
        print(json.dumps(m), flush=True)
    sys.exit(0)
if args[:1] != ["app-server"]: sys.exit(2)
def send(m): sys.stdout.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n"); sys.stdout.flush()
def wait_for(i):
    for line in sys.stdin:
        m = json.loads(line)
        if m.get("id") == i and "method" not in m: log(reply=m); return m
def worker(first):
    """The room's worker on its own app-server, as Codex 0.170 was measured to behave (docs/managed.md): a steer is accepted
    while its turn runs, and then acted on, and refused once it's over. The brief says what it does, as in test_claude."""
    import threading, time
    lock, steered, st, replies = threading.Lock(), [], {"turn": True}, []
    tid = first["params"].get("threadId") or "x"
    def serve(m):
        meth, p = m.get("method"), m.get("params") or {}
        if meth == "thread/start" or meth == "thread/resume":
            log(nice=os.nice(0), cwd=os.path.realpath(os.getcwd()), worker_thread={k: v for k, v in p.items() if k != "developerInstructions"}, rules=p.get("developerInstructions"))
            send({"id": m["id"], "result": {"thread": {"id": tid}}})
        elif meth == "turn/start":
            log(worker_brief=p["input"][0]["text"], effort=p.get("effort"))
            send({"id": m["id"], "result": {"turn": {"id": "t1"}}})
            threading.Thread(target=turn, args=(p["input"][0]["text"],)).start()
        elif meth == "turn/steer":
            with lock:
                ok = st["turn"] and p["expectedTurnId"] == "t1" and "deaf" not in st["brief"]
                if ok: steered.append(p["input"][0]["text"]); log(worker_brief=steered[-1])
                send({"id": m["id"], "result": {"turnId": "t1"}} if ok else {"id": m["id"], "error": {"code": -32600, "message": "no active turn to steer"}})
        elif "method" not in m: replies.append(m); log(worker_reply=m)
    def item(how, **it): send({"method": "item/" + how, "params": {"threadId": tid, "item": it}})
    def turn(brief):
        st["brief"], did = brief, []
        for i in range(int(brief.split("steps ")[1].split()[0]) if "steps " in brief else 0):
            item("completed", type="agentMessage", phase="commentary", text=f"Step {i} with {os.environ.get('HOMESERVER_PASSWORD', 'nothing')}.")
            item("started", type="commandExecution", command="/bin/zsh -lc 'sleep 0.2'"); time.sleep(0.2)
        if "helper" in brief:   # a sub-agent's turn ends on the same stream
            send({"method": "item/completed", "params": {"threadId": "sub", "item": {"type": "agentMessage", "phase": "final_answer", "text": "The helper is done."}}})
            send({"method": "turn/completed", "params": {"threadId": "sub", "turn": {"status": "completed"}}})
        if "asks" in brief:
            for i, meth in enumerate(("item/commandExecution/requestApproval", "mcpServer/elicitation/request")): send({"id": 70 + i, "method": meth, "params": {"threadId": tid}})
            while len(replies) < 2: time.sleep(0.01)
        if "die" in brief: os._exit(1)
        item("started", type="mcpToolCall", server="codex_apps", tool="gmail.search_emails")
        item("completed", type="mcpToolCall", server="codex_apps", tool="gmail.search_emails", status="completed")
        while True:
            with lock: told, steered[:] = list(steered), []
            did += told
            item("completed", type="agentMessage", phase="final_answer", text="The newest email is from Ana." if not told else "Did: " + " + ".join(told) + (" with " + os.environ["HOMESERVER_PASSWORD"] if "HOMESERVER_PASSWORD" in os.environ else ""))
            if "last words" in brief and not did:
                while not steered: time.sleep(0.01)
            with lock:
                if not steered: st["turn"] = False; break
        send({"method": "thread/tokenUsage/updated", "params": {"threadId": tid, "tokenUsage": {"total": {"inputTokens": 10}}}})
        send({"method": "turn/completed", "params": {"threadId": tid, "turn": {"id": "t1", "status": "completed"}}})
    serve(first)
    for line in sys.stdin: serve(json.loads(line))
    os._exit(0)
for line in sys.stdin:
    m = json.loads(line); meth, p = m.get("method"), m.get("params") or {}
    if "id" not in m: continue
    if meth in ("thread/start", "thread/resume") and "developerInstructions" in p: worker(m)
    if meth == "initialize": send({"id": m["id"], "result": {}})
    elif meth == "model/list":
        send({"id": m["id"], "result": {"data": [{"id": "gpt-plus", "model": "gpt-plus", "isDefault": True, "serviceTiers": [{"id": "priority", "name": "Fast", "description": ""}]}]}})
    elif meth == "app/list":
        # As Codex 0.170 and 0.174 (2026-12-07): an app that came as a plugin is listed only with plugins on, once its files are there
        late = [{"id": "asdk_app_slack", "name": "Slack", "isAccessible": True}] if "features.plugins=true" in args and os.path.isdir(SLACK) else []
        send({"id": m["id"], "result": {"data": [*late, {"id": "connector_2128aebfecb84f64a069897515042a44", "name": "Gmail", "isAccessible": True},
                                                 {"id": "asdk_app_wallet", "name": "Wallet", "isAccessible": True},
                                                 {"id": "asdk_app_x", "name": "Other", "isAccessible": False}], "nextCursor": "2"}})
    elif meth == "plugin/installed":   # named at once; its files come a little later, or never
        if os.environ.get("FAKE_NO_PLUGINS") == "error": send({"id": m["id"], "result": {"marketplaces": [], "marketplaceLoadErrors": [{"message": "offline"}]}}); continue
        send({"id": m["id"], "result": {"marketplaces": [{"name": "remote", "plugins": [{"name": "slack", "enabled": True, "localVersion": None}]}]}})
        if not os.environ.get("FAKE_NO_PLUGINS"): os.makedirs(SLACK, exist_ok=True)
    elif meth == "mcpServerStatus/list":   # every app's tools, enabled or not, with their own annotations
        tool = lambda app, i, name, **a: (f"{app}.{name}", {"name": f"{app}.{name}", "title": name, "annotations": a, "_meta": {"connector_id": i}})
        g, w = "connector_2128aebfecb84f64a069897515042a44", "asdk_app_wallet"
        send({"id": m["id"], "result": {"data": [{"name": "codex_apps", "tools": dict([
            tool("gmail", g, "search_emails", readOnlyHint=True, destructiveHint=False),
            tool("gmail", g, "read_email", readOnlyHint=True),
            tool("gmail", g, "send_email", readOnlyHint=False, destructiveHint=False, openWorldHint=True),
            tool("gmail", g, "delete_emails", readOnlyHint=False, destructiveHint=True),
            tool("gmail", g, "odd_one", readOnlyHint=True, destructiveHint=True),
            tool("wallet", w, "list_saved_cards", readOnlyHint=True)])}]}})
    elif meth == "thread/start":
        log(thread_start={k: v for k, v in p.items() if k != "baseInstructions"}, tools=[t["name"] for t in p.get("dynamicTools", [])],
            instructions_end=p.get("baseInstructions", "")[-600:])
        send({"id": m["id"], "result": {"thread": {"id": "th1"}, "model": p.get("model"), "serviceTier": p.get("serviceTier")}})
    elif meth == "turn/start":
        log(environments=p.get("environments"))
        send({"id": m["id"], "result": {"turn": {"id": "t1"}}})
        send({"method": "turn/started", "params": {"turn": {"id": "t1"}}})
        send({"method": "item/started", "params": {"item": {"type": "contextCompaction"}}})
        send({"id": 900, "method": "item/tool/call", "params": {"tool": "recall", "arguments": {"query": "invoice"}}})
        wait_for(900)
        send({"id": 901, "method": "item/tool/call", "params": {"tool": "delegate", "arguments": {
            "description": "newest email", "brief": "Find who sent Ana's newest email; report it in a sentence.", "effort": "high"}}})
        wait_for(901)
        send({"id": 902, "method": "item/commandExecution/requestApproval", "params": {}})
        wait_for(902)
        send({"method": "turn/completed", "params": {"turn": {"id": "t1", "status": "completed"}}})
    elif meth == "turn/interrupt": send({"id": m["id"], "result": {}})
    else: send({"id": m["id"], "error": {"code": -1, "message": "fake: " + str(meth)}})
'''


def fake_codex(d):
    path = os.path.join(d, "codex")
    with open(path, "w") as f: f.write(FAKE.replace("#!PYTHON", "#!" + sys.executable))
    os.chmod(path, 0o755)
    return path


def calls(log):
    with open(log) as f: return [json.loads(l) for l in f if l.endswith("\n")]   # the stand-in may still be writing the last one


async def until(ok, s=10):
    for _ in range(int(s / 0.01)):
        if ok(): return
        await asyncio.sleep(0.01)
    raise AssertionError("it never happened")


class FakeRoom:
    """What CodexSession touches of listener.Room on a turn with no speech."""
    def __init__(self):
        self.pending, self.wake, self.flushed, self.conv = [], False, 0, None
        self.heard_t, self.gate_ms, self.t_clear, self.t_spoke, self.t_unsaid = {}, None, None, None, None
        self.mouth = types.SimpleNamespace(t_audio=None, gen=0)
    def lights(self, **kw): pass
    async def flush(self): self.flushed += 1


class Brain(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.home, self.log = os.path.join(self.d, "codex-home"), os.path.join(self.d, "calls.jsonl")
        self.kb = os.path.join(self.d, "kb"); os.makedirs(self.kb)
        self.env = mock.patch.dict(os.environ, {"LOTUS_CODEX_HOME": self.home, "LOTUS_CODEX_BIN": fake_codex(self.d),
                                                "FAKE_CODEX_LOG": self.log})
        self.env.start()
        self.patches = [mock.patch.object(codex_brain, "HOME", self.home), mock.patch.object(codex_brain, "WORKERS", "codex"),
                        mock.patch.object(codex_brain, "KB", self.kb), mock.patch.object(listener, "TURN", os.path.join(self.d, "turn.json")),
                        mock.patch.object(codex_brain, "TURN", os.path.join(self.d, "turn.json")),
                        mock.patch.object(codex_brain, "save_workers", lambda: None),
                        mock.patch("search_today.search", lambda q: f"(passages for {q})")]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in self.patches: p.stop()
        self.env.stop()

    def run_turn(self):
        room = FakeRoom()
        s = codex_brain.CodexSession(os.path.join(self.d, "listener.jsonl"), room, None, os.path.join(self.d, "sid"))
        async def go():
            await s.start()
            await s.send("10:00:01 Ana: who sent my last email?")
            for _ in range(200):
                if room.pending and s.idle_turn: break
                await asyncio.sleep(0.05)
            nxt = []
            async def ask(text): nxt.append(text)
            s.ask = ask
            await s.send("10:01:00 Ana: thanks")   # the compaction note rides on the next turn
            s.closing = True
            await s.client.disconnect()
            return nxt
        nxt = asyncio.run(go())
        with open(os.path.join(self.d, "listener.jsonl")) as f: events = [json.loads(l) for l in f]
        return room, s, calls(self.log), events, nxt

    def test_a_turn_end_to_end(self):
        room, s, log, events, nxt = self.run_turn()
        servers = [c for c in log if c.get("argv", [None])[0] == "app-server"]
        self.assertIn(LISTING, [c["argv"] for c in servers])   # no connectors listed yet: listed in the background
        server = next(c for c in servers if c["argv"] != LISTING)
        overrides = server["argv"][1:]
        for o in ("features.apps=true", "apps._default.enabled=false", "apps._default.destructive_enabled=false",
                  'web_search="cached"', "features.computer_use=false", "project_doc_max_bytes=0",
                  f"model_auto_compact_token_limit={codex_brain.COMPACT_AT}"):
            self.assertIn(o, overrides)
        for f in codex_brain.FILES: self.assertIn(f"features.{f}=false", overrides)
        self.assertEqual({json.dumps(c["environments"]) for c in log if "environments" in c}, {"[]"})   # no turn has a machine to open files on
        self.assertFalse([o for o in overrides if "approval_mode" in o])   # the brain never pre-approves an app's tool
        self.assertEqual(server["home"], self.home)
        start = next(c for c in log if "thread_start" in c)
        self.assertEqual(start["thread_start"]["model"], "gpt-plus")        # no gpt-6.2-sol on this account: its default
        self.assertNotIn("serviceTier", start["thread_start"])            # ...and no Ultrafast: the standard tier
        self.assertEqual(start["thread_start"]["sandbox"], "read-only")
        for t in ("recall", "delegate", "message_worker", "stop_worker"): self.assertIn(t, start["tools"])
        self.assertNotIn("compact", start["tools"])
        apps = {k: v for k, v in start["thread_start"]["config"].items() if k.startswith("apps.")}
        gmail = "apps.connector_2128aebfecb84f64a069897515042a44"
        self.assertEqual({k: v for k, v in apps.items() if k.endswith(".default_tools_enabled")},   # every app's tools off
                         {"apps.asdk_app_wallet.default_tools_enabled": False, f"{gmail}.default_tools_enabled": False})
        # ...and on are only the reads, if the background listing already finished (a slow CI runner gets there first)
        self.assertLessEqual({k: v for k, v in apps.items() if not k.endswith(".default_tools_enabled")}.items(),
                             {f"{gmail}.tools.read_email.enabled": True, f"{gmail}.tools.search_emails.enabled": True}.items())
        self.assertIn("There is no compact tool here", start["instructions_end"])
        # recall answered from today's search; the shell approval declined
        replies = {c["reply"]["id"]: c["reply"] for c in log if "reply" in c}
        self.assertIn("(passages for invoice)", replies[900]["result"]["contentItems"][0]["text"])
        self.assertIn("Worker w1 started", replies[901]["result"]["contentItems"][0]["text"])
        self.assertEqual(replies[902]["result"], {"decision": "decline"})
        # the worker: an app-server of its own in the team's folder, with its effort and the worker's instructions
        wk = next(c["argv"] for c in log if 'apps._default.default_tools_approval_mode="approve"' in c.get("argv", []))   # allowed apps act unasked
        for o in ("apps._default.enabled=false", "features.computer_use=false", "features.browser_use=false"):
            self.assertIn(o, wk)                                                  # the lock-down on every worker's command line
        th = next(c for c in log if "worker_thread" in c)
        self.assertEqual((th["cwd"], th["worker_thread"]["sandbox"]), (os.path.realpath(self.kb), "workspace-write"))
        self.assertIn("Keys and connections the person saved", th["rules"])
        self.assertEqual(next((c["worker_brief"], c["effort"]) for c in log if "worker_brief" in c),
                         ("Find who sent Ana's newest email; report it in a sentence.", "high"))
        self.assertEqual({c["home"] for c in log if "argv" in c}, {self.home})
        # its report reaches the room
        self.assertIn((None, "[automated] Worker w1 (newest email) completed: The newest email is from Ana."), room.pending)
        self.assertTrue(room.wake)
        tools = next(e for e in events if e["kind"] == "worker_tools")
        self.assertEqual(tools["tools"][0]["tool"], "gmail.search_emails")
        # Codex compacted itself: said once, at the top of the next turn
        self.assertEqual(sum(e["kind"] == "compact_boundary" for e in events), 1)
        self.assertTrue(nxt and nxt[0].startswith("[automated] Your session was summarised"))
        self.assertIn("10:01:00 Ana: thanks", nxt[0])

    def test_the_brain_reads_only_the_allowed_apps_read_tools(self):
        """The brain's own reads: of the apps the workers may use (Gmail here, not Wallet), only the tools the app marks
        read-only and not destructive, turned on by name in the thread's config; everything else of Gmail off."""
        g = "connector_2128aebfecb84f64a069897515042a44"
        os.makedirs(self.home, exist_ok=True)
        with open(os.path.join(self.home, "lotus-apps.json"), "w") as f:
            json.dump({"at": 1, "apps": [{"id": g, "name": "Gmail", "kind": "mail"}], "other": ["Wallet"]}, f)
        room, s, log, events, nxt = self.run_turn()
        cfg = next(c for c in log if "thread_start" in c)["thread_start"]["config"]
        self.assertEqual({k: v for k, v in cfg.items() if k.startswith("apps.")},
                         {f"apps.{g}.default_tools_enabled": False, f"apps.{g}.tools.search_emails.enabled": True,
                          f"apps.{g}.tools.read_email.enabled": True, "apps.asdk_app_wallet.default_tools_enabled": False})
        self.assertEqual(cfg["model_reasoning_effort"], codex_brain.EFFORT)

    def test_reads_fails_closed(self):
        self.assertEqual(codex_brain.reads({}, ["c1"]), {"apps.c1.default_tools_enabled": False})   # no tool list: no app tool
        self.assertEqual(codex_brain.reads({"x": {"title": "a.b", "annotations": {"readOnlyHint": True}, "_meta": {"connector_id": "c1"}},
                                            "y": {"title": "list", "annotations": {"readOnlyHint": "yes"}, "_meta": {"connector_id": "c1"}}},
                                           ["c1"]), {"apps.c1.default_tools_enabled": False})

    def worked(self, brief, then, **pick):
        """One delegated worker, with `then(session)` while it works: (what then returned, the fake's log, the room)."""
        open(self.log, "w").close()
        room = FakeRoom()
        s = codex_brain.CodexSession(os.path.join(self.d, "listener.jsonl"), room, None, os.path.join(self.d, "sid"))
        async def go():
            await s.worker_tool("delegate", {"description": "newest email", "brief": brief, "effort": "high", **pick})
            out = await then(s)
            await until(lambda: all(t.done() for t in s.workers.values()))
            return out
        out, log = asyncio.run(go()), calls(self.log)
        return out, log, [c["worker_brief"] for c in log if "worker_brief" in c], [t for _, t in room.pending]

    MORE = {"id": "w1", "message": "And the one before?"}

    async def more(self, s): return await s.worker_tool("message_worker", self.MORE)

    def test_a_follow_up_resumes_the_same_worker(self):
        async def then(s):
            await until(lambda: s.workers["w1"].done())
            return await self.more(s), await s.worker_tool("message_worker", {"id": "w9", "message": "?"})
        out, log, told, reports = self.worked("Who sent Ana's newest email?", then)
        self.assertEqual(out, ("Sent to worker w1. It reports back here.", "No worker w9 to follow up with: delegate a new one."))
        self.assertEqual(told, ["Who sent Ana's newest email?", "And the one before?"]); self.assertEqual(len(reports), 2)   # it reported twice
        first, again = [c["worker_thread"] for c in log if "worker_thread" in c]
        self.assertNotIn("threadId", first); self.assertEqual(again["threadId"], "x")   # its own thread
        for argv, th in zip([c["argv"] for c in log if "argv" in c], (first, again)):    # the same lock-down as a new worker, and as exec
            self.assertEqual(argv[0], "app-server")
            for o in codex_worker.LOCKDOWN + codex_worker.sandbox(): self.assertIn(o, argv)
            self.assertEqual((th["sandbox"], th["approvalPolicy"]), ("workspace-write", "never"))
            self.assertNotIn("cwd", th)   # it would trust the folder, and so run what its .codex/config.toml says
        self.assertEqual({c["effort"] for c in log if "effort" in c}, {"high"})

    def test_a_message_reaches_a_worker_while_it_works(self):
        async def mid(s): await until(lambda: s.live["w1"].steps); return await self.more(s)
        for then in (mid, self.more):   # mid-task, and right after delegate
            out, log, told, reports = self.worked("steps 3 then report", then)
            self.assertEqual(out, "Sent to worker w1, which is still working: it reads this at its next step.")
            self.assertEqual(told, ["steps 3 then report", "And the one before?"])
            self.assertEqual(reports, ["[automated] Worker w1 (newest email) completed: Did: And the one before?"])   # one run, one report

    def test_a_message_as_it_finishes_is_acted_on_once(self):
        ways = set()
        for delay in [x / 100 for x in range(14, 34, 2)]:
            with self.subTest(delay=delay):
                async def then(s): await until(lambda: s.live["w1"].steps); await asyncio.sleep(delay); return await self.more(s)
                out, log, told, reports = self.worked("steps 1 then report", then)
                self.assertEqual(told, ["steps 1 then report", "And the one before?"])
                self.assertEqual(len(reports), sum("argv" in c for c in log)); ways.add(len(reports))
        self.assertEqual(ways, {1, 2})   # the delays reached both sides of the end

    def test_a_message_taken_at_its_last_word_keeps_both_answers(self):
        async def then(s): await until(lambda: len(s.live["w1"].steps) == 2); return await self.more(s)
        out, log, told, reports = self.worked("last words", then)
        self.assertIn("at its next step", out)
        self.assertEqual(reports, ["[automated] Worker w1 (newest email) completed: The newest email is from Ana.\n\nDid: And the one before?"])

    def test_a_refused_steer_waits_for_the_report(self):
        async def then(s): await until(lambda: s.live["w1"].steps); return await self.more(s)
        out, log, told, reports = self.worked("deaf, steps 2", then)
        self.assertEqual(out, "Worker w1 is still working: it gets this as soon as it reports.")
        self.assertEqual((told, len(reports)), (["deaf, steps 2", "And the one before?"], 2))

    def test_its_helpers_and_its_questions_never_end_or_hold_it(self):
        async def then(s): pass
        out, log, told, reports = self.worked("helper, asks", then)
        self.assertEqual(reports, ["[automated] Worker w1 (newest email) completed: The newest email is from Ana."])
        a, b = [c["worker_reply"] for c in log if "worker_reply" in c]
        self.assertEqual(a["result"], {"decision": "decline"}); self.assertIn("error", b)

    def test_a_worker_whose_program_dies_is_reported(self):
        async def then(s): pass
        out, log, told, [report] = self.worked("die", then)
        self.assertIn("Worker w1 (newest email) failed", report)

    def test_a_message_as_its_program_dies_never_holds_it(self):
        """A steer that goes out once the stream has ended gets no answer: the worker's failure is still reported at once."""
        class Ended(codex_worker.Rpc):
            async def pump(self, on):
                await super().pump(on)
                self.late = asyncio.create_task(live.message("too late")); await asyncio.sleep(0)   # in the gap before run_live closes
        live = worker_live.Live("t")
        async def go():
            with mock.patch.object(codex_worker, "Rpc", Ended):
                return await asyncio.wait_for(codex_worker.run("die, steps 1", self.kb, h=self.home, live=live), 8)
        with mock.patch.object(codex_worker, "LOGS", self.d): r = asyncio.run(go())
        self.assertEqual(r["status"], "failed"); self.assertEqual(live.left(), ["too late"])

    def test_it_runs_low_with_the_keys_and_says_none_back(self):
        async def then(s): await until(lambda: s.live["w1"].steps); return await self.more(s)
        with mock.patch.object(codex_worker.keys, "load", lambda: {"home": {"fields": {"HOMESERVER_PASSWORD": "hunter2-canary"}}}):
            out, log, told, [report] = self.worked("steps 2", then)
        self.assertEqual([c["nice"] for c in log if "nice" in c], [19])                   # the voice wins the CPU
        self.assertIn("Did: And the one before? with «HOMESERVER_PASSWORD»", report)       # it had the key; nobody here sees it
        with open(os.path.join(self.d, "listener.jsonl")) as f: self.assertNotIn("hunter2", f.read())

    def test_how_a_worker_is_going_and_stopping_it(self):
        async def then(s):
            await until(lambda: len(s.live["w1"].steps) >= 4)
            return [await s.worker_tool("message_worker", {"id": "w1"}), await s.worker_tool("stop_worker", {"id": "w1"}), await self.more(s)]
        with mock.patch.object(codex_worker.keys, "load", lambda: {"home": {"fields": {"HOMESERVER_PASSWORD": "hunter2-canary"}}}):
            (how, stopped, after), log, told, reports = self.worked("steps 50", then)
        self.assertIn("it wrote: Step 0 with «HOMESERVER_PASSWORD».", how); self.assertIn("ran a command: sleep 0.2", how)
        self.assertEqual((stopped, after), ("Worker w1 stopped.", "No worker w1 to follow up with: delegate a new one."))
        self.assertEqual((told, reports), (["steps 50"], []))

    def test_the_brain_picks_the_worker_model(self):
        """Sol (the account's default) unless the brain asks for Astra, and Astra only where model/list offers it; a
        follow-up runs on the model its worker started on."""
        async def then(s): await until(lambda: s.workers["w1"].done()); return await self.more(s)
        def threads(**pick):
            log = self.worked("Who sent Ana's newest email?", then, **pick)[1]
            return [(c["worker_thread"].get("model"), e) for c, e in zip([c for c in log if "worker_thread" in c], [c["effort"] for c in log if "effort" in c])]
        with mock.patch.object(codex_brain, "OFFERED", {"gpt-plus", "gpt-6.2-astra"}):
            self.assertEqual(threads(), [(None, "high")] * 2)
            self.assertEqual(threads(model="sol"), [(None, "high")] * 2)
            self.assertEqual(threads(model="astra"), [("gpt-6.2-astra", "high")] * 2)
        with mock.patch.object(codex_brain, "OFFERED", {"gpt-plus"}):
            self.assertEqual(threads(model="astra"), [(None, "high")] * 2)   # not on this account: the default

    def test_worker_choice(self):
        astra = {"gpt-6.2-astra"}
        with mock.patch.dict(os.environ, {"LOTUS_CODEX_WORKER_MODEL": ""}):
            self.assertEqual([codex_worker.choice(*a) for a in [("high",), ("high", "sol", astra), ("low", "astra", astra), (None, "astra", astra),
                                                                ("low", "astra"), ("max", "gpt-9", astra), ("high", ["astra"], astra), ("high", {}, astra)]],
                             ["high", "high", "astra low", "astra medium", "low", "medium", "high", "high"])
            self.assertEqual([codex_worker.chosen(p) for p in ("astra low", "high", None, "gpt-9 high")],
                             [("low", "gpt-6.2-astra"), ("high", ""), ("medium", ""), ("high", "")])
        with mock.patch.dict(os.environ, {"LOTUS_CODEX_WORKER_MODEL": "gpt-6.2-sol"}):   # a pinned model wins
            self.assertEqual(codex_worker.choice("high", "astra", astra), "high")
            self.assertEqual(codex_worker.chosen("high"), ("high", "gpt-6.2-sol"))

    def test_pick(self):
        sol = {"id": "gpt-6.2-sol", "model": "gpt-6.2-sol", "isDefault": True, "serviceTiers": [{"id": "priority"}, {"id": "ultrafast"}]}
        self.assertEqual(codex_brain.pick([sol], "gpt-6.2-sol", "ultrafast"), ("gpt-6.2-sol", "ultrafast"))
        self.assertEqual(codex_brain.pick([{**sol, "serviceTiers": []}], "gpt-6.2-sol", "ultrafast"), ("gpt-6.2-sol", None))
        self.assertEqual(codex_brain.pick([], "gpt-6.2-sol", "ultrafast"), ("gpt-6.2-sol", "ultrafast"))


class Allowlist(unittest.TestCase):
    def app(self, name, i="asdk_app_1", acc=True): return {"id": i, "name": name, "isAccessible": acc}

    def test_exact_names_and_first_party_ids(self):
        g = codex_worker.group_of
        self.assertEqual(g(self.app("Gmail", "connector_2128aebfecb84f64a069897515042a44")), "mail")
        self.assertEqual(g(self.app("Slack")), "chat")
        self.assertEqual(g(self.app("HubSpot")), "crm")
        for bad in ("Acme HubSpot", "Acmepay", "Coinbase", "ChatGPT Wallet", "Gmail Pay", "Acme Factory"):
            self.assertIsNone(g(self.app(bad)), bad)
        self.assertIsNone(g(self.app("ChatGPT Space", "connector_openai_pages")))

    def test_env_adds_and_removes(self):
        with mock.patch.dict(os.environ, {"LOTUS_CODEX_APPS": "Figma", "LOTUS_CODEX_APPS_DENY": "slack"}):
            self.assertEqual(codex_worker.group_of(self.app("Figma")), "extra")
            self.assertIsNone(codex_worker.group_of(self.app("Slack")))

    def test_config_denies_by_default(self):
        apps = [self.app("Gmail", "connector_2128aebfecb84f64a069897515042a44"), self.app("Wallet", "asdk_app_w"),
                self.app("Slack", "asdk_app_s", acc=False)]
        ids = [a["id"] for a, _ in codex_worker.allowed(apps)]
        self.assertEqual(ids, ["connector_2128aebfecb84f64a069897515042a44"])   # not connected: not allowed either
        c = codex_worker.config(ids)
        self.assertIn("[apps._default]\nenabled = false", c)
        self.assertIn('[apps."connector_2128aebfecb84f64a069897515042a44"]\nenabled = true', c)
        self.assertNotIn("asdk_app_w", c)
        for f in ("plugins", "browser_use", "computer_use"): self.assertIn(f"{f} = false", c)

    def test_configure_through_the_app_server(self):
        d = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"LOTUS_CODEX_BIN": fake_codex(d), "FAKE_CODEX_LOG": os.path.join(d, "log")}):
            ok = codex_worker.configure(h=os.path.join(d, "home"))
            self.assertEqual([a["name"] for a, _ in ok], ["Slack", "Gmail"])   # Slack came as a plugin
            seen = codex_worker.configured(os.path.join(d, "home"))
            with open(os.path.join(d, "home", "config.toml")) as f: c = f.read()
            self.assertIn('[apps."asdk_app_slack"]\nenabled = true', c); self.assertIn("\nplugins = false", c)   # workers: the app, not plugins
            self.assertEqual(seen["other"], ["Wallet"])
            self.assertEqual(codex_worker.login_status(os.path.join(d, "home")), (True, "Logged in using ChatGPT"))
        # one page was enough: it had an app that isn't connected
        self.assertEqual(sum(1 for c in calls(os.path.join(d, "log")) if c.get("argv") == LISTING), 1)

    def test_plugins_that_dont_load_lose_no_app(self):
        """A slow machine: the listing without Slack doesn't take Slack from the workers."""
        d = tempfile.mkdtemp(); h = os.path.join(d, "home")
        slack = {"id": "asdk_app_slack", "name": "Slack", "isAccessible": True}
        with mock.patch.dict(os.environ, {"LOTUS_CODEX_BIN": fake_codex(d), "FAKE_CODEX_LOG": os.path.join(d, "log"), "FAKE_NO_PLUGINS": "1"}), \
             mock.patch.object(codex_worker, "PLUGINS_S", 0):
            self.assertEqual([a["name"] for a, _ in codex_worker.configure(h=h)], ["Gmail"])   # never had it
            codex_worker.configure([slack], h=h)
            self.assertEqual([a["name"] for a, _ in codex_worker.configure(h=h)], ["Slack", "Gmail"])
            with mock.patch.dict(os.environ, {"FAKE_NO_PLUGINS": "error"}):   # nor does a list of plugins that couldn't be fetched
                self.assertEqual([a["name"] for a, _ in codex_worker.configure(h=h)], ["Slack", "Gmail"])

    def test_a_worker_before_the_apps_are_listed_gets_none(self):
        d = tempfile.mkdtemp(); h = os.path.join(d, "home")
        with mock.patch.dict(os.environ, {"LOTUS_CODEX_BIN": fake_codex(d), "FAKE_CODEX_LOG": os.path.join(d, "log")}):
            r = asyncio.run(codex_worker.run("read my mail", d, h=h))
        self.assertEqual(r["status"], "completed")
        a = next(c["argv"] for c in calls(os.path.join(d, "log")) if c["argv"][0] == "exec")   # a call's or a teammate's: nobody messages it
        self.assertEqual((a[a.index("-C") + 1], a[-1]), (d, "read my mail"))
        for o in codex_worker.LOCKDOWN + codex_worker.sandbox() + ['model_reasoning_effort="medium"', 'approval_policy="never"']: self.assertIn(o, a)
        self.assertTrue(any(x.startswith("developer_instructions=") for x in a))
        with open(os.path.join(h, "config.toml")) as f: c = f.read()
        self.assertIn("[apps._default]\nenabled = false", c); self.assertNotIn('enabled = true', c)   # deny-all, not Codex's all-on

    def test_digest(self):
        ok = [json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Done."}}), json.dumps({"type": "turn.completed"})]
        self.assertEqual(codex_worker.digest(ok)[:2], ("completed", "Done."))
        bad = [json.dumps({"type": "turn.failed", "error": {"message": "usage limit reached"}})]
        self.assertEqual(codex_worker.digest(bad)[:2], ("failed", "usage limit reached"))


@unittest.skipUnless(os.environ.get("LOTUS_LIVE_CODEX"), "acts on a real ChatGPT account: set LOTUS_LIVE_CODEX=1")
class Live(unittest.TestCase):
    def test_a_worker_reads_gmail(self):
        codex_worker.configure()
        for live in (None, worker_live.Live("newest email")):   # a call's or a teammate's (codex exec), and the room's (its own app-server)
            with self.subTest("room" if live else "exec"):
                r = asyncio.run(codex_worker.run("Search my Gmail inbox for the newest email and say only who it is from. Read only: "
                                                 "never send, draft, label or change anything.", tempfile.mkdtemp(), effort="low", live=live))
                print("\n   live worker:", r["summary"], r["tools"], live and live.status())
                self.assertEqual(r["status"], "completed")
                self.assertTrue(any(t["tool"].startswith("gmail.") and t["status"] == "completed" for t in r["tools"]))


if __name__ == "__main__":
    unittest.main()
