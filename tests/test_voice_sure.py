"""The second look and "probably" (voicelevels.py) in the room: what a late answer changes, and what "probably" never does.

    .venv/bin/python -m unittest discover -s tests -p test_voice_sure.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, collections, concurrent.futures, datetime, os, tempfile, threading, time, unittest
from unittest import mock
import numpy as np

import test_presence as tp   # puts the repo and relay/ on sys.path
import test_visits as tv
import gate, listen, listener, presence, speaker, telemetry, visits, voicelevels as vl
from test_presence import until
from test_speed import FakeSession, room as bare_room

SCORES = {"Ana": .42, "Ben": .35, "Cy": .30}


def unsure(text="Lotus, email the lease to Dana.", n=1, **kw):
    return {"t": datetime.datetime.now().isoformat(timespec="seconds"), "conv": "c1", "who": None, "text": text, "dur": 6.0, "top": .42, "lead": .07,
            "spread": .1, "scores": dict(SCORES), "near": "p-ana", "enrolled": 3, "n": n, **kw}


def answer(name=None, pid=None, top=.6, near="p-ana", ms=900, scores=None):
    f = concurrent.futures.Future()
    f.set_result(({"name": name, "pid": pid, "near": near, "enrolled": 3, "top": top, "lead": .3, "spread": .3, "scores": scores or {"Ana": top, "Ben": .2, "Cy": .1}}, ms))
    return f


class Late(unittest.TestCase):
    """A room that isn't paired."""
    def setUp(self):
        self.r = bare_room(); self.r.looking = set(); self.r.team = None; self.r.watch = None; self.r.scoring = []
        self.r.last_line = ("c1", None, time.time())

    def has(self, ln):
        self.r.recent.append(ln); self.r.pending.append(self.r.to_wait(ln)); self.r.looking.add(ln["n"]); return ln

    def test_a_sure_look_names_the_line_wherever_it_still_is(self):
        ln = self.has(unsure(guest="Guest 1", conv_who="Ana")); self.r.voice_settled(1, answer("Ana", "p-ana"))
        self.assertEqual((ln["who"], ln["pid"], ln.get("guest"), ln.get("conv_who")), ("Ana", "p-ana", None, None))
        self.assertEqual(self.r.last_line[1], "p-ana"); self.assertIn(" Ana [Ana .60", self.r.pending[0][1]); self.assertEqual(self.r.looking, set())

    def test_an_older_line_found_to_be_the_owners_isnt_the_newest_one(self):
        self.has(unsure()); self.r.recent.append(unsure("Do it now.", n=2)); self.r.voice_settled(1, answer("Ana", "p-ana"))
        self.assertIsNone(self.r.last_line[1])

    def test_probably_names_nobody(self):
        ln = self.has(unsure()); self.r.voice_settled(1, answer(top=.45))
        self.assertEqual(ln["probably"], "Ana"); self.assertIsNone(ln["who"]); self.assertIsNone(speaker.voice_key(ln))
        self.assertIsNone(self.r.last_line[1]); self.assertIn("Unknown [Ana .42", self.r.pending[0][1]); self.assertNotIn("probably", self.r.pending[0][1])

    def test_the_hint_is_in_what_lotus_is_sent(self):
        ln = self.has(unsure(guest="Guest 2", probably="Ana")); text = "10:00:00 Ben: Hi.\n" + listener.heard(ln)
        self.assertIn(" Guest 2 [probably Ana; Ana .42 Ben .35 Cy .30, 6.0s]: Lotus, email", self.r.hints(text))
        ln["who"] = "Ana"; self.assertEqual(self.r.hints(text), text)

    def test_a_voice_given_a_name_keeps_it(self):
        ln = self.has(unsure(guest="Priya")); self.r.voice_settled(1, answer(top=.45)); self.assertNotIn("probably", ln)

    def test_a_dropped_or_failed_look_changes_nothing(self):
        ln = self.has(unsure()); was = dict(ln)
        f = concurrent.futures.Future(); f.cancel(); self.r.voice_settled(1, f)
        g = concurrent.futures.Future(); g.set_exception(RuntimeError("x")); self.r.voice_settled(1, g)
        self.r.voice_settled(99, answer("Ana", "p-ana")); self.assertEqual(ln, was)

    def test_check_voice_waits_and_names_or_lets_it_ask(self):
        async def f():
            ln = self.has(unsure()); at = ln["t"][11:19]
            asyncio.get_running_loop().call_later(0.15, self.r.voice_settled, 1, answer("Ana", "p-ana"))
            self.assertIn("That was Ana", await self.r.check_voice(at))
            self.r.recent.clear(); at = self.has(unsure(n=2))["t"][11:19]; self.r.voice_settled(2, answer(top=.45))
            said = await self.r.check_voice(at); self.assertIn("Still not sure", said); self.assertIn("isn't proof", said)
            self.assertIn("No line", await self.r.check_voice("01:01:01"))
        asyncio.run(f())

    def test_a_stuck_look_doesnt_hold_a_request_for_long(self):
        async def f():
            self.has(unsure()); t0 = time.time(); await self.r.voice_looked(); self.assertLess(time.time() - t0, 1)
        with mock.patch.object(listener, "LOOK_S", 0.3): asyncio.run(f())

    def test_a_look_done_as_the_line_is_handed_over_comes_after_it(self):
        order = []; self.r.loop = asyncio.new_event_loop(); self.addCleanup(self.r.loop.close)
        async def on_line(ln, end): order.append("line")
        async def f():
            self.r.line(unsure(), look=answer("Ana", "p-ana")); self.r.line(unsure(n=2), took=900); await asyncio.sleep(.05)
        with mock.patch.multiple(self.r, create=True, on_line=on_line, voice_settled=lambda *a: order.append("look"), took=lambda *a: order.append("took")):
            self.r.loop.run_until_complete(f())
        self.assertLess(order.index("line"), order.index("look")); self.assertEqual(order[-1], "took")

    def owner(self, *then, looked=None):
        """Whether Session.looked lets the request through: an unnamed line, then what happens meanwhile (`then`), and its look's answer."""
        s = object.__new__(listener.Session); s.speak, s.conv = self.r, "c1"
        async def f():
            self.has(unsure("Lotus, connect Notion.")); loop = asyncio.get_running_loop()
            for fn in then: fn() if fn == self.lotus else loop.call_later(.05, fn)
            loop.call_later(.15, self.r.voice_settled, 1, looked); return await s.looked()
        with mock.patch.object(listener, "owner_key", lambda: "p-ana"), mock.patch.object(listener, "LOOK_S", 1): return asyncio.run(f())

    def lotus(self): self.r.recent.append({"t": "2026-12-08T09:00:00", "who": "Lotus", "text": "One moment.", "lotus": True})

    def ana(self):
        self.r.recent.append(unsure("Sorry, what?", n=2, who="Ana", pid="p-ana")); self.r.last_line = ("c1", "p-ana", time.time())

    def test_the_owners_own_request_passes_once_their_voice_is_known(self):
        self.assertTrue(self.owner(looked=answer("Ana", "p-ana")))

    def test_it_passes_though_lotus_spoke_meanwhile(self):
        self.assertTrue(self.owner(self.lotus, looked=answer("Ana", "p-ana")))

    def test_a_guests_request_doesnt_pass_on_what_the_owner_says_during_the_wait(self):
        self.assertFalse(self.owner(self.ana, looked=answer(top=.3)))

    def test_a_line_named_while_the_gate_has_it_leaves_nothing_behind(self):
        async def f():
            ln = unsure(); self.r.looking.add(1)
            async def screen(*a, **kw): self.r.voice_settled(1, answer("Ana", "p-ana")); return None
            async def flush(): pass
            with mock.patch.multiple(self.r, create=True, screen=screen, flush=flush): await self.r.on_line(ln)
            self.assertIn(" Ana [", self.r.pending[-1][1]); self.assertEqual(list(self.r.scoring), [])
        asyncio.run(f())

    def test_a_line_that_wasnt_counted_takes_nothing_off_the_counts(self):
        c = vl.Counts(); self.r.watch = mock.Mock(levels=lambda conv: c)
        self.has(unsure()); self.r.voice_settled(1, answer("Ana", "p-ana")); self.assertEqual(set(c.props().values()), {0})

    def test_switched_off_lotus_is_told_nothing_of_it(self):
        self.assertIn("check_voice", listener.unsure_voices())
        with mock.patch.dict("os.environ", LOTUS_VOICE_LEVELS="0"): self.assertEqual(listener.unsure_voices(), "")


