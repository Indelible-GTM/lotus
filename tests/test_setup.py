"""The one-command setup (wizard.py, install.sh, .env.example, requirements, docker-compose, launchd): key checks with a
fake network, the lotus.env writer, team.json and the team's folder, the model checksums, the wizard end to end with scripted answers, the
doctor. No network, no venv packages, no microphone:

    .venv/bin/python -m unittest discover -s tests
"""
try: import _env   # the made-up team (tests/team.json), as every test runs with
except ImportError: pass
import argparse, contextlib, io, json, os, re, shutil, subprocess, sys, tempfile, unittest, urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import wizard


class Resp(io.BytesIO):
    def __init__(self, status, body=b""):
        super().__init__(body if isinstance(body, bytes) else body.encode()); self.status = status
    def __enter__(self): return self
    def __exit__(self, *a): return False


def opener(status, body=b"{}", seen=None):
    """A urlopen stand-in: HTTP `status` with `body`; 0 means the network failed. `seen` collects the requests."""
    def f(req, timeout=None):
        if seen is not None: seen.append(req)
        if status == 0: raise urllib.error.URLError("no network")
        if status >= 400: raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(body if isinstance(body, bytes) else body.encode()))
        return Resp(status, body)
    return f


class KeyChecks(unittest.TestCase):
    def test_each_check_says_works_refused_or_unknown(self):
        for k in wizard.KEYS:
            if not k.check: continue
            env = {"TRANSCRIPTS_SUPABASE_URL": "https://x.supabase.co"}
            body = '{"ok": true}' if k.name == "SLACK_BOT_TOKEN" else '{"data": {}}'
            v = "sk-ant-oat01-k" if k.name == "CLAUDE_CODE_OAUTH_TOKEN" else "key"
            self.assertIs(k.check(v, env, opener(200, body))[0], True, k.name)
            self.assertIs(k.check(v, env, opener(401))[0], False, k.name)
            self.assertIsNone(k.check(v, env, opener(0))[0], k.name)    # offline: can't tell, not "wrong"
            self.assertIsNone(k.check(v, env, opener(500))[0], k.name)

    def test_a_setup_token_is_checked_as_an_oauth_bearer(self):
        seen = []
        self.assertIs(wizard.check_setup_token("sk-ant-api03-not-a-token", {}, opener(200, seen=seen))[0], False)
        self.assertEqual(seen, [])                                              # refused without a call
        self.assertIs(wizard.check_setup_token("sk-ant-oat01-t", {}, opener(200, seen=seen))[0], True)
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer sk-ant-oat01-t")
        self.assertEqual(seen[0].get_header("Anthropic-beta"), "oauth-2025-04-20")

    def test_the_key_goes_in_the_right_header(self):
        seen = []
        wizard.check_anthropic("sk-ant-1", {}, opener(200, seen=seen))
        wizard.check_groq("gsk_2", {}, opener(200, seen=seen))
        wizard.check_recall("r3", {"RECALL_REGION": "eu-central-1"}, opener(200, seen=seen))
        self.assertEqual(seen[0].get_header("X-api-key"), "sk-ant-1")
        self.assertEqual(seen[1].get_header("Authorization"), "Bearer gsk_2")
        self.assertEqual(seen[2].get_header("Authorization"), "Token r3")
        self.assertIn("eu-central-1.recall.ai", seen[2].full_url)

    def test_graphql_and_slack_errors_inside_a_200_are_refusals(self):
        self.assertIs(wizard.check_fireflies("k", {}, opener(200, '{"errors": [{"message": "auth"}]}'))[0], False)
        self.assertIs(wizard.check_fireflies("k", {}, opener(500, '{"errors": [{"code": "auth_failed"}]}'))[0], False)
        self.assertIsNone(wizard.check_fireflies("k", {}, opener(200, '{"errors": [{"message": "rate limited"}]}'))[0])
        self.assertIs(wizard.check_slack("k", {}, opener(200, '{"ok": false, "error": "invalid_auth"}'))[0], False)

    def test_every_key_is_documented(self):
        example = open(os.path.join(ROOT, ".env.example")).read()
        for name in [k.name for k in wizard.KEYS] + ["CLAUDE_CODE_OAUTH_TOKEN", "LOTUS_BOARD", "LOTUS_BOARD_KEY", "LOTUS_WHISPER", "LOTUS_HOME",
                                                       "LOTUS_TRANSCRIPTS", "LOTUS_DASHBOARD_PORT", "LOTUS_LAUNCHD_PREFIX",
                                                       "LOTUS_TEAM", "LOTUS_KB", "LOTUS_TEAM_NAME", "LOTUS_PEOPLE"]:
            self.assertRegex(example, rf"(?m)^(# )?{name}=", name)


