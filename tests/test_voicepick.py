"""Choosing Lotus's voice (voicepick.py, listener.Voice, signin.py's jobs): a hosted Lotus speaks as Skylar until its person picks
another; a switch is heard from the next reply, never mid-reply; the account page can show why a hosted voice failed.
No model, voice or network:

    .venv/bin/python -m unittest discover -s tests -p test_voicepick.py
"""
import importlib.util, _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, concurrent.futures, json, os, sys, time, types, unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import keys, listener, signin, tts, visits, voicepick
from test_keys import Tmp

BASE, TOKEN = "https://id.example", "lotus_dev_made-up-voice-canary"
HOSTED = {"LOTUS_TOOLS_HOME": "/nowhere", "LOTUS_ID_URL": BASE + "/", "LOTUS_TTS": ""}


class Choice(Tmp):
    """On a hosted, paired machine, unless a test says otherwise."""
    def setUp(self):
        super().setUp()
        self.device = {"token": TOKEN}
        for p in (*(mock.patch.object(voicepick, n, os.path.join(self.d, n + ".json")) for n in ("FILE", "STATUS")),
                  mock.patch.dict(os.environ, HOSTED), mock.patch.object(voicepick.wizard, "device", lambda: self.device)):
            p.start(); self.addCleanup(p.stop)

    def job(self, kind, **kw): return signin.handle({"kind": kind, **kw})

    def own_machine(self):
        """From here on, a Lotus someone runs themselves: the free voices are the ones to pick."""
        p = mock.patch.dict(os.environ, {"LOTUS_TOOLS_HOME": ""}); p.start(); self.addCleanup(p.stop)

    def file(self, text):
        with open(voicepick.FILE, "w") as f: f.write(text)


class Picking(Choice):
    def test_everyone_starts_as_skylar_and_can_switch(self):
        v = self.job("voice")
        self.assertEqual((v["current"], v["free"], v["picked"], v["problem"]), ("skylar", None, False, None))   # hosted: nothing stands in (no Pocket)
        self.assertEqual([x["id"] for x in v["voices"]], ["skylar", "joseph"])
        self.assertNotIn(TOKEN, json.dumps(v))
        for voice in ("joseph", "skylar"):
            self.assertEqual(self.job("voice-set", voice=voice)["current"], voice); v = self.job("voice")
            self.assertEqual((v["current"], v["free"], v["picked"]), (voice, None, True))
        for gone in ("nobody", "nora", "", *(x["id"] for x in voicepick.FREE)): self.assertEqual(self.job("voice-set", voice=gone), {"ok": False, "error": "Lotus doesn't have that voice."})
        self.assertEqual(self.job("voice")["current"], "skylar")

    def test_a_choice_from_before_lotus_had_its_own(self):
        for text, current, picked in (('{"free": "george", "own": null}', "skylar", False), ('{"free": "alba", "own": null}', "skylar", False),   # everyone moves
                                      ('{"free": "george", "own": "skylar"}', "skylar", True),                  # theirs, now without a key
                                      ('{"free": "george", "own": "nora"}', "skylar", False), ('{"free": null, "own": "nora"}', "skylar", False),   # gone
                                      ('{"free": null, "own": null}', "skylar", False)):
            self.file(text); v = self.job("voice"); self.assertEqual((v["current"], v["picked"]), (current, picked), text)

    def test_a_broken_file_is_nothing_picked(self):
        for bad in ("{", "[]", '{"free": 3, "own": ["x"]}', '{"free": "skylar"}', '{"own": "alba"}'):
            self.file(bad); v = self.job("voice"); self.assertEqual((v["current"], v["picked"]), ("skylar", False), bad)

    def test_only_a_hosted_paired_lotus_has_them(self):
        """Someone's own Mac, one that isn't paired, or a host with another voice service: the free voices, as ever."""
        self.job("voice-set", voice="joseph")
        for env, device in (({"LOTUS_TOOLS_HOME": ""}, self.device), ({"LOTUS_ID_URL": ""}, self.device), ({"LOTUS_TTS": "fish"}, self.device), ({}, {})):
            with mock.patch.dict(os.environ, env), mock.patch.object(voicepick.wizard, "device", lambda: device):
                v = self.job("voice"); self.assertEqual((v["current"], v["picked"]), ("alba", False))
                self.assertEqual([x["id"] for x in v["voices"]], [x["id"] for x in voicepick.FREE])
                self.assertIn("doesn't have that voice", self.job("voice-set", voice="skylar")["error"])
        self.assertEqual(self.job("voice")["current"], "joseph")