class Ears(unittest.TestCase):
    """listen.Listener.line, with a long look that is done, still running, or not to be used."""
    def setUp(self):
        self.lis = lis = object.__new__(listen.Listener); self.got, self.level, self.dir = [], [None], tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup); os.makedirs(os.path.join(self.dir.name, "logs"))
        lis.t0, lis.n, lis.last_end, lis.conv, lis.t_heard = datetime.datetime(2026, 12, 8, 9), 0, None, None, time.time()
        lis.said, lis.guests, lis.spk, lis.looks = collections.deque(maxlen=6), None, mock.Mock(), mock.Mock()
        lis.room = mock.Mock(mute_level=lambda: self.level[0], names_lotus=lambda l: False, line=lambda ln, **kw: self.got.append((ln, kw)))
        for p in (mock.patch.object(listen, "HERE", self.dir.name), mock.patch.object(listen, "holds", lambda r: True), mock.patch.object(speaker, "save_vector")):
            m = p.start(); self.addCleanup(p.stop)
        self.save = m

    def say(self, look):
        first = {"name": None, "pid": None, "top": .40, "lead": .1, "spread": .1, "near": "p-ana", "enrolled": 3, "value": .56, "emb": {"x": 1},
                 "scores": {"Ana": .40, "Ben": .32, "Cy": .28}}
        self.lis.line(0, {"id": first, "who": None, "text": "The lease is fine.", "start": 0, "end": 6 * listen.SR, "look": look})
        return self.got[-1]

    def test_a_look_done_in_time_names_the_line_and_feeds_no_voiceprint(self):
        ln, kw = self.say(answer("Ana", "p-ana")); self.assertEqual((ln["who"], ln["pid"], kw), ("Ana", "p-ana", {"look": None, "took": 900}))
        self.assertIsNone(self.save.call_args[0][3])

    def test_one_still_running_goes_with_the_line_as_it_is(self):
        f = concurrent.futures.Future(); ln, kw = self.say(f)
        self.assertIsNone(ln["who"]); self.assertNotIn("probably", ln); self.assertIs(kw["look"], f)   # over 3 s: not before the long look
        self.assertIsNone(self.save.call_args[1]["pid"])

    def test_not_sure_is_at_most_probably(self):
        ln, _ = self.say(answer(top=.45)); self.assertEqual((ln["who"], ln.get("pid"), ln["probably"]), (None, None, "Ana"))
        self.assertEqual(self.save.call_args[0][1], None)

    def test_nothing_is_looked_at_while_recording_is_paused(self):
        self.level[0] = "recording"; f = concurrent.futures.Future(); _, kw = self.say(f); self.assertTrue(f.cancelled()); self.assertEqual(kw, {})

    def test_early_lines_that_arent_used_take_their_looks_with_them(self):
        for done in (True, False):   # the lines were ready, or come later
            look, f = concurrent.futures.Future(), concurrent.futures.Future(); f.set_running_or_notify_cancel(); self.lis.ahead, self.lis.stale = f, threading.Event()
            if done: f.set_result([{"look": look}, {}])
            self.lis.drop_ahead(); self.assertIsNone(self.lis.ahead)
            if not done: f.set_result([{"look": look}, {}])
            self.assertTrue(look.cancelled()); self.assertTrue(self.lis.stale.is_set())

    def test_a_look_done_before_recording_was_paused_isnt_used(self):
        self.level[0] = "recording"; ln, kw = self.say(answer("Ana", "p-ana")); self.assertIsNone(ln["who"]); self.assertEqual(kw, {})

    def test_two_threads_can_ask_while_the_voiceprints_change(self):
        import test_guests as tg
        c = tg.Centroid(); c.setUp(); self.addCleanup(c.doCleanups); s = c.sid(c.write(["Ana", "Bo", "Cy"])); s.embed = lambda pcm: dict(c.voice["Bo"]); bad = []
        def ask():
            for _ in range(300):
                if s.identify(np.zeros(32000, np.int16), vl.LONG_S)["name"] != "Bo": bad.append(1)
        ts = [threading.Thread(target=ask) for _ in range(2)]; [x.start() for x in ts]
        for people in (["Bo"], ["Cy", "Bo", "Ana"], ["Ana", "Bo"]) * 3:
            c.write(people)
            with s.lock: s.load()
        [x.join() for x in ts]; self.assertEqual(bad, [])