class EnvFile(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.p = os.path.join(self.d, ".env")

    def test_round_trip_keeps_comments_and_is_idempotent(self):
        open(self.p, "w").write("# mine\nA=1\nexport B='two words'\n")
        wizard.write_env({"A": "3", "C": "it's"}, self.p)
        first = open(self.p).read()
        wizard.write_env({"A": "3", "C": "it's"}, self.p)
        self.assertEqual(open(self.p).read(), first)
        self.assertTrue(first.startswith("# mine\nA=3\n"))
        self.assertEqual(wizard.read_env(self.p), {"A": "3", "B": "two words", "C": "it's"})
        self.assertEqual(os.stat(self.p).st_mode & 0o777, 0o600)

    def test_none_removes_a_key(self):
        wizard.write_env({"A": "1", "B": "2"}, self.p); wizard.write_env({"A": None}, self.p)
        self.assertEqual(wizard.read_env(self.p), {"B": "2"})

    def test_values_survive_bash(self):
        vals = {"K": "a b'c\"d$e", "U": "https://x.y/z?a=1"}
        wizard.write_env(vals, self.p)
        out = subprocess.run(["bash", "-c", f"set -a; . {self.p}; printf '%s\\n' \"$K\" \"$U\""], capture_output=True, text=True).stdout
        self.assertEqual(out.splitlines(), [vals["K"], vals["U"]])


    def test_a_symlinked_file_stays_a_symlink(self):
        # a hosted Lotus: /app/lotus.env points at the volume, which must get every write (cloud/start.sh)
        target, link = os.path.join(self.d, "vol.env"), os.path.join(self.d, "lotus.env")
        os.symlink(target, link)                       # dangling until the first write, as on a first boot
        wizard.write_env({"A": "1"}, link); wizard.write_env({"B": "2"}, link)
        self.assertTrue(os.path.islink(link))
        self.assertEqual(wizard.read_env(target), {"A": "1", "B": "2"})

class Models(unittest.TestCase):
    def test_same_files_and_checksums_as_the_dockerfile(self):
        df = open(os.path.join(ROOT, "machine", "Dockerfile")).read()
        for name, url, sha in wizard.MODELS:
            self.assertIn(f"{sha}  {name}", df); self.assertIn(url, df)

    def test_download_checks_the_checksum(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(wizard, "MODELS", [("m.onnx", "https://x/m", wizard.hashlib.sha256(b"good").hexdigest())]):
            with self.assertRaises(RuntimeError): wizard.ensure_models(d, opener=lambda u, timeout=None: Resp(200, b"evil"), say=lambda *_: None)
            self.assertEqual(os.listdir(d), [])                                   # nothing half-written left behind
            self.assertEqual(wizard.ensure_models(d, opener=lambda u, timeout=None: Resp(200, b"good"), say=lambda *_: None), [("m.onnx", "ok")])
            calls = []
            wizard.ensure_models(d, opener=lambda u, timeout=None: calls.append(u), say=lambda *_: None)
            self.assertEqual(calls, [])                                           # already there: not downloaded again


class Team(unittest.TestCase):
    def test_team_json_in_team_py_format_and_rerun_adds(self):
        d = tempfile.mkdtemp(); env = {"LOTUS_TEAM": os.path.join(d, "team.json"), "LOTUS_KB": os.path.join(d, "ws")}
        wizard.write_team(env, "Acme", [{"name": "Ana", "role": "CEO"}, {"name": "Ben"}])
        open(os.path.join(d, "ws", "CLAUDE.md"), "a").write("my notes\n")
        t = wizard.write_team(env, "Acme", [{"name": "ana", "email": "ana@acme.com"}, {"name": "Cy"}])   # again, adding
        self.assertEqual(json.load(open(env["LOTUS_TEAM"])), t)
        self.assertEqual(t["people"], [{"name": "Ana", "partner": True, "email": "ana@acme.com"}, {"name": "Ben", "partner": True},
                                       {"name": "Cy", "partner": True}])
        self.assertEqual((t["company"], t["folder"], t["admin"]), ("Acme", env["LOTUS_KB"], "Ana"))
        md = open(os.path.join(d, "ws", "CLAUDE.md")).read()
        self.assertIn("- Ana: CEO", md); self.assertTrue(md.endswith("my notes\n"))            # written once, never overwritten
        self.assertEqual(json.load(open(os.path.join(d, "ws", "people.json")))[0], {"name": "Ana", "role": "CEO", "email": "ana@acme.com"})

    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, "team.py")), "team.py comes with the scrub branch")
    def test_team_py_reads_it(self):
        d = tempfile.mkdtemp(); env = {"LOTUS_TEAM": os.path.join(d, "team.json"), "LOTUS_KB": os.path.join(d, "ws")}
        wizard.write_team(env, "Acme", [{"name": "Ana"}, {"name": "Ben"}])
        r = subprocess.run([sys.executable, "-c", "import team; print(team.COMPANY, '|', team.ROOM, '|', team.FOLDER, '|', team.NAMES)"],
                           cwd=ROOT, env={**{k: v for k, v in os.environ.items() if k not in ("LOTUS_HOME", "LOTUS_KB")}, "LOTUS_TEAM": env["LOTUS_TEAM"]},
                           capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), f"Acme | Acme office: Ana and Ben | {env['LOTUS_KB']} | ['Ana', 'Ben']", r.stderr)


