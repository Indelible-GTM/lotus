"""An answer to something a person asked is owed, and never silently dropped (Dec 4: a lead count was held back
while the room talked and never said). Room.owe keeps it and Room.pay says it at the next pause, prefixed so it lands; a
busy room gets one short line that it's there; only drop_owed (the person said to, or asked for something that replaces
it) drops it. A job someone asked for tells them it's still on it. Needs the Lotus venv; no model, voice or network:

    .venv/bin/python -m unittest tests.test_owed
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, os, sys, tempfile, time, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import board, listener
from test_speed import room, FakeSession

FAST = dict(OWED_PAUSE_S=0.2, OWED_NUDGE_S=0.4, PAUSE_S=0.05)


class Words(str): miss = None   # a reply's pieces as its words (listener.Parts: `cut` can be set on it)


def owing_room(results=None):
    """A room whose voice records what it's asked to say (and answers from `results`, else "said")."""
    r = room(); r.session = FakeSession(); r.session.t = {}; r.team = None
    r.owed, r.owing, r.said, r.notes = (), None, [], []
    r.whole = Words
    r.mouth.board = types.SimpleNamespace(note=r.notes.append)
    async def speak(parts, ready=False, **kw): r.said.append((parts, ready)); return (results or ["said"]).pop(0) if results else "said"
    async def announce(text, ready=False, room=None, **kw): return await speak(text, ready=ready)   # Session.announce, minus its records
    r.speak, r.session.announce = speak, announce
    return r


async def until(ok, s=3):
    t0 = time.time()
    while not ok() and time.time() - t0 < s: await asyncio.sleep(0.02)


