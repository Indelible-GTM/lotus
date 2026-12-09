"""signin.py: the website signs the person in to Claude and ChatGPT on their own Lotus machine, through jobs the
machine takes from Lotus ID, and starts a command-line tool's own sign-in there. Fake `claude`, `codex` and `gh`
programs play the sign-ins (no network).

    .venv/bin/python -m unittest tests.test_signin
"""
import _env  # noqa: F401
import asyncio, json, os, shutil, sys, tempfile, threading, time, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from aiohttp.test_utils import TestClient, TestServer
import claude_worker, keys, screen, signin, wizard

CLAUDE = r'''#!PYTHON
import json, os, sys
home = os.environ.get("CLAUDE_CONFIG_DIR", "")
mark = os.path.join(home, "signed-in")
with open(os.environ["FAKE_LOG"], "a") as f: f.write(json.dumps({"argv": sys.argv[1:], "browser": os.environ.get("BROWSER"),
                                                                 "token": "CLAUDE_CODE_OAUTH_TOKEN" in os.environ}) + "\n")
a = sys.argv[1:]
if a[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": os.path.exists(mark), "authMethod": "claude.ai", "email": "ana@example.com", "orgName": "Acme"})); sys.exit(0)
if a[:2] == ["mcp", "list"]:
    if os.path.exists(os.environ.get("FAKE_APPS", "")): print(open(os.environ["FAKE_APPS"]).read()); sys.exit(0)
    print("claude.ai Gmail: https://gmailmcp.googleapis.com/mcp/v1 - ✔ Connected")
    print("claude.ai Stripe: https://mcp.stripe.com - ✔ Connected"); sys.exit(0)
if a[:3] == ["auth", "login", "--claudeai"]:
    sys.stdout.write("Opening browser...\r\n\x1b[1mBrowser didn't open? Use the url below to sign in:\x1b[0m\r\n\r\n"
                     "https://claude.ai/oauth/authorize?code=true&client_id=abc&state=xyz\r\n\r\nPaste code here if prompted > ")
    sys.stdout.flush()
    code = sys.stdin.readline().strip()
    if code == "good-code#state-1234":
        open(mark, "w").close(); print("\r\nLogin successful."); sys.exit(0)
    print("\r\nOAuth error: Invalid code. Try again"); sys.stdout.flush()
    code = sys.stdin.readline().strip()
    sys.exit(1)
sys.exit(2)
'''
CODEX = r'''#!PYTHON
import os, sys, time
a = sys.argv[1:]
if a[:2] == ["login", "status"]:
    ok = os.path.exists(os.path.join(os.environ["CODEX_HOME"], "auth.json"))
    print("Logged in using ChatGPT" if ok else "Not logged in"); sys.exit(0 if ok else 1)
if a[:2] == ["login", "--device-auth"]:
    print("Follow these steps to sign in with ChatGPT using device code authorization:\n\n1. Open this link in your browser\n"
          "   \x1b[94mhttps://auth.openai.com/codex/device\x1b[0m\n\n2. Enter this one-time code \x1b[90m(expires in 15 minutes)\x1b[0m\n"
          "   \x1b[94mAB12-CD34Z\x1b[0m\n", flush=True)
    time.sleep(0.5)
    open(os.path.join(os.environ["CODEX_HOME"], "auth.json"), "w").close(); sys.exit(0)
if a[:1] == ["app-server"]: sys.exit(1)
sys.exit(2)
'''

# GitHub's program in a device sign-in: its code and link, then it waits for the person (a file here) and writes its
# own sign-in file. Like gh, it refuses to sign in while GH_TOKEN or GITHUB_TOKEN has a value. FAKE_SAY: it fails at
# once instead, saying that.
GH = r'''#!PYTHON
import json, os, sys, time
with open(os.environ["FAKE_LOG"], "a") as f: f.write(json.dumps({"argv": sys.argv[1:], "prompt": os.environ.get("GH_PROMPT_DISABLED"),
                                                                 "browser": os.environ.get("BROWSER")}) + "\n")
if os.environ.get("FAKE_SAY"): print(os.environ["FAKE_SAY"], flush=True); sys.exit(1)
if os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"):
    print("The value of the GITHUB_TOKEN environment variable is being used for authentication.", flush=True); sys.exit(1)
print("! First copy your one-time code: WXYZ-1234", flush=True)
print("Open https://example.test/login/device in your browser.", flush=True)
home = os.environ["HOME"]
for _ in range(600):
    if os.path.exists(os.path.join(home, "approved")):
        os.makedirs(os.path.join(home, ".config", "gh"), exist_ok=True)
        with open(os.path.join(home, ".config", "gh", "hosts.yml"), "w") as f: f.write("token: made-up\n")
        sys.exit(0)
    time.sleep(0.05)
sys.exit(3)
'''
# commands/lotus, with this test's folders: the real one runs screen.py against the repo's own data/
LOTUS = r'''#!PYTHON
import sys
sys.path.insert(0, @ROOT@)
import keys, screen
keys.FILE, keys.SHARED_FILE, screen.DIR = @KEYS@, @SHARED@, @SCREEN@
sys.exit(screen.main(sys.argv[1:]))
'''