class Wizard(unittest.TestCase):
    """init with scripted answers, in a temp repo copy of the paths it writes. Nothing recorded, nothing started, no Codex
    or Claude run: their sign-in status is faked."""
    @staticmethod
    def fake_http(url, headers=None, data=None, method=None, opener=None, timeout=10):
        h = headers or {}
        if "anthropic" in url:
            return (200, "{}") if h.get("x-api-key", "").startswith("sk-ant-api") or h.get("Authorization", "").endswith("-good") else (401, "")
        return 200, '{"ok": true, "data": {}}'

    def run_init(self, answers, *flags, login=None, codex=(True, "Logged in using ChatGPT"), apple=True, d=None, **opts):
        d = d or tempfile.mkdtemp()
        patches = [mock.patch.object(wizard, "ENV", os.path.join(d, "lotus.env")), mock.patch.object(wizard, "HERE", d),
                   mock.patch.object(wizard, "DATA", os.path.join(d, "data")),
                   mock.patch.object(wizard, "VENV_PY", os.path.join(d, "nope", "python")),
                   mock.patch.object(wizard, "claude_login", lambda env=None: login), mock.patch.object(wizard, "APPLE", apple),
                   mock.patch.object(wizard, "codex_signed_in", lambda home: codex),
                   mock.patch.object(wizard.codex_worker, "codex_bin", lambda: "/usr/local/bin/codex"),
                   mock.patch.object(wizard, "board_on_usb", lambda: False),
                   mock.patch.object(wizard, "MAC", True), mock.patch.object(wizard, "listen_supports_mac", lambda: True),
                   mock.patch.object(wizard, "_http", self.fake_http), mock.patch.object(wizard, "mac_first_name", lambda: "Ana"),
                   mock.patch.object(wizard, "doctor", lambda a: True), mock.patch.object(wizard, "start", lambda a: None)]
        with contextlib.ExitStack() as st:
            for p in patches: st.enter_context(p)
            a = argparse.Namespace(yes=False, audio=None, company=None, people=None, no_voices=True, no_start=True,
                                   no_open=True, offline=False, sign_in=None)
            for f in flags: setattr(a, f, True)
            for k, v in opts.items(): setattr(a, k, v)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                wizard.init(a, ask=None if a.yes else wizard.Asker(list(answers)), online=True)
            return d, wizard.read_env(os.path.join(d, "lotus.env")), out.getvalue()

    def test_chatgpt_is_the_default(self):
        # sign-in 1 (ChatGPT, already signed in), Groq/TypeSafe/Fireflies skipped, no more integrations, audio 1 (mac),
        # team, people, roles
        d, env, out = self.run_init(["1", "", "", "", "n", "1", "Acme", "Ana, Ben", "CEO", ""])
        self.assertEqual((env["LOTUS_BRAIN"], env["LOTUS_WORKERS"]), ("codex", "codex"))
        self.assertEqual(env["LOTUS_CODEX_HOME"], os.path.join(d, "codex-home"))       # the install's own Codex home
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", env); self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertEqual(env["LOTUS_BOARD"], "mac"); self.assertEqual(env["LOTUS_TRANSCRIPTS"], "files")
        self.assertNotIn("LOTUS_WHISPER", env); self.assertNotIn("GROQ_API_KEY", env)
        self.assertEqual(env["LOTUS_RECORDINGS_KEEP_H"], "48")                 # archive.py prunes only when it's set
        self.assertNotIn("LOTUS_HOME", env)                                     # plain mode: team.json, no portal config
        self.assertEqual(env["LOTUS_TEAM"], os.path.join(d, "data", "team.json"))
        self.assertEqual(env["LOTUS_KB"], os.path.join(d, "data", "workspace"))
        with open(env["LOTUS_TEAM"]) as f: t = json.load(f)
        self.assertEqual((t["company"], [p["name"] for p in t["people"]]), ("Acme", ["Ana", "Ben"]))
        with open(os.path.join(d, "data", "workspace", "CLAUDE.md")) as f: self.assertIn("- Ana: CEO", f.read())
        self.assertIn("✓ ChatGPT: Logged in using ChatGPT", out)
        self.assertNotIn("setup-token", out)

    def test_no_questions_at_all(self):
        # what install.sh and an agent run: every default, nobody signed in yet, nothing asked
        d, env, out = self.run_init([], "yes", codex=(False, "Not logged in"))
        self.assertEqual(env["LOTUS_BRAIN"], "codex"); self.assertEqual(env["LOTUS_BOARD"], "wifi")
        self.assertRegex(env["LOTUS_BOARD_KEY"], r"^[0-9a-f]{32}$")
        with open(env["LOTUS_TEAM"]) as f: t = json.load(f)
        self.assertEqual((t["company"], [p["name"] for p in t["people"]]), ("My team", ["Ana"]))   # this account's first name
        self.assertIn("a step for you, not an agent: sign in with ChatGPT on the setup page", out)
        self.assertNotIn(env["LOTUS_BOARD_KEY"], out)                           # the board's key stays in lotus.env

    def test_no_questions_with_flags(self):
        d, env, out = self.run_init([], "yes", company="Acme", people=["Ana", "Ben"], audio="mac")
        with open(env["LOTUS_TEAM"]) as f: t = json.load(f)
        self.assertEqual((t["company"], [p["name"] for p in t["people"]]), ("Acme", ["Ana", "Ben"]))
        self.assertEqual(env["LOTUS_BOARD"], "mac")

    def test_claude_login_is_second(self):
        d, env, out = self.run_init(["2", "", "", "", "n", "2", "T", "Ana", ""], login="claude.ai")
        self.assertNotIn("LOTUS_BRAIN", env); self.assertNotIn("LOTUS_WORKERS", env)
        self.assertNotIn("ANTHROPIC_API_KEY", env); self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", env)
        self.assertIn("Claude Code is signed in (claude.ai)", out)
        self.assertEqual(env["LOTUS_BOARD"], "usb")

    def test_an_api_key_is_third(self):
        # not a key, try again; then a good one
        d, env, out = self.run_init(["3", "sk-ant-oat01-bad", "y", "sk-ant-api03-k", "", "", "", "n", "3", "T", "Ana", ""])
        self.assertEqual(env["ANTHROPIC_API_KEY"], "sk-ant-api03-k"); self.assertNotIn("LOTUS_BRAIN", env)
        self.assertIn("✗ refused", out)

    def test_a_key_in_the_agents_environment_isnt_taken(self):
        # an agent running `install.sh` with its own ANTHROPIC_API_KEY exported: still a ChatGPT install, key not copied
        d = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-api03-agents", "GROQ_API_KEY": "gsk_2"}), \
                mock.patch.object(wizard, "ENV", os.path.join(d, "lotus.env")), mock.patch.object(wizard, "init", lambda a, online=True: None):
            wizard.main(["init", "--yes"])
            env = wizard.read_env(os.path.join(d, "lotus.env"))
            self.assertNotIn("ANTHROPIC_API_KEY", env); self.assertEqual(env["GROQ_API_KEY"], "gsk_2")
            wizard.main(["init", "--yes", "--sign-in", "apikey"])
            self.assertEqual(wizard.read_env(os.path.join(d, "lotus.env"))["ANTHROPIC_API_KEY"], "sk-ant-api03-agents")

    def test_switching_from_chatgpt_to_claude_clears_the_codex_settings(self):
        d, env, _ = self.run_init(["1", "", "", "", "n", "3", "T", "Ana", ""])
        d, env, _ = self.run_init([], "yes", login="claude.ai", d=d, sign_in="claude")
        for k in ("LOTUS_BRAIN", "LOTUS_WORKERS", "LOTUS_CODEX_HOME"): self.assertNotIn(k, env)

    def test_off_apple_silicon_whisper_is_groq(self):
        d, env, _ = self.run_init(["1", "gsk_1", "", "", "n", "3", "T", "Ana", ""], apple=False)
        self.assertEqual(env["LOTUS_WHISPER"], "groq"); self.assertEqual(env["GROQ_API_KEY"], "gsk_1")
        self.assertEqual(env["LOTUS_BOARD"], "wifi"); self.assertRegex(env["LOTUS_BOARD_KEY"], r"^[0-9a-f]{32}$")

    def test_an_older_install_keeps_its_setup_token(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(wizard, "ENV", os.path.join(d, "lotus.env")):
            wizard.write_env({"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-good"})
        d, env, out = self.run_init(["", "", "", "n", "1", "T", "Ana", ""], d=d)
        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], "sk-ant-oat01-good"); self.assertNotIn("LOTUS_BRAIN", env)
        self.assertIn("Keeping the Claude setup token", out)

    def test_rerun_keeps_what_is_set(self):
        d, env, _ = self.run_init(["1", "", "", "", "n", "1", "Acme", "Ana", ""])
        with mock.patch.object(wizard, "ENV", os.path.join(d, "lotus.env")): wizard.write_env({"EXTRA": "kept"})
        d, env2, _ = self.run_init(["", "", "", "n", "", "", "", ""], d=d)   # Enter everywhere: keeps ChatGPT, the team
        self.assertEqual({k: env2[k] for k in env}, env); self.assertEqual(env2["EXTRA"], "kept")
        self.assertEqual([p["name"] for p in json.load(open(env2["LOTUS_TEAM"]))["people"]], ["Ana"])


