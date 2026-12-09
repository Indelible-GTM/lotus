"""The person's own switch for their apps (tools.py; docs/managed.md, "Connecting tools"): the file both workers read,
apps that stay off whoever asks, the account page's jobs on the machine, and the voice tools that only the machine's
own person can use (use_app, connect_app, save_routine). No network, no model.

    .venv/bin/python -m unittest tests.test_tools
"""
import _env  # noqa: F401
import asyncio, json, os, sys, tempfile, time, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import claude_worker, codex_worker, listener, signin, tools, wizard

FIGMA = {"id": "asdk_app_figma", "name": "Figma", "isAccessible": True, "installUrl": "https://chatgpt.com/apps/figma/asdk_app_figma"}
GMAIL = {"id": "connector_2128aebfecb84f64a069897515042a44", "name": "Gmail", "isAccessible": True}
WALLET = {"id": "asdk_app_w", "name": "Coinbase", "isAccessible": True}
SPACE = {"id": "connector_openai_pages", "name": "ChatGPT Space", "isAccessible": True}
CLAUDE_GMAIL = {"name": "claude.ai Gmail", "url": "https://gmailmcp.googleapis.com/mcp/v1", "status": "connected"}
CLAUDE_ZAPIER = {"name": "claude.ai Zapier 1a2b3c4d", "url": "https://mcp.zapier.com", "status": "connected"}


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"LOTUS_APPS_ALLOWED": os.path.join(self.d, "data", "apps-allowed.json"),
                                                "LOTUS_CODEX_HOME": os.path.join(self.d, "codex"),
                                                "LOTUS_CLAUDE_HOME": os.path.join(self.d, "claude")})
        self.env.start()
        for k in ("LOTUS_CODEX_APPS", "LOTUS_CODEX_APPS_DENY", "LOTUS_CLAUDE_APPS", "LOTUS_CLAUDE_APPS_DENY"): os.environ.pop(k, None)

    def tearDown(self): self.env.stop()


