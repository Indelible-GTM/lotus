"""Mute: the state file, Room dropping and waking, nothing spoken while muted, the waiting cap, the TV note, and what
listen.py and store.py keep. Needs the Lotus venv (listener imports the Agent SDK); no model, board or network:

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, collections, concurrent.futures, datetime, json, os, queue, sys, tempfile, threading, time, types, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import handover, listener, mute, store

T0 = datetime.datetime(2026, 11, 5, 14, 0, 0)


def line(text, who=None, conv="20261105-140000", at=None):
    return {"t": (at or datetime.datetime.now()).isoformat(timespec="seconds"), "conv": conv, "who": who, "text": text}


def room():
    """A Room with no voice, no session and no event loop thread: just the state on_line works with."""
    r = object.__new__(listener.Room)
    r.session, r.day, r.conv, r.waiting, r.pending = None, None, None, [], []
    r.talking, r.speaking, r.voiced, r.echo_until = False, False, collections.deque(maxlen=10), 0.0
    r.wake, r.recent, r.spoke_at, r.jev, r.gate_on = False, collections.deque(maxlen=21), 0.0, None, True
    r.held, r.dropped, r.cut, r.unknown, r.tv_told = [], 0, 0, None, 0.0
    r.say_lock = asyncio.Lock()
    r.voice_at, r.transcribing = 0.0, False          # hold_name: the room is quiet, so a lone "Lotus" goes at once
    r.bg, r.loop = set(), asyncio.new_event_loop()   # never run: set_mute's expiry timer is only scheduled
    if hasattr(listener, "calls"): r.calls, r.named_at = listener.calls.Tracker(), 0.0   # no call on
    r.screens = []
    async def screen(ln, waking=False, **kw): r.screens.append(ln["text"]); return None if waking else {}   # stands in for the Jev call
    async def flush(): pass
    r.screen, r.flush = screen, flush
    r.on_line = heard(r)
    return r


def heard(r):
    """Room.on_line for a line with no Listener before it: what listen.py decides about a line comes with it."""
    on_line = r.on_line
    async def go(ln, end=None): await on_line(ln if "off_record" in ln else {**ln, "off_record": r.asks_off_record(ln)}, end)
    return go


def ears(r):
    """A listen.Listener with a Room behind it and no microphone, voiceprints or Whisper."""
    import listen
    lis = object.__new__(listen.Listener); lis.room = r; r.heard_t = {}
    lis.t0, lis.n, lis.last_end, lis.conv, lis.t_heard, lis.said = T0, 0, None, None, time.time(), collections.deque(maxlen=6)
    return lis


def run(coro):
    return asyncio.run(coro)


class Temp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "logs", "mute.json")
        p = mock.patch.object(mute, "PATH", self.path); p.start(); self.addCleanup(p.stop)
        self.addCleanup(self.dir.cleanup)


class MuteFile(Temp):
    def test_minutes(self):
        m = mute.make(60, "agent", "golf", now=T0)
        self.assertEqual(m["until"], "2026-11-05T15:00:00")
        self.assertEqual((m["level"], m["reason"]), ("agent", "golf"))

    def test_no_minutes_lasts_to_4am(self):
        self.assertEqual(mute.make(None, "agent", "", now=T0)["until"], "2026-11-06T04:00:00")
        self.assertEqual(mute.make(0, "agent", "", now=T0)["until"], "2026-11-06T04:00:00")

    def test_capped_at_4am(self):
        late = datetime.datetime(2026, 11, 6, 2, 30)
        self.assertEqual(mute.make(600, "agent", "", now=late)["until"], "2026-11-06T04:00:00")

    def test_unknown_level_is_agent(self):
        self.assertEqual(mute.make(5, "everything", "", now=T0)["level"], "agent")

    def test_round_trip_and_expiry(self):
        self.assertIsNone(mute.read())
        m = mute.make(30, "recording", "private", now=T0)
        mute.save(m)
        self.assertEqual(mute.read(now=T0), m)
        self.assertIsNone(mute.read(now=T0 + datetime.timedelta(minutes=31)))
        mute.clear(); mute.clear()   # twice is fine
        self.assertIsNone(mute.read())

    def test_a_calls_pause_and_what_someone_asked_for_are_both_kept(self):
        asked, pause = mute.make(120, "recording", "asked", now=T0), {**mute.make(30, "recording", "on a call", now=T0), "call": "war"}
        mute.save({**pause, "also": [asked]})
        self.assertEqual((mute.read(now=T0), mute.read_all(now=T0)), (pause, [pause, asked]))
        self.assertEqual(mute.read(now=T0 + datetime.timedelta(minutes=31)), asked)      # what a restart then finds in force

    def test_garbage_reads_as_unmuted(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as f: f.write("{not json")
        self.assertIsNone(mute.read())
        with open(self.path, "w") as f: f.write(json.dumps({"level": "agent"}))
        self.assertIsNone(mute.read())


class RoomMute(Temp):
    def muted(self, r, minutes=60, level="agent"):
        r.conv = "20261105-140000"
        r.pending, r.wake = [(None, "a line waiting for the gate")], True
        return r.set_mute(minutes, level, "golf")

    def test_set_mute_drops_waiting_lines_and_saves(self):
        r = room(); self.muted(r)
        self.assertEqual((r.pending, r.wake, r.mute_level()), ([], False, "agent"))
        self.assertEqual(mute.read()["reason"], "golf")

    def test_set_mute_keeps_automated_notes(self):
        r = room(); r.pending = [("Maya", "a line"), (None, "[automated] Conversation 20261105-130000 is over.")]
        r.set_mute(30, "agent", "golf")
        self.assertEqual(r.pending, [(None, "[automated] Conversation 20261105-130000 is over.")]); self.assertTrue(r.wake)

    def test_expiry_unmutes_and_wakes(self):
        r = room(); flushed = []
        async def flush(): flushed.append(list(r.pending))
        r.flush = flush
        async def go():
            r.loop = asyncio.get_running_loop()
            r.set_mute(30, "agent", "golf"); r.held.append("Garry replied.")
            r.mute["until"] = T0.isoformat()                        # its time is up
            with mock.patch.object(listener.asyncio, "sleep", side_effect=lambda s: asyncio.sleep(0)):
                await asyncio.gather(*r.bg)
        run(go())
        self.assertIsNone(r.mute)
        self.assertIn("Garry replied.", flushed[0][0][1])

    def test_lines_dropped_before_the_gate(self):
        r = room(); self.muted(r)
        for text in ("and he's on the green", "Nice putt.", "What a shot"):
            run(r.on_line(line(text, who="Maya" if text == "Nice putt." else None)))
        self.assertEqual((r.screens, r.pending, r.dropped), ([], [], 3))
        self.assertEqual(len(r.recent), 0)

    def test_name_wakes_it(self):
        r = room(); self.muted(r)
        run(r.on_line(line("birdie on 14")))
        run(r.on_line(line("Lotus, what's the score in the Lakers game?", who="Theo")))
        self.assertIsNone(r.mute); self.assertIsNone(mute.read())
        self.assertTrue(r.wake)
        self.assertEqual(r.screens, ["Lotus, what's the score in the Lakers game?"])   # screen returns at once when wake is set
        self.assertIn("1 lines in that time didn't reach you", r.pending[0][1])
        self.assertIn("Lotus, what's the score", r.pending[1][1])

    def test_unknown_voice_in_a_new_conversation_wakes_it(self):
        r = room(); self.muted(r)
        run(r.on_line(line("unmute please", conv="20261105-160000")))
        self.assertEqual(r.conv, "20261105-160000")
        self.assertIn("unmute please", r.pending[-1][1])

    def test_wake_words(self):
        for text, wakes in (("Lotus.", True), ("hey LOTUS you there", True), ("wake up", True), ("Unmute.", True),
                            ("Lotusa", False), ("the mute button", False), ("you can't mute a TV", False)):
            self.assertEqual(bool(listener.WAKE.search(text)), wakes, text)

    def test_time_running_out(self):
        r = room(); self.muted(r)
        r.mute["until"] = T0.isoformat()
        self.assertIsNone(r.mute_level())
        run(r.on_line(line("Okay, back to the deck.", who="Lena")))
        self.assertIsNone(r.mute)
        self.assertIn("its time running out", r.pending[0][1])
        self.assertEqual(r.screens, ["Okay, back to the deck."])   # an ordinary line again: the gate decides

    def test_held_speech_is_handed_back(self):
        r = room(); self.muted(r)
        self.assertEqual(run(r.speak(None)), "muted")
        r.held.append("The Acme memo is in Drive.")
        run(r.on_line(line("Lotus?", who="Maya")))
        self.assertIn("The Acme memo is in Drive.", r.pending[0][1])
        self.assertEqual(r.held, [])

    def test_conversation_end_while_muted(self):
        r = room(); self.muted(r)
        run(r.on_end())
        self.assertIn("You've been muted since", r.pending[-1][1])


class Mouth:
    """Voice.make and play, without Pocket TTS: what was played, in order."""
    board = None
    def __init__(self): self.played, self.stop, self.gen, self.t_first = [], threading.Event(), 0, None
    def make(self, piece, parts=None): q = queue.Queue(); q.put(piece); q.put(None); return q
    def play(self, parts):
        while (piece := parts.get()) is not None: self.played += list(iter(piece.get, None))
        return True


class OffTheRecord(Temp):
    """"Lotus, off the record", handled in code for anyone in the room, before the gate and before any Lotus is asked."""
    def room(self):
        r = room(); r.mouth = Mouth(); r.conv = "20261105-140000"
        return r

    def hear(self, r, *lines, after=0.0):
        """The lines, one after another, then `after` seconds of quiet (the room's clock is real; a pause is 0.01 s)."""
        async def go():
            r.loop = asyncio.get_running_loop()
            for ln in lines: await r.on_line(ln)
            await asyncio.sleep(after)
        with mock.patch.object(listener, "PAUSE_S", 0.01), mock.patch("builtins.print"): run(go())

    def test_a_plain_request_counts_from_any_voice_and_talk_about_it_doesnt(self):
        plain = ("Lotus, off the record.", "hey Lotus, can you stop recording", "let's go off the record, Lotus",
                 "Lotus, please keep this off the record.", "Lotus, off the record please.", "Okay Lotus, let\u2019s go off the record for a bit.",
                 "Hey Lotus. Could you stop recording, please?", "Lotus, this is off the record.", "Can we go off the record, Lotus, for ten minutes?",
                 "Lotus, don't record this.", "Good point. Lotus, stop recording. Thanks.", "Lotus, stop recording until lunch.",
                 "Um, Lotus, off the record for a sec.", "Lotus, stop listening and recording.", "Lotus, stop taking notes.", "Lotus, don't save this.",
                 "Lotus, I don't want to be recorded.", "Lotus, can you stop taking notes for a minute?", "Lotus, please don't take notes.",
                 "Lotus, don't write this down.", "Lotus, could you not save any of this?", "Lotus, I'd rather not be recorded.",
                 "Lotus, we don't want this recorded.", "I don't want you to record this, Lotus.", "Lotus, please don't record.",
                 "Lotus, stop transcribing.", "Lotus, stop recording our conversation.", "Lotus, no recording please.",
                 "Excuse me, Lotus, can you stop recording?", "Lotus, stop recording for an hour or so.",
                 "Lotus, um, can you stop recording?", "Lotus, and then off the record.", "Hey Lotus. Right. Can you stop recording?",
                 "Sorry. Hey Lotus. Okay, so, um, stop recording.", "Lotus, off the record, right?", "Lotus, off the record, okay?", "Off the record, Lotus, please?",
                 "Lotus, stop recording for a little bit.", "Lotus, stop recording for a little while", "Lotus, can you stop recording for like ten minutes?",
                 "Lotus, stop recording for the foreseeable future.", "Lotus, keep this conversation off the record.", "Lotus, this conversation is off the record.",
                 "Lotus, this part is off the record.", "Lotus, I don't want this conversation recorded.", "Lotus, don't record this conversation.",
                 "Lotus, don't save this conversation please.", "Lotus, don't save this for now.")
        about = ("Lotus has an off the record mode", "did Lotus stop recording?", "was that off the record, Lotus?",
                 "Lotus, was that off the record?", "Lotus, are we off the record?", "Lotus, off the record?", "Lotus, don't stop recording.",
                 "Lotus, what does off the record mean?", "I told Lotus to stop recording.", "Lotus stopped recording.",
                 "Lotus, stop recording at five.", "No notes, Lotus.", "No recording, Lotus.", "Lotus, off the record mode is nice.",
                 "Lotus, don't write that down, write down the second number instead.", "Lotus, don't record it, just send it to Theo.",
                 "Can you stop recording?", "Let's go off the record.", "Lotus, are you taking notes?", "Lotus, take notes.",
                 "Lotus, don't stop taking notes.", "Did Lotus save this?", "Lotus, stop taking notes on the Globex calls.",
                 "Lotus, don't save that.", "Lotus, I don't want to be recorded on Friday's call.", "Lotus, why don't you record this?",
                 "Lotus, remind me to stop recording at five.", "Lotus, never stop recording.", "If you say Lotus, off the record, it stops.",
                 "Lotus, don't save this file.", "Lotus, don't log us out.", "Lotus, don't store this address in my contacts.")
        for who in ({"who": "Theo"}, {"who": None, "guest": "Guest 1"}, {"who": None}):
            for text in plain:
                with self.subTest(text=text, **who):
                    r = self.room(); self.hear(r, {**line(text), **who})
                    self.assertEqual((r.mute_level(), r.screens), ("recording", []))
            for text in about:
                with self.subTest(text=text, **who):
                    r = self.room(); self.hear(r, {**line(text), **who})
                    self.assertEqual((r.mute_level(), r.screens), (None, [text]))   # the gate's and the model's, as before

    def test_what_follows_in_the_same_breath_is_dropped_however_its_punctuated(self):
        """Whisper writes a full stop for some voices and a comma, a dash or nothing for others. Whatever it is: to mute when it
        wasn't meant is said aloud, and its name ends it; a secret saved isn't undone."""
        for asked, rest in (("Lotus, off the record,", " my salary is ninety thousand."), ("Lotus, off the record", " my salary is ninety thousand."),
                            ("Lotus off the record", " my salary is ninety thousand"), ("Lotus, off the record.", " My salary is ninety thousand."),
                            ("Lotus, off the record,", " the code name for the boat trip is copper pelican."),
                            ("Lotus off the record", " the code name for the boat trip is copper pelican."),
                            ("Lotus, off the record ", "- we're letting Theo go."), ("Lotus, off the record", "--we're letting Theo go."),
                            ("Lotus, off the record\u2014", "we're letting Theo go."), ("Lotus, off the record:", " Theo is leaving."),
                            ("Lotus off the record", " Theo is leaving."), ("Lotus, stop recording,", " I need to say something about Globex."),
                            ("Lotus, stop recording", " I need to say something about Globex."), ("Stop recording, Lotus,", " Theo is leaving."), ("Lotus, stop recording", " this is personal."),
                            ("Lotus, can you stop recording", " because I'm going to talk about pay?"),
                            ("Lotus, off the record please", " my salary is ninety thousand."),
                            ("Lotus, off the record,", " what do you think of the Globex offer?"),
                            ("Lotus, off the record,", " he told me he's leaving."), ("Lotus, off the record,", " she said she's pregnant."),
                            ("Lotus off the record", " he told me he's leaving"), ("Lotus off the record", " Theo quit"), ("Lotus off the record", " with Globex we're at two million"), ("Lotus off the record", " if you ask me Theo's done"),
                            ("Lotus stop recording", " my salary is ninety thousand"), ("Lotus, stop recording,", " start the timer."),
                            ("Hey Lotus. Right. Off the record,", " or no, wait, Theo quit."), ("Lotus off the record until lunch", " my salary is ninety thousand"),
                            ("Lotus, off the record for ten minutes,", " Theo quit."), ("Lotus off the record for ten minutes", " Theo quit")):
            with self.subTest(asked + rest):
                ask = mute.off_record(asked + rest); self.assertIsNotNone(ask)
                self.assertEqual((asked + rest)[:ask[1]].rstrip(" -,:\u2014"), asked.rstrip(" ,:\u2014"))
                self.assertEqual(ask[0], 10 if "ten" in asked else None)

    def test_its_name_then_filler_then_the_request_on_one_line(self):
        """"Hey Lotus. Right. Can you stop recording?" with half-second pauses is one line. It went to the model, and what was
        said 1.2 s later was saved before the model had muted."""
        words = ("right", "okay", "so", "um", "sorry", "hang on", "wait", "actually", "one thing", "sorry about this")
        for a, b in [(w, "") for w in words] + [(a, b) for a in words for b in words]:
            for mark in (". ", ", ", "... ", " ", " \u2014 ", " - ", "? "):
                for ask in ("Can you stop recording?", "off the record", "Off the record, Theo quit."):
                    text = "Hey Lotus" + mark + a + mark + (b and b + mark) + ask
                    with self.subTest(text): r = mute.off_record(text); self.assertTrue(r and text[:r[1]].rstrip(" ,") == text.removesuffix(", Theo quit."))
        for text, asks in (("Hey Lotus. I've only got a minute. Can you stop recording?", True),   # its name by itself, as when they come as separate lines
                           ("Lotus is great. Can you stop recording?", False), ("I love Lotus. Can you stop recording?", False)):
            with self.subTest(text): self.assertEqual(bool(mute.off_record(text)), asks)

    def test_said_with_no_name_its_the_whole_line_or_nothing(self):
        for text, asks in (("Off the record, please.", True), ("Off the record", True), ("Yeah, can you stop recording?", True), ("I don't want to be recorded.", True),
                           ("No recording.", False), ("Don't write that down.", False), ("We went off the record yesterday.", False), ("Off the record, I think he'll win.", False),
                           ("Great game. Off the record.", False), ("Off the record. He'll win.", False), ("Off the record he'll win", False)):
            with self.subTest(text): self.assertEqual(bool(mute.off_record(text, told=True)), asks); self.assertIsNone(mute.off_record(text))

    def test_a_voice_it_doesnt_know_on_privacy_always_reaches_lotus(self):
        """Wording nobody thought of: not plain enough for code, so a model hears it, whatever the gate would have made of it."""
        for who, text, woken in (({"guest": "Guest 1"}, "Lotus, I'd be happier if none of this was being recorded.", True),
                                 ({}, "Lotus, is there a way to make this private?", True), ({"guest": "Guest 1"}, "Are you listening to all this, Lotus?", True),
                                 ({"guest": "Guest 1"}, "Lotus, can you book me a flight?", False), ({"guest": "Guest 1"}, "The recording was great.", False),
                                 ({"who": "Maya"}, "Lotus, where are my notes?", False)):
            with self.subTest(text):
                r = self.room(); self.hear(r, {**line(text), **who}); self.assertEqual((r.mute_level(), r.wake), (None, woken))   # the gate here wakes it for nothing

    def test_a_transcriber_looping_on_a_word_doesnt_hold_up_the_ears(self):
        t0 = time.time()
        for text in ("Lotus, off the record" + " until a" * 800 + ",x", "Lotus, off the record for " + "a b c d e f g " * 300, "Lotus. " * 800,
                     "Hey Lotus. Right. " * 400, "Lotus off the record for " * 400, "9" * 9000, "Lotus, off the record for " + "9" * 9000 + " minutes", "." * 9000):
            mute.off_record(text, called=True); mute.CALLED.search(text)
        self.assertLess(time.time() - t0, 1)

    def threads(self, *utterances):
        """Each utterance's segments, from a voice it doesn't know, handed over one after another by listen.py's thread to a
        Room running on its own: (what lines-*.jsonl has, what Whisper is told next, the room)."""
        import listen
        with tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "HERE", d), mock.patch("builtins.print"), mock.patch.object(listener, "PAUSE_S", 0.01):
            os.makedirs(os.path.join(d, "logs")); r = self.room(); lis = ears(r)
            async def go():
                r.loop = asyncio.get_running_loop(); r.voice_at = time.time() + 60   # still talking, so a name waits for its request
                def listens():
                    for segments in utterances:
                        for text in segments:
                            lis.n += 16000; lis.line(lis.n - 16000, {"id": {"top": 0.3}, "who": None, "text": text, "start": 0, "end": 16000})
                        time.sleep(0.02)
                await asyncio.to_thread(listens); await asyncio.sleep(0.02)
            run(go())
            log = os.path.join(d, "logs", f"lines-{T0:%Y%m%d}.jsonl"); kept = []
            if not r.holds:   # else a line is written once it's the owner's (Room.keep)
                with open(log) as f: kept = [json.loads(l) for l in f]
        self.assertFalse([l for l in kept if "off_record" in l])
        return [l["text"] for l in kept], list(lis.said), r

    def test_its_name_a_breath_before_the_request_counts(self):
        """However the transcriber split them, and whether or not Room's own thread has had the name yet: the private line was
        saved 30 times in 30 when it hadn't, and after a filler the mute was never set."""
        stop, private = "Can you stop recording?", "My salary is ninety thousand."
        for utterances, kept in (([["Hey Lotus.", f"{stop} {private}", private]], ["Hey Lotus.", stop]),
                                 ([["Hey Lotus."], [f"{stop} {private}"], [private]], ["Hey Lotus.", stop]),
                                 ([["Hey Lotus.", "Right.", stop, private]], ["Hey Lotus.", "Right.", stop]),
                                 ([["Hey Lotus."], ["Sorry about this.", f"{stop} {private}"]], ["Hey Lotus.", "Sorry about this.", stop]),
                                 ([["Hey Lotus. Sorry about this."], [stop, private]], ["Hey Lotus. Sorry about this.", stop]),
                                 ([["Hey Lotus. Right. Can you stop recording? My salary is ninety thousand."], [private]], ["Hey Lotus. Right. Can you stop recording?"]),
                                 ([["One moment. Um, hey, Lotus.", "Off the record, my salary is ninety thousand."]], ["One moment. Um, hey, Lotus.", "Off the record,"])):
            with self.subTest(utterances):
                for _ in range(30):
                    written, told, r = self.threads(*utterances)
                    self.assertEqual((written, r.mute_level(), bool(r.mute)), (kept, "recording", True))
                    self.assertNotIn("salary", " ".join(told))

    def test_its_name_long_before_isnt_a_request(self):
        import listen
        r = self.room(); lis = ears(r); r.line = got = mock.Mock()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "HERE", d), mock.patch("builtins.print"):
            os.makedirs(os.path.join(d, "logs"))
            for at, text in ((0, "Lotus."), (20, "Can you stop recording?")):
                lis.n = (at + 1) * 16000; lis.line(at * 16000, {"id": {}, "who": None, "text": text, "start": 0, "end": 16000})
        self.assertEqual([c.args[0]["off_record"] for c in got.call_args_list], [None, None])

    def test_no_line_slips_through_as_the_mute_is_set(self):
        """mute_level on listen.py's thread, with Room's own setting the mute between any two things it reads."""
        for at in (1, 2):
            r = self.room(); r.off_until = time.time() + 5; reads = []
            class Racing(type(r)):
                def __getattribute__(self, k):
                    v = super().__getattribute__(k)
                    if k in ("muted", "off_until"):
                        reads.append(k)
                        if len(reads) == at: go()
                    return v
            def go():
                r.__class__ = listener.Room; r.loop = asyncio.new_event_loop()
                with mock.patch("builtins.print"), mock.patch.object(r, "later"): r.go_off_record(line("Lotus, off the record."), None)
            r.__class__ = Racing
            self.assertEqual(r.mute_level(), "recording", (at, reads)); r.__class__ = listener.Room
            self.assertEqual(r.mute_level(), "recording")

    def test_for_as_long_as_was_plainly_said_else_until_its_name(self):
        for text, minutes in (("Lotus, off the record for ten minutes.", 10), ("Lotus, stop recording for 45 minutes please", 45),
                              ("Can you stop recording for an hour, Lotus?", 60), ("Lotus, go off the record for half an hour.", 30),
                              ("Lotus, off the record for an hour and a half.", 90), ("Lotus, off the record for the next two hours.", 120),
                              ("Lotus, off the record for the next hour.", 60),
                              ("Lotus, off the record for a minute.", None), ("Lotus, off the record for a couple of hours.", None),
                              ("Lotus, off the record for two and a half hours.", None), ("Lotus, off the record.", None),
                              ("Lotus, stop recording for an hour and fifteen minutes.", 75), ("Lotus, stop recording for two hours thirty minutes.", 150),
                              ("Lotus, stop recording for 1 hour and 45 minutes please.", 105),
                              ("Lotus, stop recording for the next one hour and forty five minutes.", 105),
                              # a time it doesn't wholly follow is no time: never shorter than they asked
                              ("Lotus, stop recording for two hours thirty.", None), ("Lotus, stop recording for an hour or two.", None),
                              ("Lotus, stop recording for an hour and a quarter.", None), ("Lotus, stop recording for an hour, maybe two.", None),
                              ("Lotus, stop recording for an hour, fifteen minutes.", None), ("Lotus, stop recording for an hour. No, two hours.", None),
                              ("Lotus, stop recording until lunch for an hour.", None), ("Lotus, stop recording for an hour and a half and ten minutes.", 100),
                              ("Lotus, off the record for five minutes, I mean ten.", None), ("Lotus, off the record for five minutes. Sorry, ten.", None),
                              ("Lotus off the record for ten minutes my salary is 90,000.", None),
                              ("Lotus, stop recording for 9999999999 minutes.", 20 * 60), ("Lotus, stop recording for 9999999999999999 hours.", 20 * 60)):
            with self.subTest(text), mock.patch.object(mute, "day_end", lambda now: now + datetime.timedelta(hours=20)):
                r = self.room(); self.hear(r, line(text))
                lasts = datetime.datetime.fromisoformat(r.mute["until"]) - datetime.datetime.fromisoformat(r.mute["since"])
                self.assertEqual(lasts, datetime.timedelta(minutes=minutes or 20 * 60))

    def test_it_says_so_and_how_to_bring_it_back_and_says_nothing_else(self):
        r = self.room(); self.hear(r, line("Lotus, off the record."), after=0.2)
        said = " ".join(r.mouth.played)
        self.assertIn("stopped recording", said); self.assertIn("Say my name", said)
        self.assertEqual(run(r.speak(r.whole("The Globex memo is ready."))), "muted")
        self.assertEqual(" ".join(r.mouth.played), said)
        for back in (said, *r.mouth.played): self.hear(r, line(back))   # its own voice, coming back through the mic
        self.assertEqual(r.mute_level(), "recording")
        r = self.room(); self.hear(r, line("Lotus, off the record for ten minutes."), after=0.2)
        self.assertIn("stopped recording for 10 minutes", " ".join(r.mouth.played))

    def test_the_confirmation_waits_for_a_pause_and_is_never_said_once_its_untrue(self):
        async def go(r, then):
            r.loop, r.voice_at = asyncio.get_running_loop(), time.time() + 60      # they talk straight on
            await r.on_line(line("Lotus, off the record.")); await asyncio.sleep(0.2)
            self.assertEqual(r.mouth.played, [])
            then(r); r.voice_at = 0.0; await asyncio.sleep(0.3)
        with mock.patch.object(listener, "WAIT_S", 0.05), mock.patch("builtins.print"):
            r = self.room(); run(go(r, lambda r: None)); self.assertIn("stopped recording", " ".join(r.mouth.played))
            r = self.room(); run(go(r, lambda r: r.unmute("someone saying its name"))); self.assertEqual(r.mouth.played, [])

    def test_taking_it_at_its_word_brings_it_back_and_is_heard(self):
        r = self.room(); self.hear(r, line("Lotus, off the record."), after=0.2); self.assertIn("bring me back", " ".join(r.mouth.played))
        self.hear(r, line("Lotus, bring me back."))                                # most of its words are Lotus's own, from just now
        self.assertIsNone(r.mute); self.assertEqual(r.screens, ["Lotus, bring me back."])

    def test_its_own_name_in_its_own_voice_doesnt_end_a_mute(self):
        r = self.room(); r.voiced.append((time.time(), "Sure, Theo, your Lotus is going quiet.")); r.set_mute(30, "agent", "golf")
        self.hear(r, line("Sure, Theo, your Lotus is going quiet.")); self.assertEqual(r.mute_level(), "agent")   # heard back, after the mute
        self.hear(r, line("Lotus?")); self.assertIsNone(r.mute)

    def test_a_mute_lotus_was_already_setting_doesnt_start_the_recording(self):
        """"Lotus, mute.", then "Lotus, off the record." before its turn has got to the mute tool."""
        r = self.room(); self.hear(r, line("Lotus, off the record.")); m = r.mute
        self.assertIn("off the record", r.mute_for({"level": "agent", "minutes": 5}))
        self.assertIs(r.mute, m); self.assertEqual(r.mute_level(), "recording")

    def told(self, text=None):
        """A room where Lotus has just said how to go off the record (a guest's fixed sentence, or the model's `text`), and
        answer(text, after, **who): a line that ended `after` seconds after Lotus did, as listen.py hands it over."""
        import listen
        r = self.room(); lis = ears(r); real = r.mouth.play; r.mouth.play = lambda parts: self.assertTrue(r.speaking) or real(parts)
        async def say():
            if text: r.voiced.append((time.time(), text)); await r.speak(r.whole(text))
            else: await r.say_how()
        with mock.patch.object(listener, "PAUSE_S", 0.01), mock.patch("builtins.print"): run(say())
        (began, ended), = r.spans; self.assertLessEqual(began, ended); said = time.time() - 5; r.spans = ([said - 4, said],)
        def answer(line, after, who=None):
            lis.n += 16000; lis.t_heard = said + after + listen.HANG
            async def go():
                r.loop = asyncio.get_running_loop()
                lis.line(lis.n - 16000, {"id": {}, "who": who, "text": line, "start": 0, "end": 16000}); await asyncio.sleep(0.01)
            with tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "HERE", d), mock.patch("builtins.print"):
                os.makedirs(os.path.join(d, "logs")); run(go())
            return r.mute_level()
        return r, answer

    def test_told_how_they_neednt_say_its_name(self):
        for said in (None, "Yes, I am. Say my name, then off the record, and I'll stop."):
            for who in (None, "Maya"):
                for text, after in (("Off the record, please.", 1.4), ("I don't want to be recorded.", 1.4), ("Off the record.", 1.0), ("Off the record please", 0.2), ("Can you go off the record?", 1.5)):
                    with self.subTest(text, said=said, who=who): self.assertEqual(self.told(said)[1](text, after, who), "recording")
        r, answer = self.told(); r.voiced = collections.deque((t - 60, s) for t, s in r.voiced)
        self.assertIsNone(answer("Off the record, please.", 1.4))                  # a minute later it's talk
        self.assertIsNone(self.told("It's raining.")[1]("Off the record, please.", 1.4))
        for text in ("No recording.", "Off the record, I think he'll win.", "We went off the record yesterday."):   # a TV, say
            with self.subTest(text): self.assertIsNone(self.told()[1](text, 3))
        r, answer = self.told(); r.spans = (*r.spans, [time.time() - 3, None]); r.speaking = True   # Lotus has begun another reply since
        self.assertEqual(answer("Off the record.", 1.2), "recording")

    def test_a_late_mute_from_before_someone_brought_it_back_does_nothing(self):
        """Asked vaguely, then plainly, then brought back, all before the model answered the first."""
        r, sent, late = self.room(), time.time(), {"level": "recording", "reason": "asked"}
        self.hear(r, line("Lotus, off the record.", "Maya")); self.assertIn("already off the record", r.mute_for(late, sent=sent))
        self.hear(r, line("Lotus, what's the weather?", "Maya")); self.assertIn("Not muted", r.mute_for(late, sent=sent))
        self.assertIsNone(r.mute_level()); self.assertTrue(any("weather" in t for _, t in r.pending))
        self.hear(r, line("Lotus, off the record.", "Maya")); self.assertIn("already off the record", r.mute_for(late, sent=sent))

    def test_a_mute_that_never_stopped_the_recording_answers_no_request_to(self):
        """Theo asks for privacy, and while his Lotus thinks, Maya has it go quiet and wakes it: the recording never stopped. Nor did anyone bring it back when a mute's time ran out."""
        for how, level in (("quiet, then its name", "agent"), ("its time ran out", "recording")):
            r = self.room()
            async def go():
                r.loop, sent = asyncio.get_running_loop(), time.time()
                r.set_mute(30, level, "asked")
                if level == "agent": await r.on_line(line("Lotus, what time is it?", "Maya"))
                else: r.unmute("its time running out")
                self.assertIsNone(r.mute_level()); self.assertIn("Muted (recording)", r.mute_for({"level": "recording", "reason": "asked"}, sent=sent))
            with self.subTest(how), mock.patch("builtins.print"): run(go())

    def test_a_link_given_while_muted_waits_for_the_end_of_it(self):
        """Whatever else wakes Lotus meanwhile (a key saved, say) takes every waiting note with it: this one isn't among them."""
        for level in ("agent", "recording"):
            r = self.room(); r.wake = False
            with self.subTest(level), mock.patch("builtins.print"):
                async def go():
                    r.loop = asyncio.get_running_loop(); r.set_mute(30, level, "asked"); r.wake = False
                    handover.tell(r, "a link: https://example.test/x"); self.assertFalse(r.wake)
                    self.assertNotIn("example.test", str(r.pending)); r.unmute("its name"); self.assertIn("example.test", str(r.pending)); self.assertFalse(r.given)
                run(go())

    def test_an_unheard_reply_isnt_on_the_page_while_off_the_record(self):
        """Talked over to ask for it, it's owed before the words are transcribed; waiting for a pause, after. It was on the page for minutes, off the
        record. It's still owed, to whoever asked, and back on the page once Lotus is."""
        for when in ("before", "after"):
            r, notes = self.room(), []; r.page = notes.append
            async def pay(): pass
            async def go():
                r.loop, r.pay = asyncio.get_running_loop(), pay; off = lambda: r.on_line(line("Lotus, off the record.", "Maya"))
                if when == "before": r.owe("Maya", "the shop", "It opens at nine.", after=time.time()); self.assertIn("nine", notes[-1]["text"]); await off()
                else: await off(); r.owe("Maya", "the shop", "It opens at nine."); self.assertNotIn("nine", repr(notes))
                self.assertEqual(notes[-1]["text"], ""); self.assertEqual([(o.to, o.text) for o in r.owed], [("Maya", "It opens at nine.")])
                await r.on_line(line("Lotus, we're back.", "Maya")); self.assertIn("nine", notes[-1]["text"])
            with self.subTest(when), mock.patch("builtins.print"): run(go())
    def test_an_unheard_reply_stays_on_the_page_while_its_only_quiet_or_on_a_call(self):
        """Lotus can't say it then, so the page is where they read it. A call's pause outlasts "off the record", and it's back on the page with that over."""
        r, notes = self.room(), []; r.page = notes.append
        async def pay(): pass
        async def go():
            r.loop, r.pay = asyncio.get_running_loop(), pay
            r.owe("Maya", "the shop", "It opens at nine.", after=time.time())
            r.set_mute(30, "agent", "asked"); self.assertIn("nine", notes[-1]["text"]); r.unmute("its name")
            r.set_mute(30, "recording", "a call", call="standup"); self.assertIn("nine", notes[-1]["text"])
            r.set_mute(30, "recording", "asked"); self.assertEqual(notes[-1]["text"], "")
            r.unmute("its name"); self.assertEqual(r.mute_level(), "recording"); self.assertIn("nine", notes[-1]["text"])
        with mock.patch("builtins.print"): run(go())

    def test_where_the_page_cancels_its_echo_an_answer_over_its_last_words_counts(self):
        """As everywhere else there (Room.echo): so short a line is a person. It was taken for Lotus heard back, and the recording went on."""
        for said in (None, "Yes, I am. Say my name, then off the record, and I'll stop."):
            for canceller, level in ((True, "recording"), (False, None), (None, None)):   # none of its voice has come through; some has; a board
                for after in (-0.4, 0.1, 0.69):
                    with self.subTest(said=said, canceller=canceller, after=after):
                        r, answer = self.told(said); r.mouth.board = types.SimpleNamespace(canceller=canceller); self.assertEqual(answer("Off the record.", after), level)
        r, answer = self.told("Say stop recording for the next hour."); r.mouth.board = types.SimpleNamespace(canceller=True)
        self.assertIsNone(answer("Stop recording for the next hour.", 0.1))      # a longer one that's all Lotus's is still its own

    def test_an_answer_that_stopped_lotus_counts_unless_the_page_lets_its_voice_through(self):
        import ownvoice
        for leaky, over, level in ((False, "began", "recording"), (False, "stopped", "recording"), (True, "began", None), (True, "stopped", None),
                                   (True, None, "recording")):   # it began before Lotus spoke: theirs, however leaky the page
            with self.subTest(leaky=leaky, over=over):
                r, _ = self.told(); own = ownvoice.OwnVoice(); own.leaky = leaky
                r.mouth.board = types.SimpleNamespace(canceller=True, own=own); self.assertIs(r.ownvoice(), own)
                ask = r.asks_off_record({**line("Off the record."), **({"over": over} if over else {})}, ended=r.spans[-1][1] + 0.1)
                self.assertEqual("recording" if ask else None, level)

    def test_a_request_holds_until_the_mute_is_set_however_busy_the_loop_is(self):
        r = self.room(); r.heard_t = {}
        with mock.patch.object(listener.asyncio, "run_coroutine_threadsafe", lambda coro, loop: coro.close()):   # the loop gets to it much later
            r.line({**line("Lotus, off the record."), "off_record": (None, 22)})
        now = time.time()
        with mock.patch.object(listener.time, "time", lambda: now + 30): self.assertEqual(r.mute_level(), "recording")
        r.voiced.append((now, "word " * 200_000)); self.assertLessEqual(len(r.said_lately()[0]), listener.SAID_MAX)   # what a friend's Lotus can send to stall it

    def test_a_piece_of_its_echo_isnt_an_answer_though_the_page_cancels_it(self):
        """The canceller lets some through, in more than one line: the second was judged before the first had shown that it does."""
        import listen
        for pieces, level in ((["Say my name and then", "Off the record.", "if you don't want to be recorded."], None), (["Off the record."], "recording"),
                              (["Off the record.", "My salary is ninety thousand."], "recording")):   # what they went on to say isn't Lotus's
            r, _ = self.told(); r.mouth.board = types.SimpleNamespace(canceller=True); lis = ears(r)
            f = concurrent.futures.Future(); f.set_result([{"id": {}, "who": None, "text": t, "start": 0, "end": 16000} for t in pieces])
            lis.queued = collections.deque([(0, r.spans[-1][1] + listen.HANG, f, None, {})])
            async def go(): r.loop = asyncio.get_running_loop(); lis.hand_over(); await asyncio.sleep(0.01)
            with self.subTest(pieces), tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "HERE", d), mock.patch("builtins.print"):
                os.makedirs(os.path.join(d, "logs")); run(go()); self.assertEqual(r.mute_level(), level)

    def test_its_own_voice_saying_how_neither_starts_a_mute_nor_ends_one(self):
        for said in (None, "Yes, I am. Say my name, then off the record, and I'll stop.", "Yes. Just say: Lotus, off the record."):
            whole = said or listener.HOW
            for back in (whole, "Off the record.", "Say my name and then, off the record.", "Lotus, off the record." if "Lotus" in whole else "Then off the record."):
                with self.subTest(back, said=said):
                    r, answer = self.told(said); self.assertIsNone(answer(back, 0.4))
        words = listener.HOW.rstrip(".").replace(",", "").split()                  # however late it's heard, in whatever pieces: all but one
        for i in range(len(words)):
            for j in range(i + 1, len(words) + 1):
                if (back := " ".join(words[i:j])) != "off the record": self.assertIsNone(mute.off_record(back + ".", told=True), back)
        r = self.room(); r.set_mute(30, "agent", "golf"); m = r.mute
        for back in (listener.HOW, *listener.sentences(listener.HOW)): self.hear(r, line(back))
        self.assertIs(r.mute, m)
        r, answer = self.told(); r.spans = ([time.time() - 4, None],); self.assertIsNone(answer("Off the record.", 3))      # it's still saying it

    def test_cut_off_it_has_said_only_what_was_played(self):
        for rate, told in ((1, False), (10_000, True)):                            # cut off before the words, and after them
            r = self.room(); play, real = r.mouth.play, asyncio.sleep
            def cut(parts): play(parts); time.sleep(0.02); r.mouth.stop.set(); return False
            r.mouth.play = cut; r.how_at = time.time()
            with mock.patch.object(listener, "PAUSE_S", 0.01), mock.patch.object(listener, "CHARS_S", rate), mock.patch("builtins.print"), \
                 mock.patch.object(listener.asyncio, "sleep", lambda s: real(min(s, 0.01))): run(r.say_how())
            stopped = r.spans[-1][1]
            self.assertIsNone(r.asks_off_record(line("Off the record."), ended=stopped + 0.3))                 # its own voice, heard back
            self.assertEqual(bool(r.asks_off_record(line("Off the record."), ended=stopped + 1.2)), told)      # someone who heard how
            self.assertEqual(r.how_at == 0.0, not told)                            # and if nobody did, the next who asks is told

    def test_a_line_that_is_only_a_wake_word_is_never_its_echo(self):
        for text in ("Unmute.", "Unmute, please.", "Wake up.", "Hey Lotus, wake up!", "Lotus, unmute."):
            with self.subTest(text):
                r = self.room(); r.voiced.append((time.time(), "Going quiet. Say Lotus, unmute, or wake up, when you need me."))
                r.set_mute(30, "agent", "golf"); self.hear(r, line(text)); self.assertIsNone(r.mute)

    def test_its_own_voice_isnt_written_while_the_recording_is_paused(self):
        r = self.room(); r.voiced.append((time.time(), "Sure, Theo, your Lotus is going quiet.")); r.set_mute(30, "recording", "private")
        self.assertFalse(r.names_lotus(line("Sure, Theo, your Lotus is going quiet."))); self.assertTrue(r.names_lotus(line("Lotus, are you there?")))

    def test_cut_off_by_its_own_voice_it_begins_at_most_twice(self):
        """A phone that hears Lotus back: each start was taken for someone talking over it, and the confirmation began 27 times
        in a minute. The mute stands, and the room page shows what wasn't heard."""
        for what in ("confirmation", "how"):
            with self.subTest(what):
                r = self.room(); starts, notes, real = [], [], asyncio.sleep
                def play(parts): starts.append(1); r.mouth.stop.set(); return False
                r.pending = [("Maya", "The weekend was lovely.")]
                r.mouth.play, r.page, r.expire_later = play, notes.append, lambda m: None
                async def go():
                    r.loop = asyncio.get_running_loop()
                    if what == "how": r.how_at = time.time(); return await r.say_how()
                    m = r.set_mute(None, "recording", "asked"); await r.confirm_off_record(m, None)
                with mock.patch.object(listener, "PAUSE_S", 0.01), mock.patch("builtins.print"), \
                     mock.patch.object(listener.asyncio, "sleep", lambda s: real(min(s, 0.01))): run(go())
                self.assertEqual(len(starts), 2)
                if what == "how": self.assertEqual(r.how_at, 0.0); continue        # the next guest who asks is told
                self.assertEqual(r.mute_level(), "recording"); self.assertIn("Say my name", notes[-1]["text"])
                with mock.patch("builtins.print"): r.unmute("someone saying its name")
                self.assertEqual(notes[-1]["text"], "")                            # it isn't true any more

    def test_when_lotuss_own_tool_stops_the_recording_the_room_hears_so(self):
        """The model's "Sure, I'll stop recording now." was held, she was still talking, and after the mute it was never said."""
        for level, says in (("recording", True), ("agent", False)):
            r = self.room()
            async def go():
                r.loop, r.voice_at = asyncio.get_running_loop(), time.time() + 60
                r.mute_for({"level": level, "minutes": 10, "reason": "asked"}); await asyncio.sleep(0.1); self.assertEqual(r.mouth.played, [])
                r.voice_at = 0.0; await asyncio.sleep(0.3)
            with mock.patch.object(listener, "WAIT_S", 0.05), mock.patch("builtins.print"): run(go())
            self.assertEqual("stopped recording for 10 minutes" in " ".join(r.mouth.played), says)

    def test_a_confirmation_the_rooms_device_didnt_play_is_said_again(self):
        r = self.room(); real, tries = r.mouth.play, []
        def play(parts): tries.append(1); return real(parts) if len(tries) > 1 else False   # Voice.play: a locked phone, no sound
        r.mouth.play = play; self.hear(r, line("Lotus, off the record."), after=1.3)
        self.assertEqual(len(tries), 2); self.assertIn("stopped recording", " ".join(r.mouth.played))

    def test_a_reply_waiting_for_a_pause_isnt_said_once_off_the_record(self):
        async def go(r):
            r.loop, r.voice_at = asyncio.get_running_loop(), time.time() + 60
            reply = asyncio.ensure_future(r.speak(r.whole("Maya, Globex said no."))); await asyncio.sleep(0.05)
            await r.on_line(line("Lotus, off the record.")); r.voice_at = 0.0
            return await reply
        with mock.patch("builtins.print"):
            r = self.room(); self.assertEqual(run(go(r)), "muted"); self.assertNotIn("Globex", " ".join(r.mouth.played))

    def test_asked_again_it_stays_off_and_its_name_alone_brings_it_back(self):
        for level in ("recording", "agent"):
            r = self.room(); was = r.set_mute(5, level, "golf")["until"]
            with mock.patch.object(mute, "day_end", lambda now: now + datetime.timedelta(hours=20)): self.hear(r, line("Lotus, stop recording."))
            self.assertEqual(r.mute_level(), "recording"); self.assertGreater(r.mute["until"], was)
            self.assertEqual(r.pending, [])                                              # never woken in between
            self.hear(r, line("Lotus?")); self.assertIsNone(r.mute)

    def test_nothing_is_written_from_the_request_on(self):
        """listen.py hands an utterance's lines over in one go, before Room's own thread has had the first: here it never
        gets to (its loop isn't running)."""
        import listen
        for who, lines, kept in ((None, ["Lotus, off the record.", "My salary is ninety thousand."], ["Lotus, off the record."]),
                                 ("Maya", ["Lotus, off the record. We're letting Theo go on Friday."], ["Lotus, off the record."]),
                                 ("Maya", ["Lotus, is it raining?", "It looks grey."], ["Lotus, is it raining?", "It looks grey."])):
            with self.subTest(lines), tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "HERE", d), mock.patch("builtins.print"):
                os.makedirs(os.path.join(d, "logs"))
                r = self.room(); lis = ears(r)
                with mock.patch.object(r, "on_line", mock.Mock(return_value=asyncio.sleep(0))):
                    for text in lines: lis.line(0, {"id": {"top": 0.6}, "who": who, "text": text, "start": 0, "end": 16000})
                with open(os.path.join(d, "logs", f"lines-{T0:%Y%m%d}.jsonl")) as f: self.assertEqual([json.loads(l)["text"] for l in f], kept)
                self.assertEqual(list(lis.said), kept)


    def test_nothing_said_off_the_record_is_in_the_rooms_notes(self):
        """What people's parts of a conversation are made from (attendees.send). The voice is one it doesn't know, as a guest's is."""
        import visits
        r = self.room(); r.speakers, r.team = {}, visits.Team(r, "1a2b3c4d-0000-4000-8000-000000000001", "Maya", 1, "k")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(self, "room", lambda: r):
            r.team.notebook = visits.Notebook(); r.logs = d
            self.threads(["Lotus, is it raining?", "Lotus, off the record. We're letting Theo go."], ["My salary is ninety thousand."], ["Lotus?", "Back to the budget."])
            notes = "\n".join(e["text"] for e in r.team.notebook.entries)
        for words in ("raining", "Back to the budget"): self.assertIn(words, notes)
        for words in ("Theo", "salary"): self.assertNotIn(words, notes)