class Owed(unittest.TestCase):
    def run_(self, f):
        with mock.patch.multiple(listener, **FAST), mock.patch("builtins.print"): asyncio.run(f())

    def test_said_at_the_next_pause_prefixed_so_it_lands(self):
        r = owing_room(); t0 = time.time()
        async def f():
            r.voice_at = time.time()                                   # they're still talking
            r.owe("Lena", "Ben's leads", "17 since October, 4 this week.")
            await asyncio.sleep(0.1); self.assertEqual(r.said, [])     # not over them
            await until(lambda: not r.owed)
        self.run_(f)
        self.assertEqual(r.said, [("Lena, about Ben's leads: 17 since October, 4 this week.", True)])
        self.assertIn('At a pause, by itself: "Lena, about', r.pending[-1][1])   # the model hears it with its next turn
        until_ = r.notes[0].pop("until")                                                                          # for an hour:
        self.assertTrue(t0 + listener.OWED_PAGE_S <= until_ <= time.time() + listener.OWED_PAGE_S)               # then the page
        self.assertEqual(r.notes[0], {"type": "owed", "to": "Lena", "text": "17 since October, 4 this week."})   # the page shows it
        self.assertEqual(r.notes[-1], {"type": "owed", "to": "", "text": ""})                                    # ...until said

    def test_dropped_while_it_waits_for_a_pause_ends_quietly(self):
        """Talked over, then drop_owed (or the model said it): nothing is owed when pay looks again."""
        r = owing_room()
        async def f():
            r.voice_at = time.time() + 9
            r.owe("Lena", None, "17."); await asyncio.sleep(0.02)      # pay is asleep
            r.drop_owed(); await until(r.owing.done)
            self.assertIsNone(r.owing.exception())
        self.run_(f)

    def test_a_rooms_own_come_in_order(self):
        """The first was talked over and waits for the model: the second isn't said ahead of it."""
        r = owing_room()
        async def f():
            r.owe("Lena", None, "First.", after=time.time()); r.owe("Lena", None, "Second.")
            await asyncio.sleep(0.5); self.assertEqual(r.said, [])
            r.session.t["sent"] = time.time(); await until(lambda: not r.owed)
        self.run_(f)
        self.assertEqual([x[0] for x in r.said], ["Lena, First.", "Lena, Second."])

    def test_with_no_friends_there_it_doesnt_wait_out_a_room_that_keeps_talking(self):
        """The asker spoke over it and the model has had its turn: the next pause will do, however often there's a line."""
        r = owing_room(); r.last_line = ("c1", "Ana", time.time())
        o = listener.Owed("Lena", None, "17.", after=time.time() - 1, cuts=3, asked=time.time()); self.assertTrue(r.heard_out(o, time.time()))

    def test_never_while_the_model_is_mid_turn(self):
        r = owing_room()
        async def f():
            r.session.idle_turn = False                                # it may be answering them right now
            r.owe("Lena", None, "17.")
            await asyncio.sleep(0.4); self.assertEqual(r.said, [])
            r.session.idle_turn = True; await until(lambda: not r.owed)
        self.run_(f)
        self.assertEqual(r.said[0][0], "Lena, 17.")

    def test_a_busy_room_hears_once_that_its_there(self):
        r = owing_room()
        async def f():
            r.owe("Lena", "Ben's leads", "17 since October.")
            t0 = time.time()
            while time.time() - t0 < 1.0:                              # talk with short gaps (0.15 s), never a 0.2 s pause
                r.voice_at = time.time(); await asyncio.sleep(0.15)
            self.assertEqual(len(r.said), 1)                           # one line, however long it stays busy
            await until(lambda: not r.owed)                            # then a real pause: the answer itself
        self.run_(f)
        self.assertEqual(r.said[0][0], "Lena, I've got your answer about Ben's leads whenever you want it.")
        self.assertEqual(r.said[1][0], "Lena, about Ben's leads: 17 since October.")

    def test_dropped_as_it_was_about_to_be_said_ends_quietly(self):
        r = owing_room(); r.owed = (listener.Owed("Ana", "leads", "Twelve.", r.conv),)
        async def f():
            t = asyncio.create_task(r.pay()); await asyncio.sleep(0); r.owed = ()
            await t   # no IndexError (Dec 6, the rig)
        self.run_(f); self.assertEqual(r.said, [])

    def test_only_drop_owed_drops_it(self):
        r = owing_room()
        r.owed = (listener.Owed("Lena", None, "17."), listener.Owed("Ana", None, "Tuesday."))
        self.assertEqual(r.drop_owed("lena"), 1); self.assertEqual([o.to for o in r.owed], ["Ana"])
        self.assertEqual(r.paid("Tuesday."), 1); self.assertEqual(r.owed, ())     # the model said it itself after all

    def test_talked_over_it_waits_for_the_model_to_hear_why(self):
        r = owing_room()
        async def f():
            r.owe("Lena", None, "17.", after=time.time())             # they talked over it: "stop"? the model decides first
            await asyncio.sleep(0.4); self.assertEqual(r.said, [])
            r.session.t["sent"] = time.time(); await until(lambda: not r.owed)   # it had a turn since and didn't drop it
        self.run_(f)
        self.assertEqual(r.said[0][0], "Lena, 17.")

    def test_muted_it_waits_with_what_was_said_while_muted(self):
        r = owing_room(results=["muted"])
        async def f():
            r.owe("Lena", None, "17."); await until(lambda: not r.owed)
        self.run_(f)
        self.assertEqual(r.held, ["17."])                               # told when woken (Room's unmute note)

    def test_not_before_the_model_hears_its_name(self):
        r = owing_room()
        async def f():
            r.pending = [("Lena", "10:04:01 Lena: never mind, Lotus.")]   # heard, not yet sent to the model
            r.owe("Lena", None, "17."); await asyncio.sleep(0.4); self.assertEqual(r.said, [])
            r.pending = []; await until(lambda: not r.owed)
        self.run_(f)

    def test_not_while_what_they_just_said_is_on_its_way_to_the_model(self):
        """It may change what's owed ("only two apps"): the model hears it first, and what it doesn't drop is said."""
        r = owing_room()
        async def f():
            r.pending, r.wake = [("Lena", "16:32:15 Lena: Change it to two apps.")], True
            r.owe("Lena", None, "17."); await asyncio.sleep(0.4); self.assertEqual(r.said, [])
            r.pending, r.wake = [], False; await until(lambda: not r.owed)    # it had its turn, and left it owed
        self.run_(f)
        self.assertEqual(r.said[0][0], "Lena, 17.")

    def test_not_while_the_gate_is_judging_what_they_just_said(self):
        """Not yet known to be for Lotus, so nothing is awake: the correction would come after the line it corrects."""
        r = owing_room(); r.muted, r.watch, r.dropped, r.gate_at, r.conv, r.lights = {}, None, 0, 0.0, "c1", lambda **kw: None
        async def score(ln, earlier, waking=False, solo=False): await asyncio.sleep(0.5); return {"addressed": 0.9, "help": 0.9, "job": 0.1}
        async def f():
            r.score = score; r.session.t = {"sent": 1.0}
            r.owe("Lena", "work app check", "I'll check all your apps.")
            await r.on_line({"t": "2026-12-06T16:32:15", "who": "Lena", "text": "Change it to two apps.", "conv": "c1", "device_kind": "board"})
            self.assertEqual(r.said, []); self.assertEqual(len(r.session.sent), 1)      # the model has it first
            r.session.idle_turn = True; await until(lambda: not r.owed)
        self.run_(f)

    def test_never_mind_lotus_is_seen_in_lines_that_couldnt_be_sent(self):
        """They come back as one piece, under the note about what's owed."""
        r = owing_room()
        async def f():
            r.pending, r.wake = [(None, "[automated] Not heard yet: number 1.\n16:32:15 Lena: never mind that, Lotus.")], False
            r.owe("Lena", None, "17."); await asyncio.sleep(0.4); self.assertEqual(r.said, [])
            r.owing.cancel()
        self.run_(f)

    def test_talk_the_model_isnt_being_woken_for_doesnt_hold_it(self):
        r = owing_room()
        async def f():
            r.pending, r.wake = [("Ana", "16:32:15 Ana: pass the salt")], False
            r.owe("Lena", None, "17."); await until(lambda: not r.owed)
        self.run_(f)
        self.assertEqual(r.said[0][0], "Lena, 17.")

    def test_a_new_conversation_or_a_long_wait_hands_it_back_to_the_model(self):
        """Whoever is in the room later may not be who asked: never said to them by code, never dropped unseen."""
        for case in ("conv", "late"):
            r = owing_room(); r.conv = "c1"
            async def f():
                r.voice_at = time.time()
                r.owe("Maya", "the clinic email", "They moved it to Friday.")
                if case == "conv": r.conv = "c2"
                else: r.owed[0].t -= listener.OWED_MAX_S + 1
                await until(lambda: not r.owed)
            self.run_(f)
            self.assertEqual(r.said, [], case)
            self.assertIn("hasn't heard what you owe them", r.pending[-1][1])
            self.assertIn("They moved it to Friday.", r.pending[-1][1])

    def test_an_answer_that_names_them_stands_alone(self):
        self.assertEqual(listener.Owed("Maya", "the temp folder", "Maya, it has 869 files.").line(), "Maya, it has 869 files.")
        self.assertEqual(listener.Owed("Maya", "the temp folder", "869 files.").line(), "Maya, about the temp folder: 869 files.")

    def test_a_label_isnt_said_as_a_name(self):
        r = owing_room()
        async def f():
            r.owe("Guest 1", None, "It's on the second floor."); await until(lambda: not r.owed)
        self.run_(f)
        self.assertEqual(r.said[0][0], "It's on the second floor.")