class Switch(Base):
    def test_the_file_switches_an_app_on_for_both_workers(self):
        self.assertIsNone(codex_worker.group_of(FIGMA))                          # connected, but off until switched on
        self.assertEqual(tools.switch("figma", True), (True, "figma is on."))
        self.assertEqual(codex_worker.group_of(FIGMA), "extra")
        c = {"name": "claude.ai Notion", "url": "https://mcp.notion.com/mcp", "status": "connected"}
        self.assertEqual(claude_worker.kind_of(c), "notes")                       # Notion is one of Claude's notes apps anyway
        mine = {"name": "claude.ai Zapier", "url": "https://mcp.zapier.com", "status": "connected"}
        self.assertIsNone(claude_worker.kind_of(mine))
        tools.switch("Zapier", True)
        self.assertEqual(claude_worker.kind_of(mine), "extra")
        self.assertIsNone(claude_worker.kind_of({**mine, "status": "needs-auth"}))   # not connected: not used
        self.assertIsNone(claude_worker.kind_of({**mine, "name": "Zapier"}))         # a server on this machine, not their account's
        tools.switch("figma", False)
        self.assertIsNone(codex_worker.group_of(FIGMA))
        with open(tools.path()) as f: self.assertEqual(json.load(f)["on"], ["Zapier"])

    def test_stay_off_wins_over_everything(self):
        for name in ("Coinbase", "PayPal", "Chase Bank", "Robinhood", "Shopify", "Instacart", "Uber Eats", "Ticketmaster", "Stripe"):
            self.assertIsNotNone(tools.stay_off(name), name)
            self.assertFalse(tools.switch(name, True)[0], name)
        os.makedirs(os.path.dirname(tools.path()), exist_ok=True)
        with open(tools.path(), "w") as f: json.dump({"on": ["Coinbase", "Figma"]}, f)   # edited by hand
        self.assertEqual(tools.switched_on(), {"figma"})
        with mock.patch.dict(os.environ, {"LOTUS_CODEX_APPS": "Coinbase,ChatGPT Space", "LOTUS_CLAUDE_APPS": "Stripe"}):
            self.assertIsNone(codex_worker.group_of(WALLET)); self.assertIsNone(codex_worker.group_of(SPACE))
            self.assertIsNone(claude_worker.kind_of({"name": "claude.ai Stripe", "url": "https://mcp.stripe.com", "status": "connected"}))
        self.assertEqual(tools.stay_off("ChatGPT Space", "connector_openai_pages"), "builtin")

    def test_no_everyday_app_stays_off(self):
        for _, (_, names) in codex_worker.GROUPS.items():
            for n in names: self.assertIsNone(tools.stay_off(n), n)
        for n in ("Notion", "GitHub", "Figma", "Zapier", "Canva", "Miro", "Photoshop", "App Store Connect",
                  "Amazon Web Services", "Investor Relations", "Workshop Planner"):
            self.assertIsNone(tools.stay_off(n), n)
        for n in ("Square", "Cash App", "Klarna", "DraftKings", "Google Pay", "Allpay", "Bill.com", "PayPal for Business",
                  "Intuit QuickBooks", "Coinbase Advanced"): self.assertEqual(tools.stay_off(n), "money", n)
        for n in ("Squarespace", "Wise Notes", "Ramp Up", "Uber Engineering Blog"): self.assertIsNone(tools.stay_off(n), n)   # ordinary words

    def test_overview_and_a_switch_rebuild_the_config_without_asking_chatgpt(self):
        codex_worker.configure([GMAIL, FIGMA, WALLET, SPACE])
        t = tools.overview()["chatgpt"]
        self.assertEqual([a["name"] for a in t["on"]], ["Gmail"])
        self.assertEqual(t["can"], ["Figma"])
        self.assertEqual({o["name"]: o["why"] for o in t["off"]}, {"Coinbase": "it can move money", "ChatGPT Space": tools.REASONS["builtin"]})
        with mock.patch.object(codex_worker, "list_apps", side_effect=AssertionError("no listing")):
            ok, words = tools.set_and_apply("Figma", True)
        self.assertTrue(ok)
        with open(os.path.join(self.d, "codex", "config.toml")) as f: self.assertIn('[apps."asdk_app_figma"]\nenabled = true', f.read())
        self.assertEqual([a["name"] for a in tools.overview()["chatgpt"]["on"]], ["Gmail", "Figma"])

    def test_a_switch_with_no_app_behind_it_is_waiting_never_on(self):
        """An app switched on that the account has no connected app for (a name said before it was connected, or one Claude
        has only as its own integration) can do nothing: it's "waiting", by the name it was switched on as."""
        for name in ("Faketool", "zapier", "faketool"): tools.switch(name, True)   # the same name twice, in two cases
        claude_worker.configure([CLAUDE_GMAIL, CLAUDE_ZAPIER, {"name": "claude.ai Otherapp", "url": "https://mcp.otherapp.test", "status": "needs-auth"}])
        t = tools.overview("claude")["claude"]
        self.assertEqual([a["name"] for a in t["on"]], ["Gmail", "Zapier"])     # Zapier: switched on and connected
        self.assertEqual(t["waiting"], ["faketool"])
        self.assertNotIn("faketool", [a["name"].casefold() for a in t["on"]] + [n.casefold() for n in t["can"]])
        tools.switch("Otherapp", True)                                            # in the listing, but not connected
        self.assertEqual(tools.overview("claude")["claude"]["waiting"], ["faketool", "Otherapp"])
        tools.switch("faketool", False)
        self.assertEqual(tools.overview("claude")["claude"]["waiting"], ["Otherapp"])

    def test_only_the_sign_in_lotus_works_with_has_a_side(self):
        codex_worker.configure([GMAIL, FIGMA])
        claude_worker.configure([CLAUDE_GMAIL])
        self.assertEqual(set(tools.overview("claude")), {"claude"})               # a ChatGPT listing from before never shows
        self.assertEqual(set(tools.overview("token")), {"claude"})
        self.assertEqual(set(tools.overview("codex")), {"chatgpt"})
        for none_yet in (None, "apikey"): self.assertEqual(set(tools.overview(none_yet)), {"chatgpt", "claude"})
        with mock.patch.object(signin, "using", lambda: "claude"):
            self.assertEqual(set(signin.handle({"kind": "tools"})["tools"]), {"claude"})

    def test_the_machines_jobs_for_the_page(self):
        codex_worker.configure([GMAIL, FIGMA])
        p = mock.patch.object(signin, "using", lambda: "codex"); p.start(); self.addCleanup(p.stop)   # a ChatGPT sign-in
        with mock.patch.object(signin, "list_apps") as relist:
            signin.handle({"kind": "tools"}); relist.assert_not_called()               # the cached listing
            signin.handle({"kind": "tools", "refresh": "1"})                            # back from connecting one: in the background
            for _ in range(100):
                if not signin.refreshing(): break
                time.sleep(0.01)
            relist.assert_called_once_with("codex", False, False)
        out = signin.handle({"kind": "tools"})
        self.assertEqual(out["tools"]["chatgpt"]["can"], ["Figma"])
        out = signin.handle({"kind": "tools-set", "app": "Figma", "on": "true"})
        self.assertTrue(out["ok"]); self.assertEqual(out["tools"]["chatgpt"]["can"], [])
        out = signin.handle({"kind": "tools-set", "app": "Coinbase", "on": "true"})
        self.assertFalse(out["ok"]); self.assertIn("stays off", out["error"])
        out = signin.handle({"kind": "tools-set", "app": "Figma", "on": "false"})
        self.assertEqual(out["tools"]["chatgpt"]["can"], ["Figma"])

    @unittest.skipUnless(os.path.isdir(os.path.join(ROOT, "lotusid")), "Lotus ID isn't in the public copy")
    def test_the_account_page_has_the_card(self):
        with open(os.path.join(ROOT, "lotusid", "web", "account.html")) as f: page = f.read()
        for s in ('id="tools-card"', '"/model/tools"', "Stays off", 'role="switch"'): self.assertIn(s, page)
        for word in ("API key", "MCP", "connector", "install"): self.assertNotIn(word, page.split('id="tools-card"')[1].split("</section>")[0])


