"""diagnostics.py: the bundle a Mac sends when the person presses Send diagnostics, and the scrub that keeps secrets and
the room's words out of it. Public code: nothing here may import from support/ (private)."""
import _env  # noqa: F401

import json, os, re, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import diagnostics as bundle   # noqa: E402


def doctor(ok=True):
    return [{"id": "python", "ok": True, "message": "Python 3.12.8, packages installed", "fix": ""},
            {"id": "signin", "ok": ok, "message": "signed in with ChatGPT" if ok else "not signed in",
             "fix": "" if ok else "press Sign in with ChatGPT on the setup page"}]


def a_bundle(**kw):
    return bundle.make(doctor(kw.pop("ok", True)), kw.pop("logs", ["listening on the board (Ctrl-C to stop); conversations end after 30s of silence"]), kw.pop("known", ()),
                       lotus_version="lotus-test", signin="codex-chatgpt",
                       connectors=[{"name": "Gmail", "present": True}, {"name": "Slack", "present": False}], **kw)


class TestBundle(unittest.TestCase):
    def test_every_publish_check_pattern_is_scrubbed(self):
        with open(os.path.join(ROOT, "scripts", "publish_check.py")) as f: src = f.read()
        block = re.search(r"SECRETS = \[(.*?)\n\]", src, re.S).group(1)
        for p in re.findall(r'r"((?:[^"\\]|\\.)*)"|r\'((?:[^\'\\]|\\.)*)\'', block):
            self.assertIn(p[0] or p[1], bundle.SECRET_PATTERNS)

    def test_scrub(self):
        s = bundle.scrub
        self.assertEqual(s("token sk-ant-oat01-" + "a" * 40), "token <secret>")
        self.assertEqual(s("GET /board?key=abc123def&x=1"), "GET /board?key=<secret>&x=1")
        self.assertNotIn("abcdefgh12345678", s("Authorization: Bearer abcdefgh12345678"))
        self.assertEqual(s("LOTUS_BOARD_KEY=hunter2hunter2"), "LOTUS_BOARD_KEY=<secret>")
        self.assertEqual(s('{"password": "hunter2hunter2"}'), '{"password": "<secret>"}')
        self.assertEqual(s("the board key is plainword99", known=["plainword99"]), "the board key is <secret>")
        self.assertEqual(s("write to ana@acme.com"), "write to <email>")
        self.assertEqual(s("write to ana@acme.com", emails=False), "write to ana@acme.com")
        self.assertEqual(s('File "/Users/ana/lotus/x.py"'), 'File "/Users/<user>/lotus/x.py"')
        self.assertEqual(s("Python 3.12.8, 3 checks"), "Python 3.12.8, 3 checks")   # ordinary text is left alone

    def test_room_words_are_removed(self):
        lines = ["10:02:03 Ana    email Ben the deck about Acme   [0.61/0.12, 2.1s]  (0.9s after the pause)",
                 "10:02:05 Unknown who is that   [0.31/0.02, 1.0s]",
                 "         LOTUS SAID: Ana, emailing Ben now",
                 "         -> worker (opus): Email Ben",
                 "            brief: Send Ben the Acme deck.",
                 "Subject: the Acme deck",
                 "         (worker done: sent the email about Acme)",
                 "         (call start: Acme pricing, 10:00-10:30, Ana, Priya)",
                 "         (call Standup: quiet for it: Ana asked)",
                 "         (Guest 2 is Ana Lopez from now on, remembered)",
                 "         (call standup with ana: quiet for it: she asked)",
                 "ValueError: could not parse what Ben said about Acme",
                 "10:05:00 recall: bot joined Acme pricing with Priya",
                 "an unknown print about the Acme deal",
                 "         (session error: RuntimeError: boom)",
                 "the board is selling to Acme",              # a brief's next line that starts like a fixed message
                 "listening on the board (Ctrl-C to stop); conversations end after 30s of silence"]
        out = bundle.redact_room(lines)
        joined = "\n".join(out)
        for word in ("Ben", "Acme", "deck", "Priya", "Standup", "deal", "Lopez", "standup", "parse"): self.assertNotIn(word, joined)
        self.assertEqual(out[0], "10:02:03 [a line was heard: named, 6 words, 0.61/0.12, 2.1s] (0.9s after the pause)")
        self.assertIn("[1 line removed]", out)                       # fails closed on a print it doesn't know
        self.assertIn("         (session error: RuntimeError [1 word removed])", out)   # the error's kind stays
        self.assertIn("ValueError: [8 words removed]", out)
        self.assertTrue(out[1].startswith("10:02:05 [a line was heard: Unknown"))

        self.assertEqual(out[-1], "listening on the board (Ctrl-C to stop); conversations end after 30s of silence")

    def test_make_and_validate(self):
        b = a_bundle(ok=False, logs=[f"10:00:00 service: line {i}" for i in range(500)] + ["10:00:01 service: key=s3cr3tvalue1"],
                     known=["s3cr3tvalue1"])
        self.assertEqual(len(b["logs"]), bundle.LOG_LINES)
        self.assertNotIn("s3cr3tvalue1", json.dumps(b))
        again, errors = bundle.validate(json.loads(json.dumps(b)))
        self.assertEqual(errors, []); self.assertEqual(again["doctor"], b["doctor"]); self.assertEqual(again["logs"], b["logs"])
        self.assertIn("FAILING signin: not signed in", bundle.summary(b))
        self.assertIn("Slack no", bundle.summary(b))

    def test_paste_round_trip(self):
        b = a_bundle(ok=False)
        pasted = "here you go\n```\n" + bundle.to_text(b) + "\n```\nthanks"
        self.assertEqual(bundle.from_text(pasted), b)
        self.assertIsNone(bundle.from_text("no bundle here {}"))
        self.assertIsNone(bundle.from_text(bundle.MARK + " v1 {not json"))
        self.assertIsNone(bundle.from_text(bundle.MARK + ' v1 {"schema": 2}'))
        self.assertIsNone(bundle.from_text(bundle.MARK + ' {"schema":1,"x":' + "[" * 50000 + "]" * 50000 + "}"))   # no RecursionError

    def test_validate_refuses(self):
        self.assertTrue(bundle.validate([])[1])
        self.assertTrue(bundle.validate({"schema": 2, "doctor": []})[1])
        b = bundle.make([], [], ["dtk_AbCdEf12345"], lotus_version="x", signin="none",
                        service={"device": "dtk_AbCdEf12345", "url": "http://localhost:1/?s=dtk_AbCdEf12345"})
        self.assertNotIn("dtk_AbCdEf12345", json.dumps(b))   # known secrets come out of every field
        with self.assertRaises(ValueError): bundle.make([], [], lotus_version="x", signin="password")
        with self.assertRaises(ValueError): bundle.make([{"ok": True}], [], lotus_version="x", signin="none")

    def test_validate_reads_a_newer_mac(self):
        self.assertIsNone(bundle.validate({"schema": 1, "doctor": [{"id": "a", "ok": 0}]})[0]["doctor"][0]["ok"])
        b, errors = bundle.validate({"schema": 1, "signin": "gemini-login", "doctor": [{"ok": True}, {"id": "new", "ok": "?"}],
                                     "logs": ["a", 3], "extra": "ignored"})
        self.assertEqual(errors, [])
        self.assertEqual((b["signin"], b["doctor"], b["logs"]), ("gemini-login", [{"id": "new", "ok": None, "message": "", "fix": ""}], ["a"]))
        self.assertTrue(bundle.validate({"schema": 1, "doctor": [], "signin": "none", "logs": ["x" * 300_000]})[1])

    def test_server_scrubs_a_careless_sender(self):
        raw = {"schema": 1, "doctor": [{"id": "claude", "ok": False, "message": "key sk-ant-api03-" + "b" * 40 + " refused"}],
               "signin": "api-key", "logs": ["GROQ_API_KEY=gsk_" + "c" * 30], "service": {"token": "Bearer " + "d" * 30}}
        b, errors = bundle.validate(raw)
        self.assertEqual(errors, [])
        for c in "bcd": self.assertNotIn(c * 8, json.dumps(b))



if __name__ == "__main__":
    unittest.main()
