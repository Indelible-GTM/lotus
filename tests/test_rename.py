"""Jarvis became Lotus (Dec 2026). It answers to Lotus only, but what was saved and set up under the old name still
works: lines and transcripts saved as Jarvis are its own, "#nojarvis" keeps a bot out, bots scheduled as Jarvis are
found (none twice) and know themselves, an old portal's ${JARVIS_PROXY_KEY} is filled in, and jarvis.env (a Mac's, or a
hosted Lotus's on its volume, with the person's sign-in choice) becomes lotus.env.

    .venv/bin/python -m unittest discover -s tests
"""
import os, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import _env  # noqa: F401,E402  (first: the made-up team in tests/team.json)
import call, gate, listener, partner, recall, wizard


def read(path):
    with open(path) as f: return f.read()

OLD_ENV = """# Jarvis settings and keys, written by `python3 wizard.py init`.
JARVIS_BRAIN=codex
JARVIS_WORKERS=codex
export JARVIS_CODEX_HOME=/data/codex-home
JARVIS_BOARD=wifi
GROQ_API_KEY='gsk_test'
# JARVIS_KB=~/old   (a comment stays as it was)
"""
NEW_ENV = OLD_ENV.replace("JARVIS_BRAIN", "LOTUS_BRAIN").replace("JARVIS_WORKERS", "LOTUS_WORKERS") \
    .replace("export JARVIS_CODEX_HOME", "export LOTUS_CODEX_HOME").replace("JARVIS_BOARD", "LOTUS_BOARD")


class Names(unittest.TestCase):
    def test_lotus_wakes_it(self):
        for text in ("Lotus, what's on my calendar?", "okay lotus", "Can you check that, Lotus?"):
            self.assertTrue(listener.NAMED.search(text) and listener.WAKE.search(text) and call.NAMED.search(text), text)
        for text in ("Hey Lotus.", "Lotus", "um, lotus?"):
            self.assertTrue(listener.BARE.fullmatch(text), text)
        self.assertTrue(call.NAMED.search("Share Lotus's screen"))

    def test_jarvis_no_longer_does(self):
        for text in ("Hey Jarvis.", "Jarvis, stop.", "Hey Jervis", "Ask Travis about it.", "We've got lots of us here."):
            self.assertFalse(listener.NAMED.search(text) or listener.WAKE.search(text) or call.NAMED.search(text), text)
        self.assertFalse(listener.BARE.fullmatch("Jarvis"))

    def test_a_line_saved_before_the_rename_is_still_its_own(self):
        old = {"t": "2026-11-30T10:00:00", "who": "Jarvis", "text": "On it.", "jarvis": True}
        self.assertEqual(gate.line(old), "10:00:00 Lotus: On it.")


class Recall(unittest.TestCase):
    def test_both_opt_out_tags(self):
        self.assertTrue(recall.OPT_OUT.search("Board sync #nojarvis") and recall.OPT_OUT.search("Board sync #NoLotus"))
        self.assertFalse(recall.OPT_OUT.search("Board sync"))

    def test_bots_scheduled_under_either_key_are_found(self):
        asked = []
        c = recall.Recall.__new__(recall.Recall)
        old = lambda method, path, *a, **k: (asked.append(path), {"results": [{"id": "b"}] if "jarvis_intent" in path else []})[1]
        c.request = old
        self.assertEqual(c.bots_for_intent("i1"), [{"id": "b"}])        # scheduled before the rename: found by its old key
        self.assertEqual(len(asked), 2)
        asked.clear(); c.request = lambda method, path, *a, **k: (asked.append(path), {"results": [{"id": "n"}]})[1]
        self.assertEqual(c.bots_for_intent("i1"), [{"id": "n"}]); self.assertEqual(len(asked), 1)   # one lookup otherwise
        self.assertEqual(recall.intent_of({"jarvis_intent": "i0"}), "i0")

    def test_a_bot_scheduled_as_jarvis_is_still_the_bot(self):
        self.assertIn(call.BOT_NAME.replace("Lotus", "Jarvis"), call.BOT_NAMES)


class Portal(unittest.TestCase):
    def test_a_config_from_the_old_portal_gets_the_key(self):
        p = partner.Partner.__new__(partner.Partner); p.key = "jpx_k"
        got = p.fill({"headers": {"Authorization": "Bearer ${JARVIS_PROXY_KEY}"}, "env": ["${LOTUS_PROXY_KEY}"]})
        self.assertEqual(got, {"headers": {"Authorization": "Bearer jpx_k"}, "env": ["jpx_k"]})