class OldKey(Choice):
    """A Cartesia key someone saved for the voice before Dec 2026."""
    def test_its_emptied_at_start_and_never_becomes_a_workers(self):
        with open(keys.VOICE_FILE, "w") as f: json.dump({"key": "made-up-old-key"}, f)
        class Stop(Exception): pass
        with mock.patch.object(signin, "list_stale", side_effect=Stop), self.assertRaises(Stop): signin.run(BASE, TOKEN)
        with open(keys.VOICE_FILE) as f: self.assertEqual(json.load(f), {})
        at = os.stat(keys.VOICE_FILE).st_mtime_ns; keys.forget_voice(); self.assertEqual(os.stat(keys.VOICE_FILE).st_mtime_ns, at)   # once
        os.remove(keys.VOICE_FILE); keys.forget_voice(); self.assertFalse(os.path.exists(keys.VOICE_FILE))
        out = self.job("key-set", connection="lotus-voice", fields={"LOTUS_VOICE_KEY": "made-up-old-key"}, via="account")   # a page still open
        self.assertFalse(out["ok"]); self.assertEqual(keys.names(), {})

    def test_one_that_wont_empty_doesnt_stop_sign_in(self):
        """A full disk: signing in, tools and keys still work from the account page. The log has no key."""
        with open(keys.VOICE_FILE, "w") as f: json.dump({"key": "made-up-old-key"}, f)
        class Stop(Exception): pass
        with mock.patch.object(keys, "write", side_effect=OSError(28, "No space left")), mock.patch("builtins.print") as said, \
             mock.patch.object(signin, "list_stale", side_effect=Stop), self.assertRaises(Stop): signin.run(BASE, TOKEN)
        self.assertEqual([c.args[0] for c in said.call_args_list], ["signin: the old voice key wasn't emptied (OSError)"])