class Counted(unittest.TestCase):
    def test_the_conversations_numbers(self):
        got = []; w = telemetry.Watch(send=lambda k, **p: got.append((k, p)))
        w.line("c1", None, "hello there you"); c = w.levels("c1"); c.line(vl.UNKNOWN); c.looked(vl.UNKNOWN, vl.SURE, 900); c.asked()
        self.assertIsNone(w.levels("c2")); w.end(); p = got[0][1]
        self.assertEqual((p["unknown_lines"], p["sure_lines"], p["none_lines"], p["long_sure"], p["long_ms"], p["asked_who"]), (1, 1, 0, 1, 900, 1))
        self.assertLessEqual(set(p), set(telemetry.SCHEMA["conversation"]))


class There(unittest.TestCase):
    """Who keeps a conversation, in Ana's paired room."""
    setUp, tearDown, turns, linked = (getattr(tp.Rooms, n) for n in ("setUp", "tearDown", "turns", "linked"))
    hear, run_rooms = tp.Rooms.hear, tp.Rooms.run_rooms

    def line(self, r, text, who, n, **kw):
        s = {"Ana": .30, "Ben": .42, "Cy": .25}
        return self.hear(r, n, None, text, pid=None, n=n, dur=6.0, scores=s, top=.42, lead=.12, spread=.15, near=tv.PEOPLE[who], enrolled=3, **kw)

    def test_probably_gives_nobody_the_conversation_and_a_sure_look_does(self):
        async def f(rooms, *a):
            ana = rooms["Ana"]; ben = tv.PEOPLE["Ben"]; book = lambda: ana.team.notebook
            await self.hear(ana, 0, "Ana", "Morning."); ana.looking.update({1, 2})
            await self.line(ana, "I think the lease is fine as it stands.", "Ben", 1); e = book().entries[-1]; was = dict(e)
            ana.voice_settled(1, answer(top=.45, near=ben, scores={"Ana": .2, "Ben": .45, "Cy": .1}))
            self.assertEqual(ana.recent[-1]["probably"], "Ben"); self.assertEqual({**e, "line": None}, {**was, "line": None})
            self.assertEqual(presence.view(book(), ben), []); self.assertNotIn("probably", e["text"])
            await self.line(ana, "And the deposit is two months.", "Ben", 2); e = book().entries[-1]; self.assertIsNone(e["whose"])
            ana.voice_settled(2, answer("Ben", ben, near=ben, scores={"Ana": .2, "Ben": .6, "Cy": .1}))
            self.assertEqual((e["whose"], e["who"]), (ben, "Ben")); self.assertEqual([x["seq"] for x in presence.view(book(), ben)], [e["seq"]])
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_goodbye_named_late_is_still_one(self):
        """Ben says in words only the model knows that he's going out, and is named late: what's said while he's out isn't his."""
        bye = "I'm going to stretch my legs."
        async def leaving(client, earlier, ln): self.assertNotIn(ln, earlier); return .9 if ln["text"] == bye else .02
        async def f(rooms, *a):
            ana, ben = rooms["Ana"], tv.PEOPLE["Ben"]; ana.gate_on, ana.jev = True, object()
            await self.hear(ana, 0, "Ana", "Morning."); await self.hear(ana, .2, "Ben", "Hi Ana."); ana.looking.add(7)
            await self.line(ana, bye, "Ben", 7); e = ana.team.notebook.entries[-1]
            ana.voice_settled(7, answer("Ben", ben, near=ben, scores={"Ana": .2, "Ben": .6, "Cy": .1}))
            await until(lambda: e.get("bye")); await self.hear(ana, 8, "Ana", "He's gone. It's about Ben."); await self.hear(ana, 9, "Ben", "I'm here again.")
            self.assertNotIn("It's about Ben", " ".join(x["text"] for x in presence.view(ana.team.notebook, ben)))
        async def score(*a, **kw): return {"addressed": .0, "help": .0, "job": .0}
        with mock.patch.object(gate, "leaving", leaving), mock.patch.object(gate, "score", score): self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_friends_line_on_the_owners_phone_is_put_right(self):
        async def f(rooms, *a):
            ana, ben = rooms["Ana"], tv.PEOPLE["Ben"]; ana.looking.add(1)
            await self.line(ana, "The deposit is two months.", "Ben", 1, device="Ana's phone", device_kind="phone"); e = ana.team.notebook.entries[-1]
            self.assertEqual(e["whose"], ana.team.me)   # alone with her phone, an unnamed line counts as hers
            ana.voice_settled(1, answer("Ben", ben, near=ben, scores={"Ana": .2, "Ben": .6, "Cy": .1}))
            self.assertEqual((e["whose"], e["who"], e["line"]["own"]), (ben, "Ben", False)); self.assertEqual(presence.view(ana.team.notebook, ana.team.me), [])
            self.assertTrue(all(who == "Ben" for who, t in ana.pending if isinstance(t, visits.Heard)))
            with mock.patch.object(ana, "keep") as keep: await asyncio.sleep(.2); keep.assert_not_called()   # nor is it written to her disk
            self.assertNotIn("not_ours", e["line"])
        self.run_rooms(f, up=("Ana", "Ben"))


if __name__ == "__main__": unittest.main()