class Waiting(unittest.TestCase):
    def test_cap(self):
        r = room()
        for i in range(50): run(r.on_line(line(f"commentary {i}")))
        self.assertEqual(len(r.waiting), listener.WAITING)
        run(r.on_line(line("Did he make it?", who="Maya")))
        self.assertEqual(len(r.pending), listener.WAITING + 1)   # a note, then the last 20 lines (the partner's is the last)
        self.assertIn("31 earlier lines", r.pending[0][1])
        self.assertEqual(r.pending[-1][1][-15:], "Did he make it?")


class TV(unittest.TestCase):
    def test_note_after_a_long_unknown_run(self):
        r = room(); r.conv = "20261105-140000"
        for i in range(40): run(r.on_line(line(f"commentary {i}", at=T0 + datetime.timedelta(seconds=30 * i))))
        run(r.on_line(line("Ha, nice.", who="Theo", at=T0 + datetime.timedelta(minutes=21))))
        notes = [t for _, t in r.pending if "only Unknown voices" in t]
        self.assertEqual(len(notes), 1); self.assertTrue(r.wake)
        r.pending, r.wake = [], False   # once an hour at most
        for i in range(40): run(r.on_line(line(f"more {i}", at=T0 + datetime.timedelta(minutes=22, seconds=30 * i))))
        run(r.on_line(line("Again?", who="Theo", at=T0 + datetime.timedelta(minutes=45))))
        self.assertFalse(any("only Unknown voices" in t for _, t in r.pending))

    def test_no_note_for_a_short_run(self):
        r = room(); r.conv = "20261105-140000"
        for i in range(40): run(r.on_line(line(f"guest {i}", at=T0 + datetime.timedelta(seconds=5 * i))))
        run(r.on_line(line("Right.", who="Maya", at=T0 + datetime.timedelta(minutes=4))))
        self.assertFalse(any("only Unknown voices" in t for _, t in r.pending))


