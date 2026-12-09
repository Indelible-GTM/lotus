"""Speed: the short first piece, the 0.4 s pause rule, the gate's logging and "Lotus" opening a conversation, the timing
record, Lotus's own words in the transcript store, the board wait and the watchdog's board check. Needs the Lotus venv
(listener imports the Agent SDK); no model, board or network:

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, collections, datetime, json, os, sys, tempfile, time, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "launchd"))
import listen, listener, store


def room():
    """A Room with no voice, session or loop thread: the state flush, clear and unsaid work with."""
    r = object.__new__(listener.Room)
    r.session, r.day, r.conv, r.waiting, r.pending = None, listener.day(), None, [], []
    r.transcribing, r.speaking, r.wake, r.lock = False, False, False, asyncio.Lock()
    r.say_lock = asyncio.Lock()
    r.cut, r.bg = 0, set()
    r.heard_t, r.gate_ms, r.t_clear, r.t_spoke, r.t_unsaid = {}, None, None, None, None
    r.voice_at, r.gate_on, r.jev, r.spoke_at = 0.0, True, object(), 0.0
    r.recent, r.echo_until, r.voiced = collections.deque(maxlen=21), 0.0, collections.deque(maxlen=10)
    r.cut, r.held, r.unknown = 0, [], None
    r.calls, r.named_at = listener.calls.Tracker(), 0.0    # no call on
    r.mouth = types.SimpleNamespace(t_audio=None, stop=types.SimpleNamespace(set=lambda: None, clear=lambda: None))
    return r


class FakeSession:
    def __init__(self, context=0, tasks=None):
        self.idle_turn, self.tasks, self.compacting, self.context, self.dead, self.conv = True, tasks or {}, False, context, False, None
        self.sent, self.since, self.worker_since, self.events, self.out, self.sidfile = [], None, False, [], "/dev/null", None
    async def send(self, text): self.sent.append(text); self.idle_turn = False
    async def restart(self): pass
    def event(self, kind, **kw): self.events.append((kind, kw))


class Sentences(unittest.TestCase):
    def test_short_first_piece_plays_at_once(self):
        self.assertEqual(listener.sentences("Will do. Paint list sent to you, and the total in a message when it's ready."),
                         ["Will do.", "Paint list sent to you, and the total in a message when it's ready."])
        self.assertEqual(listener.sentences("Sure.")[0], "Sure.")

    def test_first_clause_needs_a_few_words(self):
        # "Maya," alone is too short to say on its own; a real clause ends the first piece
        self.assertEqual(listener.sentences("Maya, I can dig into that. I'll see what's out there.")[0], "Maya, I can dig into that.")
        self.assertEqual(listener.sentences("Mostly not, but you need a ladder even for lower shelves, so bring one.")[0],
                         "Mostly not, but you need a ladder even for lower shelves,")

    def test_a_short_tail_stays_with_its_clause(self):
        # "Priya." on its own was said slowly after a gap (Dec 8): a name after the comma goes in the same piece
        self.assertEqual(listener.sentences("Still on it, Priya."), ["Still on it, Priya."])
        self.assertEqual(listener.sentences("Still working on it, Priya."), ["Still working on it, Priya."])
        self.assertEqual(listener.sentences("Sure thing, Priya. The doc is shared with you now."),
                         ["Sure thing, Priya.", "The doc is shared with you now."])
        # streaming: the comma waits for the rest, and still ends the piece once a real clause follows
        self.assertEqual(listener.sentences("Still on it, Ne")[:-1], [])
        self.assertEqual(listener.sentences("Give me a second, I'm checking the calendar")[:-1], ["Give me a second,"])
        # "Dr." doesn't end the sentence after the comma, and a piece past `longest` still ends at its comma
        self.assertEqual(listener.sentences("Of course I can, Dr. Patel's lab already replied.")[0], "Of course I can,")
        long = "Yes. " + "word " * 45 + "and more, Priya. Done."
        self.assertEqual(listener.sentences(long)[1], ("word " * 45 + "and more,").strip())

    def test_later_pieces_keep_twenty_characters(self):
        self.assertEqual(listener.sentences("On it. Yes. That one too, later today."), ["On it.", "Yes. That one too, later today."])

    def test_streaming_holds_back_the_growing_piece(self):
        # Session.stream drops the last piece until the say text is closed
        self.assertEqual(listener.sentences("On it. I'll che")[:-1], ["On it."])


class Clear(unittest.TestCase):
    def run_clear(self, r):
        async def go(): return await r.clear()
        return asyncio.run(go())

    def test_a_quiet_room_is_clear_at_once(self):
        r = room(); r.voice_at = time.time() - 5
        self.assertTrue(self.run_clear(r)); self.assertLess(r.t_clear, 100)

    def test_waits_for_a_short_pause(self):
        r = room(); r.voice_at = time.time() - 0.1      # someone just stopped
        t0 = time.time()
        self.assertTrue(self.run_clear(r))
        self.assertGreaterEqual(time.time() - t0, listener.PAUSE_S - 0.15); self.assertLess(time.time() - t0, 0.8)   # not the old 0.8 s utterance end

    def test_a_room_that_never_pauses_holds(self):
        r = room(); r.voice_at = time.time()
        async def go():
            async def talk():
                while True: r.voice_at = time.time(); await asyncio.sleep(0.05)
            t = asyncio.create_task(talk())
            with mock.patch.object(listener, "WAIT_S", 0.3): ok = await r.clear()
            t.cancel(); return ok
        self.assertFalse(asyncio.run(go()))

    def test_a_partner_saying_more_still_holds(self):
        r = room(); r.pending = [("Lena", "x")]
        self.assertFalse(self.run_clear(r))


class Timing(unittest.TestCase):
    def test_record(self):
        s = object.__new__(listener.Session); events = []
        s.event = lambda kind, **kw: events.append((kind, kw))
        r = room(); s.speak = r
        end = 1000.0
        s.t = {"end": end, "pause": end + 0.8, "asr": end + 1.1, "handed": end + 1.15, "gate_ms": 90, "sent": end + 1.3,
               "first_token": end + 3.0, "say": end + 3.4}
        r.mouth.t_audio, r.t_spoke, r.t_clear = end + 4.0, end + 5.0, 200
        with mock.patch("builtins.print"): s.timing(types.SimpleNamespace(duration_ms=3500, duration_api_ms=3000))
        kind, rec = events[0]
        self.assertEqual(kind, "timing")
        self.assertEqual((rec["outcome"], rec["whisper_after_pause"], rec["sent"], rec["say"], rec["audio"]), ("said", 300, 1300, 3400, 4000))
        r.t_spoke, r.mouth.t_audio = None, None; s.t.pop("say")
        s.timing(types.SimpleNamespace(duration_ms=2400, duration_api_ms=2000))
        self.assertEqual(events[1][1]["outcome"], "quiet")
        self.assertEqual(events[0][1]["api_ms"], 3000)


class Heard(unittest.TestCase):
    def line(self, text="Lotus, can you check?", who="Maya", conv="c1"):
        return {"t": "2026-11-05T12:00:00", "who": who, "text": text, "conv": conv}

    def scored(self, r, ln, addressed=0.9, help=0.1):
        async def score(client, earlier, latest, working_on=()): return {"addressed": addressed, "help": help, "job": 0.1}
        async def go():
            with mock.patch.object(listener.gate, "score", score):
                p = await r.screen(ln); r.wake = p is None or listener.woken(p); await asyncio.sleep(0)
        asyncio.run(go())

    def test_addressed_wakes_and_is_logged(self):
        r = room(); r.session = FakeSession(); r.recent.append(self.line())
        self.scored(r, self.line())
        self.assertTrue(r.wake); self.assertEqual(r.session.events[0][0], "gate")

    def test_chatter_waits(self):
        r = room(); r.session = FakeSession(); r.recent.append(self.line("yeah"))
        self.scored(r, self.line("yeah"), addressed=0.2)
        self.assertFalse(r.wake)

    def test_help_alone_wakes_only_an_office(self):
        """e2e case 5.3: a guest's "I wonder if it'll rain" is help, not addressed. Only an office steps in (listener.STEP_IN)."""
        for office, woke in ((False, False), (True, True)):
            with self.subTest(office=office), mock.patch.object(listener, "OFFICE", office):
                r = room(); r.session = FakeSession(); ln = self.line("I wonder if it'll rain this afternoon.", who="Guest 1")
                r.recent.append(ln)
                self.scored(r, ln, addressed=0.1, help=0.8)
                self.assertEqual(r.wake, woke); self.assertEqual(r.session.events[0][0], "gate")   # scored and logged either way

    def test_scored_in_the_minute_after_speaking_without_waiting(self):
        r = room(); r.session = FakeSession(); r.gate_at = time.time(); r.recent.append(self.line())
        self.scored(r, self.line())
        self.assertTrue(r.wake); self.assertEqual(r.session.events[0][1]["waking"], True)

    def test_a_failed_gate_wakes(self):
        r = room(); r.session = FakeSession(); r.recent.append(self.line())
        async def boom(*a, **k): raise RuntimeError("down")
        async def go():
            with mock.patch.object(listener.gate, "score", boom), mock.patch("builtins.print"): return await r.screen(self.line())
        self.assertIsNone(asyncio.run(go()))

    def test_an_unknown_voice_saying_lotus_opens_the_conversation(self):
        r = room(); r.session = FakeSession(); r.conv = None
        async def go():
            with mock.patch.object(listener.gate, "score", self.fake), mock.patch("builtins.print"):
                await r.on_line(self.line("Hey, Lotus?", who=None, conv="c2")); await asyncio.sleep(0)
        asyncio.run(go())
        self.assertEqual(r.conv, "c2")

    def test_an_unknown_voice_otherwise_waits(self):
        r = room(); r.session = FakeSession()
        asyncio.run(r.on_line(self.line("Yeah, totally.", who=None, conv="c2")))
        self.assertIsNone(r.conv); self.assertEqual(len(r.waiting), 1)

    async def fake(self, *a, **k): return {"addressed": 0.9, "help": 0.1, "job": 0.1}