def prog(d, name, text):
    p = os.path.join(d, name)
    with open(p, "w") as f: f.write(text.replace("#!PYTHON", "#!" + sys.executable))
    os.chmod(p, 0o755)
    return p


class Flow(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.log = os.path.join(self.d, "log")
        env = {"LOTUS_CLAUDE_BIN": prog(self.d, "claude", CLAUDE), "LOTUS_CODEX_BIN": prog(self.d, "codex", CODEX),
               "LOTUS_CLAUDE_HOME": os.path.join(self.d, "claude-home"), "LOTUS_CODEX_HOME": os.path.join(self.d, "codex-home"),
               "FAKE_LOG": self.log, "CLAUDE_CODE_OAUTH_TOKEN": "someone-elses", "LOTUS_RESTART_CMD": ""}
        os.makedirs(os.path.join(self.d, "logs"))
        self.p = [mock.patch.dict(os.environ, env), mock.patch.object(wizard, "ENV", os.path.join(self.d, "lotus.env")),
                  mock.patch.object(signin, "HERE", self.d), mock.patch.object(signin, "CLAUDE", signin.ClaudeLogin()),
                  mock.patch.object(signin, "CODEX", signin.CodexLogin())]
        # signin's own state is module-wide: each test gets a free listing lock and no restart left waiting by another
        self.p += [mock.patch.object(signin, "LISTING", threading.Lock()), mock.patch.object(signin, "restart_at", 0.0),
                   mock.patch.object(signin, "QUEUED", [])]
        for p in self.p: p.start()
        self.addCleanup(lambda: [p.stop() for p in self.p])
        self.addCleanup(setattr, signin, "restart_at", 0.0)   # a waiting restart thread sees this and ends

    def test_claude_sign_in(self):
        start = signin.handle({"kind": "claude-start"})
        bad = signin.handle({"kind": "claude-code", "code": "short"})
        ok = signin.handle({"kind": "claude-code", "code": "good-code#state-1234"})
        st = signin.handle({"kind": "status"})
        self.assertTrue(start["ok"]); self.assertTrue(start["url"].startswith("https://claude.ai/oauth/authorize?"))
        self.assertFalse(bad["ok"]); self.assertIn("doesn't look like the code", bad["error"])
        self.assertTrue(ok["ok"]); self.assertEqual((ok["email"], ok["org"]), ("ana@example.com", "Acme"))   # which organization
        self.assertEqual([a["name"] for a in ok["connectors"]["claude"]["apps"]], ["Gmail"])          # Stripe isn't a worker's
        self.assertIn("calendar", [m["kind"] for m in ok["connectors"]["claude"]["missing"]])
        self.assertEqual(ok["connectors"]["claude"]["settings"], "https://claude.ai/settings/connectors")
        self.assertTrue(st["claude"]["signed_in"]); self.assertEqual((st["using"], st["claude"]["org"]), ("claude", "Acme"))   # which one Lotus thinks with
        with open(self.log) as f: login = next(json.loads(l) for l in f if '"login"' in l)
        self.assertEqual(login["browser"], "/usr/bin/false"); self.assertFalse(login["token"])        # their own sign-in only
        self.assertEqual(wizard.read_env().get("LOTUS_SIGN_IN"), "claude")
        with open(self.log) as f: order = [json.loads(l)["argv"][:2] for l in f]
        self.assertLess(order.index(["auth", "login"]), order.index(["mcp", "list"]))
        with open(os.path.join(self.d, "logs", "awake-until")) as f: self.assertGreater(int(f.read()), time.time() + 600)

    def test_apps_connected_in_claude_itself_are_noticed(self):
        """Dec 4: Gmail and Calendar connected in the Claude app, not through Lotus's link. "Your tools" lists them
        again once the listing is old, and Lotus restarts so its brain may use them; a listing that finds none of the
        account's apps (signed out, the wrong Claude home) never replaces a good one."""
        signin.handle({"kind": "claude-start"}); signin.handle({"kind": "claude-code", "code": "good-code#state-1234"})
        def age():   # the listing, made STALE_S ago
            rec = claude_worker.configured(); rec["at"] -= signin.STALE_S + 1
            with open(claude_worker.record(), "w") as f: json.dump(rec, f)
        apps = os.path.join(self.d, "apps")
        os.environ["FAKE_APPS"] = apps
        with open(apps, "w") as f: f.write("claude.ai Gmail: https://gmailmcp.googleapis.com/mcp/v1 - ✔ Connected\n"
                                           "claude.ai Google Calendar: https://calendarmcp.googleapis.com/mcp/v1 - ✔ Connected")
        def settled():   # the listing runs in the background; the page asks again until it's in
            for _ in range(200):
                t = signin.handle({"kind": "tools", "again": "1"})
                if not t["refreshing"]: return t
                time.sleep(0.02)
        with mock.patch.object(signin, "restart_when_idle") as restart:
            fresh = signin.handle({"kind": "tools"})                                     # just listed: not asked again
            self.assertEqual([a["name"] for a in fresh["tools"]["claude"]["on"]], ["Gmail"]); restart.assert_not_called()
            self.assertFalse(fresh["refreshing"])
            age(); t0 = time.time(); t = signin.handle({"kind": "tools"})
            self.assertLess(time.time() - t0, 1)                                         # answered at once, from the last look
            self.assertEqual([a["name"] for a in t["tools"]["claude"]["on"]], ["Gmail"]); self.assertTrue(t["refreshing"])
            t = settled()
            self.assertEqual({a["name"] for a in t["tools"]["claude"]["on"]}, {"Gmail", "Google Calendar"})
            restart.assert_called_once()                                                 # the brain's allowed tools follow
            with open(apps, "w") as f: f.write("")                                        # a listing gone wrong
            age(); signin.handle({"kind": "tools"}); t = settled()
            self.assertEqual({a["name"] for a in t["tools"]["claude"]["on"]}, {"Gmail", "Google Calendar"})   # kept
            restart.assert_called_once()

    def test_a_restart_waits_until_lotus_is_idle(self):
        """Never in the middle of a conversation, a call or a task (machine/idle.py), and only one waits at a time."""
        with mock.patch.object(signin, "restart") as restart, mock.patch.object(signin, "IDLE_CHECK_S", 0.01), \
             mock.patch.object(signin, "SETTLE_S", 0.05), \
             mock.patch.object(signin.idle, "idle", side_effect=[False, False, False, True]) as idle:
            signin.restart_when_idle(); signin.restart_when_idle()   # the second finds one already waiting
            for _ in range(300):
                if restart.called: break
                time.sleep(0.01)
        restart.assert_called_once(); self.assertEqual(idle.call_count, 4)
        self.assertEqual(signin.restart_at, 0)
        with mock.patch.object(signin, "IDLE_CHECK_S", 0.01), mock.patch.object(signin, "SETTLE_S", 0.05), \
             mock.patch.object(signin.idle, "idle", return_value=True):
            signin.restart_when_idle(); signin.restart()                                  # a sign-in restarts meanwhile
            with mock.patch.object(signin, "restart") as later: time.sleep(0.2)
        later.assert_not_called()                                                         # covered: not twice

    def test_a_storm_of_switches_lists_one_at_a_time_and_restarts_once(self):
        """Dec 4: twenty switches in a few seconds ran several `claude mcp list` at once and froze the machine."""
        signin.handle({"kind": "claude-start"}); signin.handle({"kind": "claude-code", "code": "good-code#state-1234"})
        real, now, most = claude_worker.list_connectors, [0], [0]
        def slow(*a, **k):
            now[0] += 1; most[0] = max(most[0], now[0]); time.sleep(0.05)
            try: return real(*a, **k)
            finally: now[0] -= 1
        apps = os.path.join(self.d, "apps"); os.environ["FAKE_APPS"] = apps   # Figma connected: switching it changes what's allowed
        with open(apps, "w") as f: f.write("claude.ai Gmail: https://gmailmcp.googleapis.com/mcp/v1 - ✔ Connected\n"
                                           "claude.ai Figma: https://mcp.figma.com/mcp - ✔ Connected")
        with mock.patch.object(signin, "restart_when_idle"): signin.list_apps("claude")
        jobs = [{"kind": "tools-set", "app": "Figma", "on": "true" if i % 2 else "false"} for i in range(20)] + \
               [{"kind": "tools", "refresh": "1"}] * 5   # back from connecting an app: each asks for a listing
        with mock.patch.object(claude_worker, "list_connectors", slow), mock.patch.object(signin, "restart") as restart, \
             mock.patch.object(signin, "SETTLE_S", 1000), mock.patch.object(signin, "IDLE_CHECK_S", 0.01), \
             mock.patch.object(signin.idle, "idle", return_value=True):
            out = []
            ts = [threading.Thread(target=lambda j=j: out.append(signin.handle(j))) for j in jobs]
            for t in ts: t.start()
            for t in ts: t.join()
            restart.assert_not_called(); self.assertGreater(signin.restart_at, 0)          # still settling: one waits
            with signin.RESTART: signin.restart_at = time.time()                            # settled now
            for _ in range(300):
                if restart.called: break
                time.sleep(0.01)
            time.sleep(0.05)
        self.assertTrue(all(o["ok"] for o in out), [o for o in out if not o["ok"]][:1])
        self.assertEqual(most[0], 1)                                                     # never two listings at once
        restart.assert_called_once()                                                     # twenty changes, one restart

    def test_a_wrong_code_is_refused(self):
        signin.handle({"kind": "claude-start"})
        out = signin.handle({"kind": "claude-code", "code": "wrong-code#state-1234"})
        self.assertFalse(out["ok"]); self.assertIn("didn't accept", out["error"])
        signin.CLAUDE.p.kill(); signin.CLAUDE.p.wait()                                   # it gave up after that code
        out = signin.handle({"kind": "claude-code", "code": "good-code#state-1234"})
        self.assertFalse(out["ok"]); self.assertIn("start again", out["error"])
        self.assertFalse(signin.handle({"kind": "nope"})["ok"])

    def test_codex_device_sign_in(self):
        steps = []
        real_switch, real_list = signin.switch, signin.list_apps
        def switch(how): steps.append(("switch", how, signin.CODEX.stage)); real_switch(how)
        def list_apps(how): steps.append(("list", how, signin.CODEX.stage)); real_list(how)
        with mock.patch.object(signin, "switch", switch), mock.patch.object(signin, "list_apps", list_apps):
            start = signin.handle({"kind": "codex-start"})
            self.assertEqual(start, {"ok": True, "url": "https://auth.openai.com/codex/device", "code": "AB12-CD34Z"})
            first = signin.handle({"kind": "status"})
            for _ in range(50):
                st = signin.handle({"kind": "status"})
                if st["codex"]["signed_in"] and st["codex"]["stage"] == "done": break
                time.sleep(0.1)
            for _ in range(50):
                if len(steps) == 2: break
                time.sleep(0.05)
        self.assertEqual(first, {"ok": True, "codex": {"signed_in": False, "waiting": True, "stage": "waiting"}})   # cheap, no CLI
        self.assertTrue(st["codex"]["signed_in"])
        # Lotus switched over while the page said "finishing", and only then were the apps listed
        self.assertEqual(steps, [("switch", "codex", "finishing"), ("list", "codex", "done")])
        self.assertEqual(wizard.read_env().get("LOTUS_BRAIN"), "codex")

    def test_a_sign_in_rechecks_health_at_once(self):
        """On a hosted Lotus, cloud/health.py is run before the restart: an old "needs renewing" mustn't outlive it."""
        os.makedirs(os.path.join(self.d, "cloud"))
        with open(os.path.join(self.d, "cloud", "health.py"), "w") as f:
            f.write("import os\nopen(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ran'), 'w').close()\n")
        signin.switch("claude")
        self.assertTrue(os.path.exists(os.path.join(self.d, "cloud", "ran")))

    def test_a_second_visit_doesnt_list_again(self):
        gate, calls = threading.Event(), []
        def slow(how, only_stale, first=False): calls.append(how); gate.wait(2)
        with mock.patch.object(signin, "list_apps", slow):
            signin.in_background("claude", False); signin.in_background("claude", False)
            self.assertTrue(signin.refreshing()); gate.set()
            for _ in range(100):
                if not signin.refreshing(): break
                time.sleep(0.01)
        self.assertEqual(calls, ["claude"])

    def test_a_new_chatgpt_sign_in_is_still_looking_not_empty(self):
        """Never listed: the page hears "still looking", not "no apps" (Dec 8: it said none on an account with several).
        While the brain lists (its marker) nothing more starts; with nobody listing, the page's visit starts one."""
        h, seen, calls = os.path.join(self.d, "codex-home"), [None], []
        def configure(force=False):
            calls.append(force); time.sleep(0.1)
            seen[0] = {"at": time.time(), "apps": [{"id": "connector_gmail", "name": "Gmail", "kind": "mail"}], "connected": []}
        with mock.patch.dict(os.environ, {"LOTUS_CODEX_HOME": h}), mock.patch.object(signin, "using", lambda: "codex"), \
             mock.patch.object(signin, "able", lambda: "codex"), mock.patch.object(signin.codex_worker, "configured", lambda *a: seen[0]), \
             mock.patch.object(signin.codex_worker, "configure", configure), mock.patch.object(signin, "restart_when_idle"):
            with signin.codex_worker._listing(h):                                        # the brain's first listing
                t = signin.handle({"kind": "tools"})
                self.assertTrue(t["refreshing"]); self.assertNotIn("chatgpt", t["tools"]); self.assertEqual(calls, [])
            t = signin.handle({"kind": "tools"})                                         # it failed: this visit lists
            self.assertTrue(t["refreshing"])
            for _ in range(200):
                if not signin.refreshing(): break
                time.sleep(0.01)
            t = signin.handle({"kind": "tools", "again": "1"})
            self.assertEqual(calls, [False]); self.assertFalse(t["refreshing"])
            self.assertEqual([a["name"] for a in t["tools"]["chatgpt"]["on"]], ["Gmail"])

    def test_nobody_signed_in_lists_nothing(self):
        """A new hosted Lotus is set to claude before anyone signs in: the page's visit doesn't list Claude's apps then."""
        with mock.patch.object(signin, "using", lambda: "claude"), mock.patch.object(signin, "able", lambda: None), \
             mock.patch.object(signin.claude_worker, "configured", lambda *a: None), \
             mock.patch.object(signin.claude_worker, "configure") as configure:
            signin.handle({"kind": "tools"})
            for _ in range(200):
                if not signin.refreshing(): break
                time.sleep(0.01)
            configure.assert_not_called()

    def test_a_listing_cut_short_doesnt_block_the_next(self):
        """A marker a restart left behind: a dead pid, an earlier boot, too old, or not a pid at all."""
        h = os.path.join(self.d, "codex-home"); os.makedirs(h)
        mark = lambda pid, boot=signin.codex_worker._boot(): open(os.path.join(h, f"lotus-apps.listing.{pid}"), "w").write(boot)
        mark(999999999); mark(1); mark("x"); mark(os.getpid(), "an-earlier-boot")
        self.assertFalse(signin.codex_worker.listing(h)); self.assertEqual(os.listdir(h), [])
        mark(os.getpid()); old = time.time() - signin.codex_worker.LISTING_MAX_S - 1
        os.utime(os.path.join(h, f"lotus-apps.listing.{os.getpid()}"), (old, old))
        self.assertFalse(signin.codex_worker.listing(h))
        mark(os.getpid()); self.assertTrue(signin.codex_worker.listing(h))           # this process, listing now

    def test_a_failed_first_chatgpt_listing_is_made_again(self):
        """The brain's first listing failed: coming back from ChatGPT lists here, and Lotus restarts to use the apps. Not while
        another process is listing (the brain's marker), and a dead process's marker doesn't count."""
        h, seen, calls = os.path.join(self.d, "codex-home"), [None], []
        def configure(force=False): calls.append(force); seen[0] = {"at": time.time(), "apps": [{"id": "connector_gmail", "name": "Gmail", "kind": "mail"}]}
        with mock.patch.dict(os.environ, {"LOTUS_CODEX_HOME": h}), mock.patch.object(signin, "using", lambda: "codex"), \
             mock.patch.object(signin, "able", lambda: "codex"), mock.patch.object(signin.codex_worker, "configured", lambda *a: seen[0]), \
             mock.patch.object(signin.codex_worker, "configure", configure), mock.patch.object(signin, "restart_when_idle") as restart:
            with signin.codex_worker._listing(h):                                       # the brain is listing
                self.assertTrue(signin.codex_worker.listing()); signin.list_apps("codex")
            self.assertEqual((calls, seen[0]), ([], None)); restart.assert_not_called()
            open(os.path.join(h, "lotus-apps.listing.999999999"), "w").close()        # a process that died mid-listing
            self.assertFalse(signin.codex_worker.listing())
            signin.handle({"kind": "tools", "refresh": "1"})
            for _ in range(200):
                if not signin.refreshing(): break
                time.sleep(0.01)
            self.assertEqual(calls, [False]); restart.assert_called_once()
            self.assertEqual(signin.handle({"kind": "tools", "again": "1"})["refreshing"], False)

    def test_with_both_sign_ins_both_stale_listings_are_made(self):
        """At a start, ChatGPT's waits for Claude's; it isn't skipped (Dec 7: Slack never came)."""
        listed, seen = [], {"at": 0, "apps": []}
        def claude(): time.sleep(0.3); listed.append("claude")
        with mock.patch.object(signin.claude_worker, "configured", lambda: seen), mock.patch.object(signin.codex_worker, "configured", lambda: seen), \
             mock.patch.object(signin.claude_worker, "configure", claude), \
             mock.patch.object(signin.codex_worker, "configure", lambda force=False: listed.append("codex")):
            signin.list_stale()
            for _ in range(200):
                if not signin.refreshing(): break
                time.sleep(0.01)
        self.assertEqual(listed, ["claude", "codex"])

    def test_status_never_waits_long(self):
        """A listing hogging the machine can slow `claude auth status`: the page gets the last answer instead."""
        signin.handle({"kind": "status"})                                                # a first answer to fall back on
        def slow(h=None): time.sleep(1); return {"signed_in": False}
        with mock.patch.object(signin, "CHECK_S", 0.1), mock.patch.object(signin.claude_worker, "status", slow):
            t0 = time.time(); st = signin.handle({"kind": "status"})
        self.assertLess(time.time() - t0, 0.5)
        self.assertEqual(st["claude"]["signed_in"], signin.LAST["claude"]["signed_in"])

    def test_an_unapproved_code_says_so(self):
        signin.CODEX.stage = "failed"
        self.assertEqual(signin.handle({"kind": "status"})["codex"]["stage"], "failed")

    def test_the_long_poll(self):
        """run(): a job from Lotus ID, done here, its answer posted back with the machine's token."""
        from aiohttp import web
        answers, served = [], []
        async def jobs(r):
            served.append(r.headers.get("Authorization"))
            return web.json_response({"jobs": [{"id": "j1", "kind": "status"}] if len(served) == 1 else []})
        async def answer(r): answers.append((r.match_info["id"], await r.json())); return web.json_response({"ok": True})
        async def go():
            app = web.Application(); app.add_routes([web.get("/device/jobs", jobs), web.post("/device/jobs/{id}", answer)])
            async with TestServer(app) as srv:
                await asyncio.to_thread(signin.run, str(srv.make_url("")), "lotus_dev_t", True)
                for _ in range(100):
                    if answers: break
                    await asyncio.sleep(0.05)
        asyncio.run(go())
        self.assertEqual(served, ["Bearer lotus_dev_t"])
        self.assertEqual(answers[0][0], "j1"); self.assertTrue(answers[0][1]["ok"]); self.assertIn("claude", answers[0][1])


class ToolSignIn(unittest.TestCase):
    """tool-signin: a cli tile's own sign-in (tool_catalog.py) started on this machine with `lotus signin`, its link and
    code answered to the page; a fake `gh` plays GitHub's."""
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        self.home, self.bin, commands = (os.path.join(self.d, x) for x in ("home", "bin", "commands"))
        for x in (self.home, self.bin, commands, os.path.join(self.d, "logs")): os.makedirs(x)
        self.log, files = os.path.join(self.d, "gh.log"), {"KEYS": os.path.join(self.d, "keys.json"),
                                                            "SHARED": os.path.join(self.d, "shared.json"), "SCREEN": os.path.join(self.d, "screen")}
        prog(self.bin, "gh", GH)
        shim = LOTUS
        for k, v in {"ROOT": ROOT, **files}.items(): shim = shim.replace(f"@{k}@", repr(v))
        self.lotus = prog(commands, "lotus", shim)
        # never the real PATH: this Mac may have a real gh
        env = {"HOME": self.home, "PATH": self.bin + os.pathsep + "/usr/bin:/bin", "FAKE_LOG": self.log, "FAKE_SAY": ""}
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(signin, "HERE", self.d), mock.patch.object(keys, "COMMANDS", commands),
                  mock.patch.object(keys, "FILE", files["KEYS"]), mock.patch.object(keys, "SHARED_FILE", files["SHARED"]),
                  mock.patch.object(screen, "DIR", files["SCREEN"])):
            p.start(); self.addCleanup(p.stop)
        os.environ.pop("LOTUS_TOOLS_HOME", None)

    def ran(self):
        with open(self.log) as f: return [json.loads(l) for l in f]

    def test_a_sign_in_reaches_the_page_and_finishes_by_itself(self):
        keys.put("github", {"GITHUB_TOKEN": "made-up-value-9e0a"})                    # a saved token doesn't stop the sign-in
        out = signin.handle({"kind": "tool-signin", "tool": "github", "argv": ["sh", "-c", "echo not this"]})
        self.assertEqual(out, {"ok": True, "url": "https://example.test/login/device", "code": "WXYZ-1234"})
        again = signin.handle({"kind": "tool-signin", "tool": "github"})              # a second tap: the same card
        self.assertEqual(again, out)
        [run] = self.ran()                                                              # one login, from the catalog
        self.assertEqual(run, {"argv": ["auth", "login", "--web", "-h", "github.com", "-p", "https"], "prompt": "1",
                               "browser": self.lotus})
        with open(os.path.join(self.d, "logs", "awake-until")) as f: self.assertGreater(int(f.read()), time.time() + 600)
        open(os.path.join(self.home, "approved"), "w").close()                         # they approve on GitHub's page
        for _ in range(200):
            if signin.keys_view()["tools"]: break
            time.sleep(0.05)
        self.assertEqual([t["name"] for t in signin.keys_view()["tools"]], ["github"])  # what the page polls for
        self.assertEqual(screen.cards(), [])
        self.assertEqual(signin.handle({"kind": "tool-signin", "tool": "github"}), {"ok": True, "done": True})
        self.assertEqual(len(self.ran()), 1)

    def test_a_workers_own_gh_sign_in_counts(self):
        os.makedirs(os.path.join(screen.DIR, screen.TOOLS))
        with open(os.path.join(screen.DIR, screen.TOOLS, "gh.json"), "w") as f:   # `lotus signin -- gh auth login`, from a task
            json.dump({"tool": "gh", "at": time.time(), "home": self.home, "paths": []}, f)
        self.assertEqual(signin.handle({"kind": "tool-signin", "tool": "github"}), {"ok": True, "done": True})
        self.assertFalse(os.path.exists(self.log))                                     # no second login

    def test_only_a_cli_tile_and_only_a_program_that_is_there(self):
        for tool in ("gmail", "openai", "nope", ""):
            out = signin.handle({"kind": "tool-signin", "tool": tool})
            self.assertEqual(out, {"ok": False, "error": "Lotus doesn't sign in to that from here."})
        os.environ["PATH"] = os.path.join(self.d, "commands")                          # no gh on it
        self.assertEqual(signin.handle({"kind": "tool-signin", "tool": "github"}), {"ok": False, "error": "GitHub isn't on your Lotus yet."})
        self.assertFalse(os.path.exists(self.log))

    def test_a_sign_in_that_shows_no_link_says_why_without_a_key(self):
        keys.put("github", {"GITHUB_TOKEN": "made-up-value-5c1d"})
        os.environ["FAKE_SAY"] = "error: the token made-up-value-5c1d was refused"
        out = signin.handle({"kind": "tool-signin", "tool": "github"})
        self.assertFalse(out["ok"]); self.assertIn("without showing a sign-in link", out["error"])
        self.assertIn("«GITHUB_TOKEN» was refused", out["error"]); self.assertNotIn("made-up-value-5c1d", out["error"])
        self.assertLessEqual(len(out["error"]), 300)
        self.assertEqual(screen.cards(), [])


if __name__ == "__main__":
    unittest.main()