class Speaking(Choice):
    """listener.Voice with a stand-in for Pocket on self-hosted machines."""
    def setUp(self):
        super().setUp()
        self.made, self.sent, self.refuse = [], [], {}
        def stream(p, text, sr, stop=None):
            self.sent.append((p.base, p.secret, p.voice, text))
            if self.refuse.get("status"): raise tts.Refused("lotus", self.refuse["status"])
            yield np.zeros(1920, np.float32)
        p = mock.patch.object(tts.Lotus, "stream", stream); p.start(); self.addCleanup(p.stop)
        p = mock.patch("builtins.print", lambda *a, **k: None); p.start(); self.addCleanup(p.stop)

    def voice(self, load=None):
        v = object.__new__(listener.Voice)
        def generate(state, piece, stop=None):
            self.made.append((state, piece)); return [types.SimpleNamespace(numpy=lambda: np.zeros(1920, np.float32))]
        v.model = None if keys.hosted() else types.SimpleNamespace(get_state_for_audio_prompt=load or (lambda n: n), generate_audio_stream=generate)
        v.name = v.state = "alba"; v.sr, v.lost, v.gen = 24000, set(), 0
        v.made = concurrent.futures.ThreadPoolExecutor(1)
        self.addCleanup(v.made.shutdown)
        if v.model is not None:
            v.loader = concurrent.futures.ThreadPoolExecutor(1)
            self.addCleanup(v.loader.shutdown)
        return v

    def say(self, v, piece, parts=None):
        q = v.make(piece, parts)
        chunks = []
        while (chunk := q.get(timeout=5)) is not None: chunks.append(chunk)
        return chunks

    def test_a_switch_is_heard_from_the_next_reply_never_mid_reply(self):
        self.own_machine(); self.job("voice-set", voice="alba"); v, reply = self.voice(), listener.Parts()
        self.say(v, "One.", reply); self.job("voice-set", voice="stuart"); self.say(v, "Two.", reply)
        self.say(v, "Three.", listener.Parts())
        self.assertEqual(self.made, [("alba", "One."), ("alba", "Two."), ("stuart_bell", "Three.")])

    def test_lotuss_own_voice_through_lotus_id(self):
        v = self.voice(); self.say(v, "Hi.", listener.Parts())                           # nothing picked
        self.job("voice-set", voice="joseph"); self.say(v, "Hi again.", listener.Parts()); http = v.own.p.http
        self.device = {"token": TOKEN + "-2"}; self.say(v, "Paired again.", listener.Parts()); self.assertIs(v.own.p.http, http)
        self.assertEqual(self.sent, [(BASE, TOKEN, "skylar", "Hi."), (BASE, TOKEN, "joseph", "Hi again."), (BASE, TOKEN + "-2", "joseph", "Paired again.")])
        self.assertEqual(self.made, [])

    def test_the_hosted_voice_is_silent_on_failure_and_the_page_says_why(self):
        v = self.voice()
        for voice in ("skylar", "joseph"):
            self.job("voice-set", voice=voice)
            for status, words, replies in ((402, "used up this voice for the month", 1), (503, "isn't available", 1), (429, "too much at once", 3), (502, "didn't answer properly", 3)):
                self.refuse["status"], self.made[:] = status, []
                if v.own: v.own.until = v.own.missed = 0
                voicepick.note(None)
                for i in range(replies):
                    self.assertIsNone(self.job("voice")["problem"])   # a blip is nothing to say on the page
                    self.assertEqual(self.say(v, "Hello.", listener.Parts()), [])
                self.assertIn(words, self.job("voice")["problem"]["words"])
        self.own_machine(); self.assertIsNone(self.job("voice-set", voice="mary")["problem"])   # nothing is wrong with a free voice

    def test_it_goes_back_by_itself_when_the_month_turns(self):
        v = self.voice(); self.refuse["status"] = 402
        self.say(v, "One.", listener.Parts()); self.say(v, "Two.", listener.Parts()); self.assertEqual(len(self.sent), 1)   # left alone a minute
        v.own.until = 0; self.say(v, "Three.", listener.Parts()); self.assertEqual(len(self.sent), 2)                          # tried again, still none
        self.refuse.clear(); v.own.until = 0; self.made.clear(); self.say(v, "Four.", listener.Parts())
        self.assertEqual(self.made, []); self.assertIsNone(self.job("voice")["problem"]); self.assertEqual(self.job("voice")["current"], "skylar")

    def test_a_calls_reply_keeps_its_voice_too(self):
        import call
        self.own_machine(); self.job("voice-set", voice="alba"); v = self.voice(); said = call.Reply(1, 0).parts
        self.say(v, "One.", said); self.job("voice-set", voice="jane"); self.say(v, "Two.", said)
        self.assertEqual([n for n, _ in self.made], ["alba", "alba"])

    def visitor(self, v, text, **speak):
        """A visitor's Lotus says `text` in this room, over its link."""
        room = types.SimpleNamespace(mouth=v, voiced=[], later=lambda f, *a: None, cut_after=0, looked=False, spoke_at=0)
        visit = visits.Visit(types.SimpleNamespace(room=room), "Theo", "p-theo")
        async def go():
            for b in ({"t": "speak", "s": 1, **speak}, {"t": "part", "s": 1, "text": text}, {"t": "done", "s": 1}): await visit.body(b)
        asyncio.run(go()); v.made.submit(lambda: None).result(5)

    def test_a_room_keeps_one_voice_whoevers_lotus_answers(self):
        """A visitor's own Lotus once answered in someone else's room, and the voice changed halfway through the talk."""
        self.job("voice-set", voice="joseph"); v = self.voice()
        self.say(v, "Mine.", listener.Parts()); self.visitor(v, "Your 3 pm moved.", ours=True)
        self.say(v, "Said later.", listener.Room.whole(types.SimpleNamespace(mouth=v), "", guest=True, ours=True))   # what the room owes them
        self.assertEqual([(x[2], x[3]) for x in self.sent], [("joseph", "Mine."), ("joseph", "Your 3 pm moved."), ("joseph", "Said later.")])
        self.assertEqual(self.made, [])

    def test_a_visitor_with_a_free_voice_at_home_is_never_sent_anywhere(self):
        v = self.voice()
        self.visitor(v, "One.", ours=False); self.visitor(v, "Two."); self.visitor(v, "Three.", ours="yes")   # it says so; an older Lotus; nonsense
        self.assertEqual((self.sent, self.made), ([], []))
        self.own_machine(); self.job("voice-set", voice="mary"); self.visitor(self.voice(), "Four.", ours=True)
        self.assertEqual((self.sent, self.made[-1]), ([], ("mary", "Four.")))

    def test_a_free_voice_picked_while_an_answer_waits_counts(self):
        visit, owed = object.__new__(visits.Visit), listener.Owed("Theo", None, "Your 3 pm moved.", "c1", ours=True)
        room = types.SimpleNamespace(cut_after=9, spoke_on=None, silenced=lambda: False, hushed=0, conv="c1", owed=[owed])
        visit.__dict__.update(room=room, telling=None, speeches={}, id=1, conv="c1", name="Theo"); owed.by = visit
        for ours in (True, False, True):   # once free, it stays free
            parts = listener.Parts(); parts.guest, parts.ours = True, ours
            self.assertIs(asyncio.run(visit.owes([parts, ["Your 3 pm moved."], 0, True], "held", (1, 2), 1.0)), owed)
            if not ours: self.assertFalse(owed.ours)
        self.assertFalse(owed.ours)

    def test_a_visitors_words_never_go_to_the_hosts_own_service(self):
        v = self.voice(); v.hosted = mock.Mock()
        with mock.patch.dict(os.environ, {"LOTUS_TTS": "cartesia"}): self.visitor(v, "One.", ours=True)
        v.hosted.say.assert_not_called(); self.assertEqual(self.made, [])

    def test_a_visiting_lotus_says_which_kind_it_has(self):
        for voice, ours in (("skylar", True), ("mary", False)):
            if not ours: self.own_machine()
            self.assertEqual(self.job("voice-set", voice=voice)["current"], voice); sent = []
            async def go():
                a = object.__new__(visits.Away); a.open, a.n, a.waiting, a.owing = True, 0, {}, {}
                def send(b):
                    sent.append(b)
                    if b["t"] == "done": a.waiting[b["s"]].set_result({"heard": "held"})
                a.send = send; return await a.speak(a.whole("Hi."))
            self.assertEqual(asyncio.run(go()), "held"); self.assertIs(sent[0]["ours"], ours)

    def test_a_voice_that_wont_load_leaves_the_one_before(self):
        def load(name):
            if name == "mary": raise OSError("not on this machine")
            if name == "george": time.sleep(1.5)
            return name
        self.own_machine(); v = self.voice(load)
        for pick in ("mary", "george"):
            self.job("voice-set", voice=pick); t = time.time(); self.say(v, pick, listener.Parts()); self.assertLess(time.time() - t, 1.4)
        self.assertEqual(self.made, [("alba", "mary"), ("alba", "george")])