class LotusLines(unittest.TestCase):
    def logs(self, d):
        os.makedirs(os.path.join(d, "logs"))
        with open(os.path.join(d, "logs", "lines-20261105.jsonl"), "w") as f:
            f.write(json.dumps({"t": "2026-11-05T17:58:01", "conv": "20261105-175000", "who": "Theo", "text": "the room booking was expensive", "dur": 2.0}) + "\n")
            f.write(json.dumps({"t": "2026-11-05T17:58:09", "conv": "20261105-175000", "who": None, "text": "something else entirely", "dur": 1.0}) + "\n")
        with open(os.path.join(d, "logs", "listener-20261105.jsonl"), "w") as f:
            f.write(json.dumps({"conv": "20261105-175000", "at": "2026-11-05T17:58:05", "kind": "say", "text": "The room booking was $120."}) + "\n")
            f.write(json.dumps({"conv": "20261105-175000", "at": "2026-11-05T17:58:12", "start": "2026-11-05T17:58:08", "kind": "say", "text": "Want the receipt?"}) + "\n")
            f.write(json.dumps({"conv": None, "at": "2026-11-05T18:30:00", "kind": "say", "text": "Said after it ended."}) + "\n")
            f.write(json.dumps({"conv": "other", "at": "2026-11-05T17:59:05", "kind": "say", "text": "Not this one."}) + "\n")

    def test_store_keeps_what_lotus_said_in_order(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(store, "HERE", d):
            self.logs(d)
            meeting, utts = store.rows({"conversation": "20261105-175000", "title": "t", "summary": "s"})
        self.assertEqual([u["speaker_name"] for u in utts], ["Theo", "Lotus", "Lotus", "Unknown"])   # not the line said after it ended
        receipt = next(u for u in utts if u["text"] == "Want the receipt?")
        self.assertEqual((receipt["start_ms"], receipt["end_ms"] - receipt["start_ms"]), (7000, 4000))   # from when it started speaking
        self.assertIn("Lotus: The room booking was $120.", meeting["transcript_text"])
        self.assertEqual(meeting["participants"], ["Theo"])


class BoardWait(unittest.TestCase):
    def test_waits_with_backoff_then_returns(self):
        found = [[], [], [], [{"name": "reSpeaker XVF3800 4-Mic Array", "max_input_channels": 6}]]
        sd = types.SimpleNamespace(query_devices=lambda: found.pop(0), _terminate=lambda: None, _initialize=lambda: None)
        sleeps, clock = [], [100.0]
        def sleep(s): sleeps.append(s); clock[0] += s
        with tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "HERE", d), mock.patch("builtins.print"):
            listen.wait_for_board(sd, sleep=sleep, now=lambda: clock[0])
            self.assertFalse(os.path.exists(os.path.join(d, "logs", "board.json")))   # cleared once it's back
        self.assertEqual(sleeps, [5, 10, 20])

    def test_status_file_while_missing(self):
        calls = {"n": 0}
        def query():
            calls["n"] += 1
            if calls["n"] > 1: raise KeyboardInterrupt   # stop the loop after one wait
            return []
        sd = types.SimpleNamespace(query_devices=query, _terminate=lambda: None, _initialize=lambda: None)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "HERE", d), mock.patch("builtins.print"):
            with self.assertRaises(KeyboardInterrupt): listen.wait_for_board(sd, sleep=lambda s: None, now=lambda: 500.0)
            with open(os.path.join(d, "logs", "board.json")) as f: b = json.load(f)
        self.assertEqual(b["missing_since"], 500.0)