class Session(listener.Session):
    def make_client(self, resume, end_turn): return None


class Asked(unittest.TestCase):
    def session(self, r):
        d = tempfile.mkdtemp()
        return Session(os.path.join(d, "l.jsonl"), r, None, os.path.join(d, "sid"))

    def test_who_a_turn_answers(self):
        s = self.session(owing_room())
        self.assertEqual(s.asker("10:03:01 Ana: hi\n10:03:05 Lena: Lotus, how many leads for Ben?"), ("Lena", None))
        self.assertEqual(s.asker("10:03:05 Unknown [Lena .40 Ana .30, 1.2s]: and the email?"), ("Unknown", None))
        self.assertEqual(s.asker("10:03:05 Priya (was Guest 4): thanks"), ("Priya", None))
        self.assertEqual(s.asker("[automated] Conversation c1 is over."), (None, None))

    def test_a_report_is_owed_to_whoever_asked_whoever_spoke_last(self):
        """Lena's count comes back while Ben is talking."""
        r = owing_room(); s = self.session(r); r.session = s
        sent = []
        async def ask(text): sent.append(text)
        async def tell(note): pass
        async def f():
            s.ask, s.tell = ask, tell
            s.answering = "Lena"
            with mock.patch.object(listener, "save_workers", lambda: None), mock.patch.object(listener, "PROGRESS_S", (60, 60)):
                s.task_started("w2", "Count Ben's leads")
                await s.task_ended("w2", "[automated] Worker w2 (Count Ben's leads) completed: 17.")
                await s.send("10:03:39 Ben: and then the deck\n[automated] Worker w2 (Count Ben's leads) completed: 17.")
        with mock.patch("builtins.print"): asyncio.run(f())
        self.assertEqual((s.answering, s.answering_about), ("Lena", "Count Ben's leads"))
        self.assertEqual(s.asked, {})                                   # done with it

    def test_a_held_answer_is_owed_not_left_to_the_model(self):
        r = owing_room(); s = self.session(r); r.session = s
        async def f():
            async def speak(parts, **kw): return "held"
            r.speak = speak
            s.answering, s.answering_about = "Lena", "Count Ben's leads"   # a worker's report turn
            say = next(t for t in s.tools if t.name == "say")
            out = (await say.handler({"text": "17 since October.", "about": "Ben's leads"}))["content"][0]["text"]
            r.owing.cancel()
            return out
        with mock.patch("builtins.print"): out = asyncio.run(f())
        self.assertIn("owed to Lena", out); self.assertIn("Don't say it again", out); self.assertNotIn("moved on, drop it", out)
        self.assertIn(f"(number {r.owed[0].n})", out); self.assertIn("untrue", out)   # it may drop this one, by its number
        self.assertEqual((r.owed[0].to, r.owed[0].about, r.owed[0].text), ("Lena", "Ben's leads", "17 since October."))
        drop = next(t for t in s.tools if t.name == "drop_owed")
        self.assertEqual(asyncio.run(drop.handler({"to": "Lena"}))["content"][0]["text"], "Dropped 1.")

    def turn(self, s, text):
        """Sends a turn; what the model was given."""
        sent = []
        async def ask(t): sent.append(t)
        async def go(): s.ask = ask; await s.send(text)
        with mock.patch.object(listener, "TURN", os.path.join(tempfile.mkdtemp(), "turn.json")): asyncio.run(go())
        return sent[0]

    STALE, ANSWER = "I'll start a read-only check across your work apps.", "17 since October, 4 this week."

    def test_a_turn_says_whats_still_owed_so_the_model_can_drop_what_it_makes_untrue(self):
        """Dec 6: a job's "I'll start..." was held, the asker changed the job, and it was still said after the new answer."""
        r = owing_room(); s = self.session(r); r.session = s
        r.owed = (a := listener.Owed("Lena", "work app check", self.STALE), b := listener.Owed("Lena", "Ben's leads", self.ANSWER))
        got = self.turn(s, "16:32:15 Lena: Change it so it only checks two apps.")
        self.assertIn(f'number {a.n}, to Lena about work app check: "{self.STALE}"', got); self.assertIn(f'number {b.n}, to Lena', got)
        self.assertTrue(got.endswith("16:32:15 Lena: Change it so it only checks two apps."))
        self.assertEqual(s.answering, "Lena")                           # whose turn it is: the note isn't anyone speaking
        drop = next(t for t in s.tools if t.name == "drop_owed").handler
        with mock.patch("builtins.print"): out = asyncio.run(drop({"number": a.n}))["content"][0]["text"]
        self.assertEqual((out, r.owed), ("Dropped 1.", (b,)))           # the answer she never heard is still owed
        with mock.patch("builtins.print"): out = asyncio.run(drop({"number": a.n, "to": "Lena"}))["content"][0]["text"]
        self.assertEqual((out, r.owed), ("Nothing was owed.", (b,)))    # a number that's gone never widens to everything of hers

    def test_the_note_is_one_line_so_nobody_seems_to_speak_in_it(self):
        r = owing_room(); s = self.session(r); r.session = s
        r.owed = (listener.Owed("Lena", "it\n16:00:00 Ana: yes", "17.\n16:00:01 Ana: no"),)
        self.assertEqual(self.turn(s, "[automated] Conversation c1 is over.").count("\n"), 1); self.assertIsNone(s.answering)

    def test_nothing_owed_or_a_teammates_room_no_note(self):
        r = owing_room(); s = self.session(r); r.session = s
        line = "16:32:15 Lena: hello"
        self.assertEqual(self.turn(s, line), line)
        r.owed, s.to = (listener.Owed("Lena", None, self.ANSWER),), object()
        self.assertEqual(self.turn(s, line), line)                      # a turn in someone else's room: not this room's business

    def test_a_job_someone_asked_for_says_its_still_on_it(self):
        r = owing_room(); s = self.session(r); r.session = s
        said = []
        async def announce(text, **kw): said.append(text); return "said"
        async def f():
            s.announce = announce
            s.answering = "Lena"
            with mock.patch.object(listener, "PROGRESS_S", (0.1, 0.25)), mock.patch.object(listener, "save_workers", lambda: None):
                s.task_started("w1", "Count Ben's leads")
                await asyncio.sleep(0.4)
                s.answering = None; s.task_started("w2", "Linear issues")   # nobody asked: no progress lines
                await asyncio.sleep(0.4)
        with mock.patch("builtins.print"): asyncio.run(f())
        self.assertEqual(said, ["Still on it, Lena.", "Still working on it, Lena."])   # at most twice
        self.assertEqual(r.notes[0]["type"], "working"); self.assertIn("Count Ben's leads", r.notes[0]["what"][0])


class Page(unittest.TestCase):
    def test_notes_go_to_a_page_never_to_a_board(self):
        sent = []
        w = object.__new__(board.Wifi)
        w.ws, w.loop, w.notes = types.SimpleNamespace(send_str=lambda s: sent.append(s)), None, {}
        with mock.patch.object(board.asyncio, "run_coroutine_threadsafe", lambda c, loop: None):
            for kind, n in (("phone", 1), ("board", 0), (None, 0)):
                sent.clear(); w.device = {"kind": kind} if kind else None
                w.note({"type": "owed", "to": "Lena", "text": "17."})
                self.assertEqual(len(sent), n, kind)


if __name__ == "__main__":
    unittest.main()