class Doctor(unittest.TestCase):
    def run_doctor(self, env_vals=None, json_out=False, **patch):
        d = tempfile.mkdtemp()
        base = [mock.patch.object(wizard, "ENV", os.path.join(d, "lotus.env")), mock.patch.object(wizard, "HERE", d),
                mock.patch.object(wizard, "DATA", os.path.join(d, "data")), mock.patch.object(wizard, "MAC", True),
                mock.patch.object(wizard, "launchd_job", lambda env, job: True), mock.patch.object(wizard, "APPLE", True)]
        with contextlib.ExitStack() as st:
            for p in base: st.enter_context(p)
            if env_vals is not None:
                env = {"LOTUS_TEAM": os.path.join(d, "team.json"), "LOTUS_KB": os.path.join(d, "ws")}
                wizard.write_env({**env_vals, **env}); wizard.write_team(env, "Acme", [{"name": "Ana"}])
            for k, v in patch.items(): st.enter_context(mock.patch.object(wizard, k, v))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                ok = wizard.doctor(argparse.Namespace(offline=True, json=json_out))
            return ok, out.getvalue(), d

    def test_says_what_is_missing_in_plain_words(self):
        ok, out, _ = self.run_doctor(VENV_PY="/nope", MODELS_DIR=tempfile.mkdtemp())
        self.assertFalse(ok)
        self.assertIn("no .venv: run ./install.sh", out)
        self.assertIn("python3 wizard.py models", out)
        self.assertIn("✗ settings: no lotus.env yet", out); self.assertIn("python3 wizard.py init --yes", out)

    def ready(self):
        return dict(venv_check=lambda: (True, "fine"), models_status=lambda: [], port_owner=lambda p: "python service.py dashboard.py",
                    codex_signed_in=lambda home: (True, "Logged in using ChatGPT"), audio_check=lambda env: (True, "Wi-Fi board"))

    def test_a_chatgpt_install_as_json(self):
        with mock.patch.object(wizard.codex_worker, "codex_bin", lambda: "/x/codex"), \
                mock.patch.object(wizard.codex_worker, "configured", lambda h=None: {"apps": [{"id": "c", "name": "Gmail", "kind": "mail"}], "other": []}):
            ok, out, d = self.run_doctor({"LOTUS_BRAIN": "codex", "LOTUS_BOARD": "wifi", "LOTUS_BOARD_KEY": "k"}, json_out=True,
                                         site=lambda: "https://lotus.example", **self.ready())
        r = json.loads(out)                                   # JSON alone on stdout
        self.assertTrue(r["ok"], out)
        by = {c["id"]: c for c in r["checks"]}
        for c in r["checks"]: self.assertEqual(set(c), {"id", "ok", "message", "fix", "person"})
        self.assertEqual(by["signin"]["ok"], True); self.assertIn("ChatGPT", by["signin"]["message"])
        self.assertEqual(by["connectors"]["message"], "workers can use: Gmail")
        self.assertIsNone(by["lotus_id"]["ok"]); self.assertTrue(by["lotus_id"]["person"])     # scanning the QR is the person's
        self.assertIn("scan its QR code", by["lotus_id"]["fix"])
        self.assertFalse(r["done"])                            # a person still has steps to do

    def test_not_signed_in_is_a_step_for_the_person(self):
        with mock.patch.object(wizard.codex_worker, "codex_bin", lambda: "/x/codex"):
            ok, out, _ = self.run_doctor({"LOTUS_BRAIN": "codex"}, json_out=True,
                                         **{**self.ready(), "codex_signed_in": lambda home: (False, "Not logged in")})
        by = {c["id"]: c for c in json.loads(out)["checks"]}
        c = by["signin"]
        self.assertEqual((c["ok"], c["person"]), (False, True)); self.assertIn("Sign in with ChatGPT", c["fix"])
        self.assertIsNone(by["connectors"]["ok"])            # there to wait on, even before the sign-in

    def test_no_mail_connected_says_where_to_connect_it(self):
        with mock.patch.object(wizard.codex_worker, "codex_bin", lambda: "/x/codex"), \
                mock.patch.object(wizard.codex_worker, "configured", lambda h=None: {"apps": [], "other": ["Wallet"]}):
            ok, out, _ = self.run_doctor({"LOTUS_BRAIN": "codex"}, json_out=True, **self.ready())
        c = next(c for c in json.loads(out)["checks"] if c["id"] == "connectors")
        self.assertIsNone(c["ok"]); self.assertTrue(c["person"]); self.assertIn("chatgpt.com", c["fix"])

    def test_an_api_key_install(self):
        with mock.patch.object(wizard, "check_anthropic", lambda v, env, opener=None: (True, "works")):
            ok, out, _ = self.run_doctor({"ANTHROPIC_API_KEY": "sk-ant-x", "TYPESAFE_API_KEY": "t"}, **self.ready())
        self.assertTrue(ok, out)
        self.assertIn("signin: Anthropic API key", out)
        self.assertIn("! voiceprints: none yet", out)
        self.assertIn("✓ team: Acme, 1 people", out)

    def test_a_setup_token_is_still_checked(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(wizard, "ENV", os.path.join(d, "lotus.env")):
            wizard.write_env({"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-x"})
            with mock.patch.object(wizard, "venv_check", lambda: (True, "fine")), mock.patch.object(wizard, "models_status", lambda: []), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                wizard.doctor(argparse.Namespace(offline=False), opener=opener(401, '{"error": {"message": "OAuth access token is invalid."}}'))
        self.assertIn("✗ signin: Claude setup token refused", out.getvalue())
        self.assertIn("--sign-in claude", out.getvalue())

    def test_mac_mode_without_support_in_listen_py_is_flagged(self):
        with mock.patch.object(wizard, "listen_supports_mac", lambda: False):
            ok, msg = wizard.audio_check({"LOTUS_BOARD": "mac"})
        self.assertFalse(ok); self.assertIn("doesn't support it yet", msg)

    def test_json_from_the_command_line_is_json_only(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "wizard.py"), "doctor", "--json", "--offline"], capture_output=True, text=True)
        self.assertIn("checks", json.loads(r.stdout))