class WatchdogHearing(unittest.TestCase):
    """The hearing check, with no recordings kept (the default): listen.py's own loop touches logs/alive as audio arrives."""
    def run_live(self, d, frames, keep=False, level=None, crash=False, holds=False):
        """listen.live() on a fake USB board that sends `frames` frames and then nothing; crash: it dies on the first."""
        import numpy as np
        class Stream:
            def __init__(self, callback=None, **kw): self.cb = callback
            def __enter__(self):
                for _ in range(frames): self.cb(np.zeros((listen.FRAME, 6), np.int16))
            def __exit__(self, *a): pass
        def feed(a, b):
            if crash: raise ValueError("bad model")
            lis.n += len(a); lis.fed += 1
            if lis.fed == frames: raise KeyboardInterrupt
        lis = types.SimpleNamespace(n=0, fed=0, feed=feed, close=lambda: None, clock=datetime.datetime.now,
                                    room=types.SimpleNamespace(mute_level=lambda: level, **({"holds": True} if holds else {})))
        class Q(listen.queue.Queue):
            def get(self, timeout=None): return super().get(timeout=0.05)
        with mock.patch.dict(sys.modules, {"sounddevice": types.SimpleNamespace(InputStream=Stream)}), mock.patch("builtins.print"), \
             mock.patch.dict(os.environ), mock.patch.object(listen, "HERE", d), mock.patch.object(listen, "ALIVE", os.path.join(d, "alive")), \
             mock.patch.object(listen, "BEAT", os.path.join(d, "beat")), mock.patch.object(listen, "KEEP_AUDIO", keep), \
             mock.patch.object(listen, "wait_for_board", lambda sd: None), mock.patch.object(listen, "Listener", lambda *a: lis), \
             mock.patch.object(listen.listener, "Room", lambda w: None), \
             mock.patch.object(listen, "queue", types.SimpleNamespace(Queue=Q, Empty=listen.queue.Empty)):
            os.environ.pop("LOTUS_BOARD", None)
            listen.live()

    def check(self, d, now=None):
        import watchdog
        with mock.patch.object(watchdog, "ALIVE", os.path.join(d, "alive")): return watchdog.hearing(now)

    def test_a_lotus_that_keeps_no_audio_is_heard_to_be_hearing(self):
        for level in (None, "agent", "recording"):
            with tempfile.TemporaryDirectory() as d:
                self.run_live(d, 3, level=level)
                self.assertFalse(os.path.exists(os.path.join(d, "recordings")))
                self.assertTrue(self.check(d)[0], level)
                ok, why = self.check(d, time.time() + 12 * 60)
                self.assertFalse(ok); self.assertIn("no audio for 12 min", why)

    def test_so_is_one_that_keeps_it(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_live(d, 3, keep=True)
            self.assertEqual(len(os.listdir(os.path.join(d, "recordings"))), 1); self.assertTrue(self.check(d)[0])

    def test_a_paired_machine_keeps_no_audio_though_asked_to(self):
        """Its owner may not have been there for it (listener.Room.holds)."""
        with tempfile.TemporaryDirectory() as d:
            self.run_live(d, 3, keep=True, holds=True)
            self.assertEqual(os.listdir(os.path.join(d, "recordings")), []); self.assertTrue(self.check(d)[0])   # and it's still heard to be hearing

    def test_one_that_crashes_on_every_frame_still_alarms(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError): self.run_live(d, 3, crash=True)
            self.assertFalse(self.check(d)[0])                              # launchd starts it again and again: never "hearing"

    def test_a_board_that_sends_nothing_still_alarms(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit): self.run_live(d, 0)
            self.assertTrue(os.path.exists(os.path.join(d, "beat")))        # the loop ran: its own beat can't tell
            ok, why = self.check(d)
            self.assertFalse(ok); self.assertIn("no audio yet", why)


class WatchdogBoard(unittest.TestCase):
    def setUp(self):
        import watchdog
        self.w = watchdog

    def check(self, b, now):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "board.json")
            if b is not None:
                with open(path, "w") as f: json.dump(b, f)
            with mock.patch.object(self.w, "BOARD", path): return self.w.board(now)

    def test_board(self):
        self.assertTrue(self.check(None, 1000)[0])                                         # no file: on USB
        self.assertTrue(self.check({"missing_since": 1000, "checked": 1100}, 1100)[0])     # gone under 4 min
        ok, why, grace = self.check({"missing_since": 1000, "checked": 1290}, 1300)
        self.assertFalse(ok); self.assertEqual(grace, 0); self.assertIn("isn't on USB", why)
        self.assertTrue(self.check({"missing_since": 1000, "checked": 1000}, 2000)[0])     # stale: listen.py isn't waiting


