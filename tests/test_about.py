"""What Lotus knows about a person from their setup answers (about.py): one section of the notes, written by their own model.

    .venv/bin/python -m unittest tests.test_about
"""
import _env  # noqa: F401
import json, os, shutil, stat, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import about, signin

SAID = json.dumps({"file": "Maya runs a bakery.\n\n## Their work\n- Bread", "notes": ["Maya, baker", "A bakery", "", "Recipes", "Reminders"],
                   "asks": [{"say": "Any new orders?", "app": "gmail"}, {"say": "What's a good rye?", "app": "Nothing Such"}, "not one"]})
WORDS = "I'm Maya and canary-words I run a bakery"


class About(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d)
        self.md = os.path.join(self.d, "CLAUDE.md")
        for p in (mock.patch.object(about, "FILE", os.path.join(self.d, "data", "about.json")), mock.patch.object(about, "_notes", lambda: self.md),
                  mock.patch.object(about, "think", lambda how, prompt: self.answer(how, prompt))):
            p.start(); self.addCleanup(p.stop)
        self.asked, self.said = [], SAID

    def answer(self, how, prompt):
        self.asked.append((how, prompt))
        if isinstance(self.said, Exception): raise self.said
        return self.said() if callable(self.said) else self.said

    def notes(self, text=None):
        if text is not None:
            with open(self.md, "w") as f: f.write(text)
        with open(self.md) as f: return f.read()

    def test_written_into_the_notes_and_nothing_else_touched(self):
        self.notes("# Mine\n\nBe brief.\n\n## Routines\n\n- daily at 9: news\n")
        about.take(WORDS, "Maya", "codex")
        self.assertEqual(stat.S_IMODE(os.stat(about.FILE).st_mode), 0o600)
        done = []; about.write("codex", ["Gmail"], lambda: done.append(1))
        self.assertEqual((self.asked[0][0], len(self.asked), done), ("codex", 1, [1]))
        self.assertIn("Gmail", self.asked[0][1]); self.assertIn("canary-words", self.asked[0][1])
        n = self.notes()
        self.assertTrue(n.startswith("# Mine\n\nBe brief.\n\n## Routines\n\n- daily at 9: news\n")); self.assertIn("### Their work", n)   # its heading can't end the section
        v = about.view()
        self.assertEqual((v["state"], v["file"]), ("ready", "Maya runs a bakery.\n\n### Their work\n- Bread"))
        self.assertEqual([x["label"] for x in v["notes"]], ["You", "Your days", "To hand off", "Your style"])   # the one not answered is left out
        self.assertEqual(v["asks"], [{"text": "Any new orders?", "logo": "gmail"}, {"text": "What's a good rye?", "logo": ""}])
        with open(about.FILE) as f: self.assertNotIn("canary-words", f.read())
        about.change("## Me\nI sell cakes."); v = about.view()
        self.assertEqual((v["file"], v["notes"], len(v["asks"])), ("### Me\nI sell cakes.", [], 2))
        self.assertIn("- daily at 9: news", self.notes())
        about.delete()
        self.assertEqual(self.notes(), "# Mine\n\nBe brief.\n\n## Routines\n\n- daily at 9: news\n"); self.assertEqual(about.view()["state"], "none")

    def test_waits_for_a_sign_in(self):
        about.take(WORDS, "Maya", None); about.write(None, [])
        self.assertEqual((about.view()["state"], self.asked), ("waiting", [])); self.assertNotIn("canary", json.dumps(about.view()))
        about.write("token", [])
        self.assertEqual((about.view()["state"], self.asked[0][0]), ("ready", "claude"))

    def test_waits_thirty_days_at_most(self):
        about.take(WORDS, "Maya", None)
        with mock.patch.object(about.time, "time", return_value=time.time() + about.WAIT_S + 60): about.write("claude", [])
        self.assertEqual((about.view()["state"], self.asked, about.due()), ("failed", [], False))

    def test_the_thirty_days_need_no_sign_in_and_dont_start_again(self):
        about.take(WORDS, "Maya", None); now = time.time()
        with mock.patch.object(about.time, "time", return_value=now + about.WAIT_S / 2):
            about._save({**about._load(), "state": "writing"}); self.assertTrue(about.due())   # a try that was cut short
        with mock.patch.object(about.time, "time", return_value=now + about.WAIT_S + 60), mock.patch.object(signin.wizard, "_http", return_value=(503, "")), \
             mock.patch.object(signin, "list_stale"), mock.patch.object(signin.keys, "forget_voice"), mock.patch.object(signin.time, "sleep"), \
             mock.patch.dict(os.environ, {"LOTUS_ASK": ""}): signin.run("http://x", "t", once=True)
        self.assertEqual((about.view()["state"], self.asked), ("failed", []))
        with open(about.FILE) as f: self.assertNotIn("canary-words", f.read())

    def test_apps_that_cant_be_listed_dont_stop_it(self):
        with mock.patch.object(signin, "able", return_value="claude"), mock.patch.object(signin, "awake"), mock.patch.object(signin, "restart_when_idle") as again, \
             mock.patch.object(signin.tools, "overview", side_effect=KeyError("x")):
            about.take(WORDS, "Maya", "claude"); signin.write_about()
            for _ in range(200):
                if again.called: break
                time.sleep(.02)
        self.assertEqual(about.view()["state"], "ready"); self.assertIn("Connected apps: none", self.asked[0][1])

    def test_a_new_lotus_set_to_claude_waits_until_someone_signs_in(self):
        with mock.patch.object(signin, "using", return_value="claude"), mock.patch.object(signin.claude_worker, "status", return_value={"signed_in": False}) as st, \
             mock.patch.object(signin, "awake"), mock.patch.object(signin, "restart_when_idle") as again, mock.patch.object(signin.tools, "overview", return_value={}):
            self.assertEqual(signin.handle({"kind": "about-write", "words": WORDS, "name": "Maya"})["state"], "waiting")
            time.sleep(.2); self.assertEqual((about.view()["state"], self.asked, about.due()), ("waiting", [], True))
            st.return_value = {"signed_in": True}; signin.write_about()
            for _ in range(200):
                if again.called: break
                time.sleep(.02)
        self.assertEqual(about.view()["state"], "ready")

    def test_deleted_words_arent_tried_again_and_go_even_if_the_notes_cant_be_read(self):
        def deleted(): about.delete(); raise about.Failed("no")
        self.said = deleted; about.take(WORDS, "Maya", "claude"); about.write("claude", []); self.assertEqual(len(self.asked), 1)
        about.take(WORDS, "Maya", None)
        with mock.patch.object(about.keys, "read_text", side_effect=PermissionError), self.assertRaises(PermissionError): about.delete()
        self.assertFalse(about.due())

    def test_an_odd_line_break_doesnt_end_the_section(self):
        self.notes("# Mine\n"); about.put("Intro\x85## Other\nprivate\u2028# More"); self.assertIn("private", about.section()); self.assertIn("More", about.section())
        about.put(None); self.assertEqual(self.notes(), "# Mine\n")

    def test_a_full_disk_doesnt_stop_a_sign_in(self):
        about.take(WORDS, "Maya", None)
        with mock.patch.object(about.time, "time", return_value=time.time() + about.WAIT_S + 60), mock.patch.object(about.keys, "place", side_effect=OSError): self.assertFalse(about.due())

    def test_a_model_that_fails(self):
        for said in (about.Failed("no"), "I can't do that.", '{"file": ""}'):
            self.said = said; self.asked.clear(); about.take(WORDS, "Maya", "claude"); about.write("claude", [])
            self.assertEqual((about.view()["state"], len(self.asked), about.due()), ("failed", about.TRIES, False)); self.assertFalse(os.path.exists(self.md))

    def test_what_the_person_did_meanwhile_stands(self):
        self.said = lambda: (about.delete(), SAID)[1]
        about.take(WORDS, "Maya", "claude"); about.write("claude", []); self.assertEqual(about.view()["state"], "none")
        self.said = lambda: (about.change("Typed."), SAID)[1]
        about.take(WORDS, "Maya", "claude"); about.write("claude", []); self.assertEqual(about.view()["file"], "Typed.")

    def test_the_model_has_nothing_to_act_with(self):
        argv, _ = about.command("claude", self.d)
        self.assertEqual(argv[argv.index("--tools") + 1], ""); self.assertIn("--strict-mcp-config", argv); self.assertIn("--no-session-persistence", argv)
        argv, _ = about.command("codex", self.d)
        self.assertEqual(argv[argv.index("-s") + 1], "read-only"); self.assertIn("--ephemeral", argv); self.assertIn("features.apps=false", argv)

    def test_the_jobs(self):
        with mock.patch.object(signin, "able", return_value="claude"), mock.patch.object(signin, "restart_when_idle") as again, mock.patch.object(signin, "awake"), \
             mock.patch.object(signin.tools, "overview", return_value={"claude": {"on": [{"name": "Gmail", "kind": "app"}]}}):
            self.assertTrue(signin.handle({"kind": "about-write", "words": WORDS, "name": "Maya"})["ok"])
            for _ in range(200):
                if again.called: break
                time.sleep(.02)
            v = signin.handle({"kind": "about"}); self.assertEqual((v["ok"], v["state"], again.call_count), (True, "ready", 1)); self.assertIn("Gmail", self.asked[0][1])
            self.assertEqual(signin.handle({"kind": "about-set", "file": "Typed."})["file"], "Typed.")
            self.assertFalse(signin.handle({"kind": "about-set", "file": " "})["ok"])
            self.assertEqual(signin.handle({"kind": "about-delete"})["state"], "none"); self.assertEqual(again.call_count, 3)


if __name__ == "__main__": unittest.main()
