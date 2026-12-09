"""Stopping for someone who is talking: the count that starts when Lotus does, the last look over Wi-Fi, the 1 s pause
before a held reply, Groq's requests-left warning and the watchdog's check of it (the Nov 18 audit of the Fly machine's
recordings and logs: logs/eval/fly-audit-20261118). Needs the Lotus venv; no model, board or network:

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, collections, io, json, os, sys, tempfile, time, types, unittest
from contextlib import redirect_stdout
from unittest import mock
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "launchd"))
import listen, listener
from test_speed import room, FakeSession

FRAME = np.zeros(listen.FRAME, np.int16)


def ears(wifi=True):
    """A Listener with a scripted VAD and a room that only records talked_over: feed() as it runs live, no models."""
    lis = object.__new__(listen.Listener)
    lis.script = []                                            # the VAD's answers, one per frame
    lis.vad = types.SimpleNamespace(is_speech=lambda f: lis.script.pop(0))
    lis.n, lis.words, lis.voice, lis.quiet, lis.heard = 0, [], [], 0, 0
    lis.over, lis.over_at, lis.over_done = 0, None, False
    lis.pre, lis.rest0, lis.rest1 = collections.deque(maxlen=25), np.zeros(0, np.int16), np.zeros(0, np.int16)
    lis.lookahead, lis.ahead, lis.queued, lis.last_end = False, None, collections.deque(), None
    lis.utterance = lambda w, v: None
    lis.stops = []
    lis.room = types.SimpleNamespace(speaking=False, spoke_at=0.0, voice_at=0.0, transcribing=False,
                                     mouth=types.SimpleNamespace(t_first=None, board=object() if wifi else None),
                                     talked_over=lambda look=False: lis.stops.append(look) or not lis.ignore)
    lis.ignore = False                                         # True: Room.talked_over ignores it (the echo window)
    return lis


def hear(lis, pattern):
    """Feeds frames: 'S' speech, '.' silence (32 ms each)."""
    lis.script = [c == "S" for c in pattern]
    lis.feed(np.tile(FRAME, len(pattern)), np.tile(FRAME, len(pattern)))


def begin(lis, audio_ago=None):
    """Lotus starts a reply; its first audio was made `audio_ago` s ago (None: not yet)."""
    lis.room.speaking, lis.room.spoke_at = True, time.time()
    lis.room.mouth.t_first = None if audio_ago is None else time.time() - audio_ago


class TalkOver(unittest.TestCase):
    def test_counts_from_when_lotus_began_not_from_the_utterances_start(self):
        # Lena was 67 speech frames into a sentence, paused 0.4 s, and went on as Lotus began. The old
        # test (the utterance's 9th speech frame falling while Lotus speaks) could no longer be met: 7.8 s over her.
        lis = ears(wifi=False)
        hear(lis, "S" * 60 + "." * 13)                         # a sentence, then a 0.4 s breath: the utterance is still open
        begin(lis, audio_ago=0)
        hear(lis, "S" * 8); self.assertEqual(lis.stops, [])    # under 0.3 s
        hear(lis, "S"); self.assertEqual(lis.stops, [False])   # 0.3 s since Lotus began
        hear(lis, "S" * 20); self.assertEqual(lis.stops, [False])   # once

    def test_nothing_while_lotus_is_silent_and_each_reply_starts_over(self):
        lis = ears(wifi=False)
        hear(lis, "S" * 30); self.assertEqual(lis.stops, [])
        begin(lis, audio_ago=0); hear(lis, "S" * 5); lis.room.speaking = False
        time.sleep(0.01); begin(lis, audio_ago=0)              # the next reply: the 5 frames over the last don't count
        hear(lis, "S" * 8); self.assertEqual(lis.stops, [])
        hear(lis, "S"); self.assertEqual(lis.stops, [False])

    def test_last_look_over_wifi_stops_at_a_few_frames(self):
        # Lotus's voice is in the room ~0.4 s after it starts sending: speech in that stretch is someone who went on
        # after a breath. Before any audio is made it counts too.
        for ago in (None, 0.0, 0.3):
            lis = ears(); hear(lis, "S" * 40 + "." * 13); begin(lis, audio_ago=ago)
            hear(lis, "S" * 3); self.assertEqual(lis.stops, [], ago)
            hear(lis, "S"); self.assertEqual(lis.stops, [True], ago)

    def test_after_the_look_it_takes_the_usual_0_3_s(self):
        lis = ears(); begin(lis, audio_ago=listen.LOOK + 0.5)
        hear(lis, "S" * 8); self.assertEqual(lis.stops, [])    # a cough mid-reply doesn't stop it
        hear(lis, "S"); self.assertEqual(lis.stops, [False])

    def test_ignored_in_the_echo_window_it_can_still_stop_later_in_the_reply(self):
        lis = ears(wifi=False); begin(lis, audio_ago=0); lis.ignore = True
        hear(lis, "S" * 9); self.assertEqual(lis.stops, [False])        # ignored: the board is re-learning its echo
        lis.ignore = False
        hear(lis, "S" * 8); self.assertEqual(lis.stops, [False])
        hear(lis, "S"); self.assertEqual(lis.stops, [False, False])     # 0.3 s more, and this time it stops

    def test_no_last_look_on_the_usb_board(self):
        lis = ears(wifi=False); begin(lis, audio_ago=0)        # its voice is heard at once: only 0.3 s over it stops it
        hear(lis, "S" * 8); self.assertEqual(lis.stops, [])


class Looked(unittest.TestCase):
    def test_a_reply_stopped_in_the_look_is_marked_and_logged(self):
        r = room(); r.speaking, r.loop = True, types.SimpleNamespace(call_soon_threadsafe=lambda f, *a: f(*a))
        r.session, stopped = FakeSession(), []
        r.mouth, r.parts = types.SimpleNamespace(stop=types.SimpleNamespace(set=lambda: stopped.append(1))), listener.Parts()
        with redirect_stdout(io.StringIO()): r.talked_over(look=True)
        self.assertTrue(r.looked); self.assertEqual((stopped, r.parts.cut), ([1], True))
        self.assertEqual(r.session.events, [("talked_over", {"look": True})])
        r.looked = False
        with redirect_stdout(io.StringIO()): r.talked_over()
        self.assertFalse(r.looked); self.assertEqual(r.session.events[-1], ("talked_over", {}))

    def test_speak_clears_the_last_replys_look_and_first_audio(self):
        r = room(); r.voice_at, r.looked = time.time() - 5, True
        order = []                                             # `stop` is cleared before `speaking` is set, not by the voice's thread
        r.mouth = types.SimpleNamespace(t_first=123.0, play=lambda parts: order.append("play") or True,
                                        stop=types.SimpleNamespace(clear=lambda: order.append(("clear", r.speaking))))
        with redirect_stdout(io.StringIO()): self.assertEqual(asyncio.run(r.speak(None)), "said")
        self.assertFalse(r.looked); self.assertIsNone(r.mouth.t_first)
        self.assertEqual(order, [("clear", False), "play"])


class HeldReply(unittest.TestCase):
    def test_a_held_reply_waits_for_the_utterance_to_end(self):
        # at 0.7 s the asker's words were still an open utterance (it ends at 0.8 s): clear() couldn't see them
        self.assertGreater(listener.MUST_PAUSE_S, listen.HANG)
        r = room(); r.voice_at = time.time() - 0.8
        t0 = time.time(); self.assertTrue(asyncio.run(r.clear("Maya")))
        self.assertGreaterEqual(time.time() - t0, listener.MUST_PAUSE_S - 0.8 - 0.05)


def groq_listener(case):
    """A Listener on Groq alone, its logs/ in a temporary folder that `case` cleans up; no models, no network."""
    d = tempfile.TemporaryDirectory(); os.makedirs(os.path.join(d.name, "logs")); case.addCleanup(d.cleanup)
    here = mock.patch.object(listen, "HERE", d.name); here.start(); case.addCleanup(here.stop)
    lis = object.__new__(listen.Listener); lis.groq, lis.whisper, lis.order = "key", None, ["groq"]
    lis.said, lis.room = [], types.SimpleNamespace(mute_level=lambda: None)
    return lis, d.name


def watchdog_checks(g):
    """machine/fly_watchdog.py's checks with logs/groq.json holding `g` (None: no file)."""
    sys.path.insert(0, os.path.join(ROOT, "machine")); import fly_watchdog as w
    with tempfile.TemporaryDirectory() as d:
        if g is not None:
            with open(os.path.join(d, "groq.json"), "w") as f: json.dump(g, f)
        with mock.patch.object(w, "LOGS", d), mock.patch.dict(os.environ, {"LOTUS_HOME": d}):   # its disk check reads the volume
            return w.checks(time.time())