class Transcribing(unittest.TestCase):
    def test_waits_for_lines_still_being_transcribed(self):
        r = room(); r.voice_at = time.time() - 5; r.transcribing = True
        async def go():
            async def done(): await asyncio.sleep(0.3); r.transcribing = False
            asyncio.create_task(done()); return await r.clear()
        self.assertTrue(asyncio.run(go())); self.assertGreaterEqual(r.t_clear, 250)


class EndTurn(unittest.TestCase):
    def test_a_silent_handoff_ends_the_turn(self):
        s = listener.Session("/dev/null", room(), None, None)
        hook = s.client.options.hooks["PostToolUse"][0].hooks[0]
        s.said = False
        out = asyncio.run(hook({"tool_name": "Agent", "tool_input": {"subagent_type": "worker"}}, "t1", None))
        self.assertIs(out.get("continue"), False)
        self.assertEqual(asyncio.run(hook({"tool_name": "SendMessage", "tool_input": {}}, "t2", None)), {})


class Backlog(unittest.TestCase):
    def test_a_named_unknown_voice_brings_only_the_last_lines(self):
        r = room(); r.session = FakeSession(); r.gate_on = False
        async def go():
            for k in range(50): await r.on_line({"t": "2026-11-05T12:00:00", "who": None, "text": f"tv line {k}", "conv": "c9"})
            with mock.patch("builtins.print"):
                await r.on_line({"t": "2026-11-05T12:01:00", "who": None, "text": "Lotus, are you there?", "conv": "c9"})
        asyncio.run(go())
        sent = r.session.sent[0]
        self.assertIn("31 earlier lines", sent); self.assertNotIn("tv line 5\n", sent); self.assertIn("tv line 49", sent)