class Lists(unittest.TestCase):
    def test_hosted_image_skips_pocket_and_torch(self):
        path = os.path.join(ROOT, "cloud", "Dockerfile")
        if not os.path.exists(path): self.skipTest("cloud/ isn't in the public copy")
        with open(path) as f: dockerfile = f.read()
        self.assertIn("grep -v '^pocket-tts==' requirements.txt", dockerfile)
        self.assertNotRegex(dockerfile, r"\bpip install[^\n]*\btorch\b|\bpocket_tts\b|\bHF_HOME\b")

    @unittest.skipUnless(importlib.util.find_spec("pocket_tts"), "needs pocket_tts (not on CI)")
    def test_pocket_has_them_and_none_is_non_commercial(self):
        from pocket_tts.utils.utils import _ORIGINS_OF_PREDEFINED_VOICES as have
        for v in voicepick.FREE: self.assertRegex(have[v["pocket"]], r"/(alba-mackenna|vctk|voice-zero)/", v["id"])

    def test_lotus_id_has_lotuss_own(self):
        try: from lotusid import speech
        except ImportError: self.skipTest("lotusid/ isn't in the public copy")
        self.assertEqual([v["id"] for v in voicepick.OURS], list(speech.VOICES)); self.assertEqual(tts.Lotus.DEFAULT_VOICE, voicepick.OURS[0]["id"])
        self.assertEqual(len(voicepick.BY_ID), len(voicepick.FREE) + len(voicepick.OURS))
        for v in voicepick.OURS: self.assertIn("pocket", voicepick.BY_ID[v["behind"]])


if __name__ == "__main__":
    unittest.main()