class Room:
    def __init__(self): self.pending, self.wake = [], False
    async def flush(self): pass


class Voice(Base):
    """Only the machine's own person, in their own voice, just now, in this conversation."""
    def setUp(self):
        super().setUp()
        self.kb = os.path.join(self.d, "kb")
        dev = {"token": "t", "person": {"id": "p-ana", "name": "Ana", "email": "ana@example.com"}}
        for p in (mock.patch.object(wizard, "device", lambda: dev), mock.patch.object(listener, "PARTNER", None),
                  mock.patch.object(listener, "KB", self.kb), mock.patch.object(listener, "APPS", True),
                  mock.patch.object(listener, "people", lambda path=None: [("Ana", "p-ana"), ("Ben", "p-ben")])):
            p.start(); self.addCleanup(p.stop)

    def session(self, who="Ana", ago=2, conv="c1"):
        s = object.__new__(listener.Session)
        s.conv, s.speak, s.events = "c1", Room(), []
        s.speak.last_line = (conv, {"Ana": "p-ana", "Ben": "p-ben"}.get(who, who), time.time() - ago)
        s.event = lambda kind, **kw: s.events.append((kind, kw))
        return s

    def test_only_the_owner_switches_an_app_on(self):
        for who, ago, conv in (("Ben", 2, "c1"), (None, 2, "c1"), ("Guest 1", 2, "c1"), ("Ana", 300, "c1"), ("Ana", 2, "c0")):
            out = asyncio.run(self.session(who, ago, conv).use_app("Figma"))
            self.assertTrue(out.startswith("Not done: only Ana can"), (who, ago, conv))
        self.assertEqual(tools.switched_on(), set())
        out = asyncio.run(self.session().use_app("Figma"))
        self.assertIn("Figma is on", out); self.assertEqual(tools.switched_on(), {"figma"})
        self.assertIn("stays off", asyncio.run(self.session().use_app("Coinbase")))

    def test_a_routine_goes_in_the_owners_notes(self):
        os.makedirs(self.kb)
        with open(os.path.join(self.kb, "CLAUDE.md"), "w") as f: f.write("# Acme\n\n## People\n\n- Ana\n")
        self.assertTrue(self.session("Ben").save_routine("weekly wrap", "x").startswith("Not done"))
        out = self.session().save_routine("Weekly wrap", "Summarise the week's email, then draft a note to the team.")
        self.assertIn("Read its steps back", out)
        self.session().save_routine("morning", "Read me today's calendar.")
        self.session().save_routine("weekly wrap", "Summarise the week, then email it to Ben.")   # same name: replaced
        with open(os.path.join(self.kb, "CLAUDE.md")) as f: text = f.read()
        self.assertIn("## People\n\n- Ana\n", text)
        routines = text.split("## Routines")[1]
        self.assertEqual(routines.count("- **"), 2); self.assertIn("- **weekly wrap**: Summarise the week, then email it to Ben.", routines)
        self.assertIn("- **morning**: Read me today's calendar.", routines)

    def test_connecting_a_new_app(self):
        self.assertTrue(self.session("Ben").connect_app("Figma").startswith("Not done"))
        self.assertIn("stays off", self.session().connect_app("PayPal"))
        s = self.session()
        polls = iter([False, True])
        async def go():
            with mock.patch.object(wizard, "read_env", lambda: {"LOTUS_BRAIN": "codex", "LOTUS_SIGN_IN": "codex"}), \
                 mock.patch.object(codex_worker, "find_app", lambda name, h=None, seconds=90: dict(FIGMA)), \
                 mock.patch.object(listener.Session, "connected", staticmethod(lambda app, where: next(polls))), \
                 mock.patch.object(listener.Session, "connect_watch", lambda self, app, where: asyncio.sleep(0)):
                self.assertIn("Finding the page", s.connect_app("Figma"))
                self.assertEqual(tools.switched_on(), {"figma"})                   # on at once: used as soon as it's connected
            with mock.patch.object(codex_worker, "find_app", lambda name, h=None, seconds=90: dict(FIGMA)), \
                 mock.patch.object(listener.Session, "connected", staticmethod(lambda app, where: next(polls))):
                await s.connect_watch("Figma", "ChatGPT", every=0)
        asyncio.run(go())
        notes = [n for _, n in s.speak.pending]
        self.assertIn("https://chatgpt.com/apps/figma/asdk_app_figma", notes[0]); self.assertIn("ana@example.com", notes[0])
        self.assertIn("Got it, Figma's working", notes[-1])
        for n in notes:
            for word in ("API key", "MCP", "connector", "install"): self.assertNotIn(word, n)

    def test_connecting_says_how_to_set_it_up_another_way(self):
        """An app Claude or ChatGPT has no connection for for Lotus (or one with its own command-line tool) is set up by a
        worker; the brain never shows steps to find it in either once a worker is signing it in."""
        for how, where in (("claude", "Claude"), ("codex", "ChatGPT")):
            with self.subTest(how), mock.patch.object(wizard, "read_env", lambda: {"LOTUS_SIGN_IN": how}), \
                 mock.patch.object(listener.Session, "connect_watch", lambda self, app, where: asyncio.sleep(0)):
                out = asyncio.run(self._connect("Faketool"))
                self.assertIn(f"Finding the page to connect Faketool in {where}", out); self.assertIn(f"among {where}'s apps", out)
                self.assertIn("have a worker set it up instead", out); self.assertIn("`lotus signin --`", out); self.assertIn("`lotus connect`", out)
                for word in ("API key", "MCP", "connector", "install"): self.assertNotIn(word, out)

    async def _connect(self, app): return self.session().connect_app(app)

    def test_the_prompt_rule(self):
        codex_worker.configure([GMAIL, FIGMA])
        rule = listener.apps_rule()
        self.assertIn("Figma (in ChatGPT)", rule); self.assertIn("use_app", rule); self.assertIn("Only Ana", rule)
        with mock.patch.object(listener, "APPS", False): self.assertEqual(listener.apps_rule(), "")   # Agent SDK or portal workers

    def test_no_voiceprint_yet_says_how_to_fix_it(self):
        with mock.patch.object(listener, "people", lambda path=None: [("Ben", "p-ben")]):
            out = asyncio.run(self.session(None).use_app("Figma"))
        self.assertIn("record their voice", out); self.assertNotIn("once more", out)


if __name__ == "__main__":
    unittest.main()