class Settings(unittest.TestCase):
    def setUp(self):
        self.d = self.tmp()
        with open(os.path.join(self.d, "jarvis.env"), "w") as f: f.write(OLD_ENV)

    def tmp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); return t.name

    def check(self, d):
        self.assertEqual(read(os.path.join(d, "lotus.env")), NEW_ENV)
        self.assertEqual(os.readlink(os.path.join(d, "jarvis.env")), "lotus.env")   # an old launchd job still reads it
        self.assertEqual(os.stat(os.path.join(d, "lotus.env")).st_mode & 0o777, 0o600)
        env = wizard.read_env(os.path.join(d, "lotus.env"))
        self.assertEqual(wizard.signin_of(env), "codex")                            # still on ChatGPT after the switch
        self.assertEqual(env["LOTUS_CODEX_HOME"], "/data/codex-home")

    def test_python(self):
        self.assertTrue(wizard.migrate_env(self.d)); self.check(self.d)
        self.assertTrue(wizard.migrate_env(self.d)); self.check(self.d)            # once only

    def test_shell_as_a_hosted_lotus_runs_it_on_its_volume(self):
        script = os.path.join(ROOT, "launchd", "migrate-env.sh")
        r = subprocess.run(["sh", script, self.d], capture_output=True, text=True, check=True)
        self.assertIn("is now", r.stdout); self.check(self.d)
        with open(os.path.join(self.d, "lotus.env"), "a") as f: f.write("LOTUS_STT=deepgram\n")   # a later write isn't undone
        subprocess.run(["sh", script, self.d], check=True)
        self.assertIn("LOTUS_STT=deepgram", read(os.path.join(self.d, "lotus.env")))

    def test_nothing_without_jarvis_env_or_with_lotus_env(self):
        e = self.tmp()
        self.assertFalse(wizard.migrate_env(e)); self.assertEqual(os.listdir(e), [])
        with open(os.path.join(self.d, "lotus.env"), "w") as f: f.write("LOTUS_BRAIN=opus\n")
        self.assertTrue(wizard.migrate_env(self.d))
        self.assertEqual(read(os.path.join(self.d, "lotus.env")), "LOTUS_BRAIN=opus\n")

    def test_jobs_starting_together_move_it_once(self):
        """After an update launchd starts several jobs at once, and each of them may move jarvis.env."""
        script = os.path.join(ROOT, "launchd", "migrate-env.sh")
        ps = [subprocess.Popen(["sh", script, self.d], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) for _ in range(8)]
        self.assertEqual([p.wait() for p in ps], [0] * 8, [p.stderr.read() for p in ps])
        for p in ps: p.stderr.close()
        self.check(self.d)
        self.assertEqual(sorted(os.listdir(self.d)), ["jarvis.env", "lotus.env"])       # no temp file or lock left

    def test_hosted_keeps_jarvis_env_for_an_older_image_and_moves_the_log(self):
        os.makedirs(os.path.join(self.d, "logs"))
        with open(os.path.join(self.d, "logs", "jarvis.log"), "w") as f: f.write("10:00:00 heard\n")
        subprocess.run(["sh", os.path.join(ROOT, "launchd", "migrate-env.sh"), self.d, "--keep"], check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(read(os.path.join(self.d, "jarvis.env")), OLD_ENV)            # a rolled-back image still finds it
        self.assertEqual(read(os.path.join(self.d, "lotus.env")), NEW_ENV)
        self.assertEqual(read(os.path.join(self.d, "logs", "lotus.log")), "10:00:00 heard\n")
        self.assertEqual(os.readlink(os.path.join(self.d, "logs", "jarvis.log")), "lotus.log")
        self.assertEqual(wizard.read_env(os.path.join(self.d, "lotus.env"))["LOTUS_BRAIN"], "codex")

    def test_a_jarvis_env_that_cant_be_moved_is_still_read(self):
        with mock.patch.object(wizard, "HERE", self.d), mock.patch.object(wizard, "ENV", os.path.join(self.d, "lotus.env")), \
             mock.patch("subprocess.run", side_effect=OSError("read-only")):
            env = wizard.read_env()
        self.assertEqual((env["LOTUS_BRAIN"], env["LOTUS_WORKERS"]), ("codex", "codex"))

    def test_fly_secrets_named_jarvis_are_read(self):
        line = next(l for l in read(os.path.join(ROOT, "machine", "start.sh")).splitlines(True) if l.startswith("for v in $(env"))
        env = {"PATH": "/usr/bin:/bin", "JARVIS_PROXY_KEY": 'jpx_a b$c"d', "JARVIS_COMPANY": "old", "LOTUS_COMPANY": "new"}
        out = subprocess.run(["sh", "-c", line + 'printf "%s|%s" "$LOTUS_PROXY_KEY" "$LOTUS_COMPANY"'], env=env,
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, 'jpx_a b$c"d|new')


if __name__ == "__main__":
    unittest.main()