class Store(unittest.TestCase):
    def test_muted_lines_left_out(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(store, "HERE", d):
            os.makedirs(os.path.join(d, "logs"))
            with open(os.path.join(d, "logs", "lines-20261105.jsonl"), "w") as f:
                for rec in ({"conv": "20261105-140000", "text": "kept"}, {"conv": "20261105-140000", "text": "golf", "muted": True},
                            {"conv": "20261105-150000", "text": "other"}):
                    f.write(json.dumps(rec) + "\n")
            self.assertEqual([l["text"] for l in store.lines("20261105-140000")], ["kept"])


class Ears(unittest.TestCase):
    """listen.Listener.line: what is written while muted and while recording is paused."""
    def listener(self, level, d, text="birdie on the 14th", wakes=None):
        import listen
        lis = object.__new__(listen.Listener)
        lis.t0, lis.n, lis.last_end, lis.conv, lis.t_heard = T0, 0, None, None, time.time()
        lis.said, lis.got = collections.deque(maxlen=6), []
        wakes = wakes or (lambda ln: bool(listener.WAKE.search(ln["text"])))   # Room.names_lotus, off a call
        lis.room = mock.Mock(mute_level=lambda: level, line=lis.got.append, names_lotus=wakes)
        self.lis = lis
        p = mock.patch.object(listen, "HERE", d); p.start(); self.addCleanup(p.stop)
        os.makedirs(os.path.join(d, "logs"), exist_ok=True)
        lis.line(0, {"id": {"top": 0.6, "lead": 0.2}, "who": "Maya", "text": text, "start": 0, "end": 16000})
        path = os.path.join(d, "logs", f"lines-{T0:%Y%m%d}.jsonl")
        if not os.path.exists(path): return lis.got, []
        with open(path) as f: return lis.got, [json.loads(l) for l in f]

    def test_levels(self):
        with tempfile.TemporaryDirectory() as d:
            got, written = self.listener(None, d)
            self.assertEqual(len(got), 1); self.assertNotIn("muted", written[0])
        with tempfile.TemporaryDirectory() as d:
            got, written = self.listener("agent", d)
            self.assertTrue(got[0]["muted"]); self.assertTrue(written[0]["muted"])
        with tempfile.TemporaryDirectory() as d:
            got, written = self.listener("recording", d)
            self.assertEqual(len(got), 1); self.assertEqual(written, [])   # Room still hears it, for its name

    def test_waking_line_is_kept(self):
        for level in ("agent", "recording"):
            with tempfile.TemporaryDirectory() as d:
                got, written = self.listener(level, d, text="Lotus, unmute.")
                self.assertEqual(len(written), 1, level); self.assertNotIn("muted", written[0])

    def test_paused_lines_are_not_whispers_context(self):
        """A paused call's lines must not become the next utterance's prompt: on 2026-11-17 they did, and one
        invented "Lotus." grew until every line, even a partner's clear sentence, came out as Lotus, again and again."""
        for level, fed in ((None, True), ("agent", True), ("recording", False)):
            with tempfile.TemporaryDirectory() as d:
                self.listener(level, d, text="the other games have done", wakes=lambda ln: False)
                self.assertEqual(list(self.lis.said), ["the other games have done"] if fed else [], level)

    def test_prompt_echo_is_not_fed_back(self):
        import listen
        with tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "VOCAB", {"maya", "lena", "lotus"}):
            self.listener(None, d, text="Lotus. Lotus. Lotus.")
            self.assertEqual(list(self.lis.said), [])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "VOCAB", {"maya", "lena", "lotus"}):
            self.listener(None, d, text="Lotus, what's Lena on today?")
            self.assertEqual(list(self.lis.said), ["Lotus, what's Lena on today?"])

    def test_name_that_wont_wake_it_isnt_written_while_paused(self):
        with tempfile.TemporaryDirectory() as d:
            got, written = self.listener("recording", d, text="Lotus. Lotus. Lotus. Lotus.", wakes=lambda ln: False)
            self.assertEqual((len(got), written), (1, []))      # Room still checks it; nothing is kept


class Vocabulary(unittest.TestCase):
    """listen.vocabulary: a design partner's Whisper hint before it has a word list of its own."""
    def hint(self, cfg):
        import listen
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "company"))
            if cfg is not None:
                with open(os.path.join(d, "company", "config.json"), "w") as f: f.write(cfg if isinstance(cfg, str) else json.dumps(cfg))
            return listen.vocabulary(d)

    def test_people_and_company(self):
        cfg = {"company_info": {"name": "Acme"}, "people": [{"name": "Maya"}, {"name": "Theo"}, {"name": "Lena"}]}
        self.assertEqual(self.hint(cfg), "Maya, Theo, Lena, Acme, Lotus.")

    def test_no_config(self):
        self.assertEqual(self.hint(None), "Lotus.")
        self.assertEqual(self.hint("not json"), "Lotus.")
        self.assertEqual(self.hint({"people": [{"name": " "}, "x", {"name": "Lotus"}]}), "Lotus.")


if __name__ == "__main__":
    unittest.main()