class Files(unittest.TestCase):
    def test_mlx_whisper_only_on_apple_silicon_and_everything_pinned(self):
        reqs = [l.split("#")[0].strip() for l in open(os.path.join(ROOT, "requirements.txt")) if l.split("#")[0].strip()]
        mlx = next(r for r in reqs if r.startswith("mlx-whisper"))
        self.assertIn('sys_platform == "darwin"', mlx); self.assertIn('platform_machine == "arm64"', mlx)
        for r in reqs: self.assertRegex(r.split(";")[0], r"^[A-Za-z0-9_.\[\]-]+==[0-9.]+$", r)

    def test_shell_scripts_parse(self):
        for f in ("install.sh", "launchd/install.sh", "launchd/lotus.sh", "launchd/restart.sh", "launchd/board-mode.sh", "launchd/prefix.sh"):
            r = subprocess.run(["bash", "-n", os.path.join(ROOT, f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f + r.stderr)
        self.assertEqual(subprocess.run(["sh", "-n", os.path.join(ROOT, "machine", "start.sh")]).returncode, 0)

    def test_install_sh_survives_bash_3_set_u_with_no_args(self):
        # macOS's bash 3.2 errors on "${a[@]}" of an empty array under set -u; install.sh must not
        self.assertNotRegex(open(os.path.join(ROOT, "install.sh")).read(), r'(?<!\+)"\$\{args\[@\]\}"(?!\})')

    def test_lotus_sh_drops_empty_values(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "launchd")); os.makedirs(os.path.join(d, ".venv", "bin"))
        open(os.path.join(d, "launchd", "lotus.sh"), "w").write(open(os.path.join(ROOT, "launchd", "lotus.sh")).read())
        open(os.path.join(d, ".venv", "bin", "python"), "w").write('#!/bin/bash\necho "K=${ANTHROPIC_API_KEY-unset} T=$TYPESAFE_API_KEY"\n')
        os.chmod(os.path.join(d, ".venv", "bin", "python"), 0o755)
        open(os.path.join(d, "lotus.env"), "w").write("ANTHROPIC_API_KEY=\nTYPESAFE_API_KEY=t1\n")
        out = subprocess.run(["bash", os.path.join(d, "launchd", "lotus.sh")], capture_output=True, text=True,
                             env={"PATH": os.environ["PATH"], "HOME": d}).stdout
        self.assertEqual(out.strip(), "K=unset T=t1")   # and no secrets manager was needed

    def test_compose_reuses_the_dockerfile_and_the_volume(self):
        y = open(os.path.join(ROOT, "docker-compose.yml")).read()
        self.assertIn("dockerfile: machine/Dockerfile", y); self.assertIn("./data:/data", y)
        self.assertIn('"127.0.0.1:7861:7861"', y)
        self.assertIn("env_file: lotus.env", y)
        self.assertRegex(open(os.path.join(ROOT, "machine", "fly.toml")).read(), r'(?m)^app = "your-')


class Launchd(unittest.TestCase):
    """launchd/install.sh in a copy of the repo with a fake launchctl and HOME: which plists it writes, nothing loaded."""
    def install(self, hook=None, env_file=""):
        d = self.d = tempfile.mkdtemp(); repo, home = os.path.join(d, "repo"), os.path.join(d, "home")
        stub = os.path.join(home, ".local", "bin")   # on install.sh's own PATH: a Linux CI box has no doppler in /opt/homebrew
        os.makedirs(os.path.join(repo, "launchd")); os.makedirs(stub)
        for f in ("install.sh", "prefix.sh", "lotus.sh", "migrate-env.sh"): shutil.copy(os.path.join(ROOT, "launchd", f), os.path.join(repo, "launchd", f))
        if hook: os.makedirs(os.path.join(repo, "private")); shutil.copy(hook, os.path.join(repo, "private", "launchd-jobs.sh"))
        if env_file: open(os.path.join(repo, "lotus.env"), "w").write(env_file)
        for c in ("launchctl", "doppler"):
            open(os.path.join(stub, c), "w").write(f"#!/bin/bash\necho {c} \"$@\" >> {d}/calls\n"); os.chmod(os.path.join(stub, c), 0o755)
        r = subprocess.run(["bash", os.path.join(repo, "launchd", "install.sh")], capture_output=True, text=True,
                           env={"HOME": home, "PATH": stub + ":/usr/bin:/bin"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        la = os.path.join(home, "Library", "LaunchAgents")
        return sorted(os.listdir(la)), {f: open(os.path.join(la, f)).read() for f in os.listdir(la)}

    def test_neutral_by_default(self):
        names, plists = self.install()
        self.assertEqual(names, ["com.lotus.lotus-archive.plist", "com.lotus.lotus-dashboard.plist", "com.lotus.lotus-service.plist",
                                 "com.lotus.lotus.plist"])
        self.assertIn("service.py</string><string>run", plists["com.lotus.lotus-service.plist"])
        repo = plists["com.lotus.lotus-service.plist"].split("<key>WorkingDirectory</key><string>")[1].split("<")[0]
        self.assertIn(f"<string>{repo}/bin:", plists["com.lotus.lotus-service.plist"])   # the install's own bin/ (codex) on the PATH
        self.assertNotIn("doppler", "".join(plists.values()))
        self.assertIn(". ./lotus.env", plists["com.lotus.lotus-dashboard.plist"])
        self.assertIn("unset", plists["com.lotus.lotus-archive.plist"])        # KEY= empty is unset, as in lotus.sh

    def test_the_jobs_from_before_the_rename_are_taken_down(self):
        self.install()
        calls = open(os.path.join(self.d, "calls")).read()
        for j in ("com.lotus.jarvis", "com.lotus.jarvis-dashboard", "com.lotus.jarvis-archive"):
            self.assertIn(f"/{j}\n", calls)                                        # bootout gui/<uid>/<job>
        self.assertNotIn("com.jarvis.", calls)

    def test_prefix_from_lotus_env(self):
        names, _ = self.install(env_file="LOTUS_LAUNCHD_PREFIX=org.acme\n")
        self.assertEqual(names, ["org.acme.lotus-archive.plist", "org.acme.lotus-dashboard.plist", "org.acme.lotus-service.plist",
                                 "org.acme.lotus.plist"])

    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, "private", "launchd-jobs.sh")), "a deployment's own jobs")
    def test_a_deployments_hook_adds_and_replaces_jobs(self):
        names, plists = self.install(hook=os.path.join(ROOT, "private", "launchd-jobs.sh"))
        prefix = names[0].split(".lotus")[0]
        self.assertEqual(names, sorted(f"{prefix}.{j}.plist" for j in ("lotus", "lotus-archive", "lotus-dashboard", "lotus-kb", "lotus-watchdog")))
        self.assertIn("doppler", plists[f"{prefix}.lotus-archive.plist"])   # the hook's archive replaced the plain one

    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, "private", "launchd-jobs.sh")), "a deployment's own jobs")
    def test_lotus_env_prefix_wins_over_the_hook_as_in_restart_sh(self):
        names, _ = self.install(hook=os.path.join(ROOT, "private", "launchd-jobs.sh"), env_file="LOTUS_LAUNCHD_PREFIX=org.acme\n")
        self.assertTrue(all(n.startswith("org.acme.") for n in names), names)


if __name__ == "__main__":
    unittest.main()