class GroqBudget(unittest.TestCase):
    T, V = listen.GROQ_MODELS

    def setUp(self): self.lis, self.home = groq_listener(self)
    def left(self, model, n): self.lis.groq_budget(model, {"x-ratelimit-remaining-requests": str(n), "x-ratelimit-limit-requests": "2000"})

    def test_warns_under_a_tenth_across_the_models_and_not_again_for_ten_minutes(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.left(self.T, 35); self.assertEqual(out.getvalue(), "")        # the other model hasn't answered yet: unknown
            self.left(self.V, 1900); self.assertEqual(out.getvalue(), "")      # 1,935 of 4,000
            self.left(self.V, 300); self.left(self.V, 299)
        self.assertEqual(out.getvalue().count("335 of the day's 4000 requests left"), 1); self.assertNotIn("334 of", out.getvalue())
        self.lis.groq_budget(self.T, {})                                       # no headers: what it knew stands
        self.assertEqual(self.lis.groq_left, {self.T: 35, self.V: 299})

    def test_turbo_until_a_quarter_is_left_then_whichever_has_more(self):
        self.assertEqual(self.lis.groq_order()[0], self.T)                     # nothing known yet
        self.left(self.T, 600); self.assertEqual(self.lis.groq_order(), [self.T, self.V])
        self.left(self.T, 400); self.assertEqual(self.lis.groq_order(), [self.V, self.T])    # large-v3 unknown counts as full
        self.left(self.V, 300); self.assertEqual(self.lis.groq_order(), [self.T, self.V])
        self.left(self.T, 100); self.assertEqual(self.lis.groq_order(), [self.V, self.T])

    def test_a_count_last_seen_low_refills_with_time(self):
        # Lotus hears a model's count only from that model's answers: turbo, last seen at 400, isn't asked again while
        # large-v3 has more, so its number would never move. Six hours on it has refilled 500 and is first again.
        self.left(self.T, 400); self.left(self.V, 1500); self.assertEqual(self.lis.groq_order()[0], self.V)
        self.lis.groq_seen[self.T] -= 6 * 3600
        self.assertAlmostEqual(self.lis.groq_now(self.T), 900, delta=2); self.assertEqual(self.lis.groq_order()[0], self.T)
        self.lis.groq_seen[self.T] -= 48 * 3600; self.assertEqual(self.lis.groq_now(self.T), 2000)   # never past its day

    def test_a_model_that_refused_goes_last_until_its_wait_is_over(self):
        self.left(self.T, 1900)
        self.lis.groq_out(self.T, {"retry-after": "3"}); self.assertEqual(self.lis.groq_order(), [self.V, self.T])
        self.lis.groq_wait[self.T] = time.time() - 1; self.assertEqual(self.lis.groq_order(), [self.T, self.V])
        self.lis.groq_out(self.T, {"retry-after": "86400"}); self.assertLessEqual(self.lis.groq_wait[self.T] - time.time(), 60)   # never out for longer than a minute

    def test_a_429_goes_to_the_other_model_and_a_timeout_does_not(self):
        import urllib.error
        asked = []
        def groq(w, prompt, model):
            asked.append(model)
            if model == self.T: raise urllib.error.HTTPError("u", 429, "Too Many Requests", {"retry-after": "30"}, None)
            return {"segments": [{"text": "ok"}]}
        self.lis.groq_transcribe = groq
        with redirect_stdout(io.StringIO()): self.assertEqual(self.lis.transcribe(None), {"segments": [{"text": "ok"}]})
        self.assertEqual(asked, [self.T, self.V]); self.assertEqual(self.lis.groq_order()[0], self.V)
        asked.clear(); self.lis.groq_wait = {}
        def slow(w, prompt, model): asked.append(model); raise TimeoutError("timed out")
        self.lis.groq_transcribe = slow; out = io.StringIO()
        with redirect_stdout(out): self.assertEqual(self.lis.transcribe(None), {"segments": []})
        self.assertEqual(asked, [self.T]); self.assertIn("utterance dropped", out.getvalue())

    def test_both_out_drops_the_utterance_and_says_so(self):
        import urllib.error
        def groq(w, prompt, model): raise urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None)
        self.lis.groq_transcribe = groq; out = io.StringIO()
        with redirect_stdout(out): self.assertEqual(self.lis.transcribe(None), {"segments": []})
        self.assertIn("429", out.getvalue())
        self.assertEqual(json.load(open(os.path.join(self.home, "logs", "groq.json")))["fails"], 1)

    def test_the_status_file_carries_what_is_left(self):
        self.left(self.T, 35); self.left(self.V, 1900)
        self.lis.groq_status(None)                             # the first answer: written
        g = json.load(open(os.path.join(self.home, "logs", "groq.json")))
        self.assertEqual((g["fails"], g["left"], g["limit"], g["models"]), (0, 1935, 4000, {self.T: 35, self.V: 1900}))
        os.remove(os.path.join(self.home, "logs", "groq.json"))
        self.lis.groq_status(None)                             # within the minute, nothing failing: not rewritten
        self.assertFalse(os.path.exists(os.path.join(self.home, "logs", "groq.json")))
        self.lis.groq_status(RuntimeError("HTTP Error 429"))
        self.assertEqual(json.load(open(os.path.join(self.home, "logs", "groq.json")))["fails"], 1)


class WatchdogGroqLeft(unittest.TestCase):
    def check(self, g): return watchdog_checks(g)["groq_left"]

    def test_alarms_only_on_a_fresh_low_count(self):
        now = time.time()
        self.assertTrue(self.check(None)[0])                                         # no file yet
        self.assertTrue(self.check({"fails": 0, "at": now})[0])                      # an older listen.py's file
        self.assertTrue(self.check({"fails": 0, "at": now, "left": 900, "limit": 2000})[0])
        ok, why = self.check({"fails": 0, "at": now, "left": 35, "limit": 2000})
        self.assertFalse(ok); self.assertIn("35 of the day's 2000", why)
        self.assertTrue(self.check({"fails": 0, "at": now - 3600, "left": 35, "limit": 2000})[0])   # an hour old: refilled since


if __name__ == "__main__":
    unittest.main()