class Abbreviations(unittest.TestCase):
    def test_abbreviations_dont_end_a_piece(self):
        self.assertEqual(listener.sentences("Dr. Patel's lab already replied. More later."), ["Dr. Patel's lab already replied.", "More later."])
        self.assertEqual(listener.sentences("U.S. markets are down. That's the news.")[0], "U.S. markets are down.")
        self.assertEqual(listener.sentences("On it. I'll check.")[0], "On it.")


class GateTask(unittest.TestCase):
    def test_background_scores_are_kept_until_done(self):
        r = room(); r.session = FakeSession(); r.gate_at = time.time()
        async def score(client, earlier, latest, working_on=()): await asyncio.sleep(0.05); return {"addressed": 0.1, "help": 0.1, "job": 0.1}
        async def go():
            with mock.patch.object(listener.gate, "score", score):
                await r.screen({"t": "2026-11-05T12:00:00", "who": "Maya", "text": "yeah", "conv": "c1"})
                self.assertEqual(len(r.bg), 1); await asyncio.sleep(0.1)
            self.assertEqual(len(r.bg), 0)
        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()


class CatchUp(unittest.TestCase):
    """listen.Listener.gap: Wi-Fi audio missing past CATCH_UP_S (a suspend, a stall) moves the clock on without running the
    VAD over made-up silence. On Dec 5 a whole gap went through the VAD in one feed() and held a hosted machine's
    listen.py for minutes, and the call brain beside it got nothing out."""
    def listener(self):
        lis = object.__new__(listen.Listener)
        lis.n, lis.pre, lis.words, lis.voice, lis.quiet, lis.heard = 0, collections.deque(maxlen=5), [], [], 0, 0
        lis.queued, lis.last_end, lis.room = collections.deque(), None, types.SimpleNamespace(transcribing=False)
        lis.said, lis.closed = [], 0
        lis.utterance = lambda w, v: (lis.said.append(len(w)), setattr(lis, "last_end", lis.n))
        lis.hand_over = lambda: None
        lis.close = lambda: setattr(lis, "closed", lis.closed + 1)
        lis.vad = mock.Mock(is_speech=mock.Mock(side_effect=AssertionError("the VAD ran over a gap")))
        return lis

    def test_a_long_gap_ends_the_utterance_and_moves_the_clock_on(self):
        import numpy as np
        lis = self.listener()
        lis.words, lis.voice = [np.ones(listen.FRAME, np.int16)] * 3, [np.ones(listen.FRAME, np.int16)] * 3
        lis.gap(10 * 3600 * listen.SR)                                     # ten hours asleep, no VAD
        self.assertEqual(lis.said, [3 * listen.FRAME])                       # what was being said is an utterance
        self.assertEqual((lis.words, lis.n), ([], 10 * 3600 * listen.SR))    # the clock keeps real time
        self.assertEqual(lis.closed, 1)                                      # and the conversation is over

    def test_a_short_gap_still_ends_nothing(self):
        lis = self.listener(); lis.last_end = 0
        lis.gap(listen.SR)
        self.assertEqual((lis.said, lis.closed), ([], 0))
