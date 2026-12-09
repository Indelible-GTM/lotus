"""One Lotus answers a question in a room. Once, a friend's Lotus was answering at the owner's board when the owner's
job finished: that woke the owner's own Lotus, which was sent the question without the answer, and answered it too.

    .venv/bin/python -m unittest discover -s tests -p test_one_answer.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, re, threading, types, unittest
from unittest import mock

import test_presence as tp   # puts the repo and relay/ on sys.path
import clock, listener, visits
from test_presence import until

ASKED, AGAIN, ANSWER = "Do you think OpenAI is their customer?", "Why did you not answer that question?", "I think so, yes."
NEWS = "[automated] Worker w1 finished: the fund is 2 billion."


class OneAnswer(unittest.TestCase):
    """Ana's room (the owner, whose job finishes) with Ben there (the friend, whose Lotus is asked)."""
    setUp, tearDown, turns, linked, hear, run_rooms = (getattr(tp.Rooms, n) for n in ("setUp", "tearDown", "turns", "linked", "hear", "run_rooms"))

    def replay(self, f, speaks=True, between="Right."):
        """That moment again, 34 seconds of it. f(x) runs with Ben's Lotus on the second question: mid-answer, or (`speaks` False)
        still thinking. x.end() lets it finish, with nothing said if it was thinking; x.job() is the owner's job finishing, and gives
        what her Lotus is then sent. `between`: what she says meanwhile, which shows she's there for the questions."""
        async def go(rooms, say, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]; s = ben.session
            async def screen(ln, waking=False, **k): return None if waking or ln["text"] in (ASKED, AGAIN) or "Lotus" in ln["text"] else {}   # the gate
            ana.screen, play, go_on = screen, ana.mouth.play, threading.Event()
            def slow(parts): go_on.wait(10); return play(parts)
            async def answer(text):
                if AGAIN in text:
                    if speaks: await s.say({"text": ANSWER, "last": True})
                    else: await until(go_on.is_set)
                s.idle_turn = True; s.turn_over("sid-Ben", types.SimpleNamespace(duration_ms=1, duration_api_ms=1), 0.0, {})
            s.answer = answer
            at = lambda sec: 1 + sec / 60
            await self.hear(ana, at(0), "Ana", "They raised a lot."); await self.hear(ana, at(5), "Ben", "They did."); await self.linked(ana, "Ben")
            v = ana.team.links["ben"]; ana.team.asked_by["c1"] = v                                # it was last spoken to
            await self.hear(ana, at(14), None, ASKED); await until(lambda: len(self.turns(sent, "Ben")) == 1 and not v.out)   # it stays quiet
            if speaks: ana.mouth.play = slow
            await self.hear(ana, at(23), None, AGAIN); await until(lambda: len(self.turns(sent, "Ben")) == 2 and (ana.speaking or not speaks))
            if between: await self.hear(ana, at(30), "Ana", between)
            async def job():
                n = len(self.turns(sent, "Ana"))
                ana.session.task_started("w1", "look up the fund"); await ana.session.task_ended("w1", NEWS)
                await until(lambda: len(self.turns(sent, "Ana")) > n)
                return self.turns(sent, "Ana")[n]
            x = types.SimpleNamespace(ana=ana, v=v, played=played["Ana"], own=lambda: self.turns(sent, "Ana"), end=go_on.set, job=job, at=at)
            try: await f(x)
            finally:
                go_on.set()
                if ana.owing: ana.owing.cancel()
        clock.afternoon(self.run_rooms)(go, up=("Ana", "Ben"))

    def notes(self, turn): return [l for l in turn.splitlines() if l.startswith("[automated]") and "Ben's own Lotus" in l]
    def when(self, turn, text): return next(t for t, _, said in visits.lines_of(turn) if said == text)

    def test_her_job_finishes_while_his_lotus_is_answering(self):
        async def f(x):
            t = await x.job()
            self.assertIn(ASKED, t); self.assertIn(AGAIN, t); self.assertNotIn(ANSWER, t); self.assertIn(NEWS, t)
            [note] = self.notes(t); self.assertIn(self.when(t, AGAIN), note); self.assertIn("Don't answer", note)
            x.end(); await until(lambda: len(x.played) == 2); await asyncio.sleep(0.2)
            self.assertEqual(x.played, [ANSWER, "Ana, your job is done."]); self.assertEqual(len(x.own()), 1)   # answered: nothing to hand back
            await self.hear(x.ana, x.at(50), "Ana", "Lotus, thanks."); await until(lambda: len(x.own()) == 2)
            self.assertIn(f"Lotus (for Ben): {ANSWER}", x.own()[1]); self.assertEqual(self.notes(x.own()[1]), [])
        self.replay(f)

    def test_his_lotus_is_still_thinking_and_then_says_nothing(self):
        async def f(x):
            [note] = self.notes(t := await x.job()); self.assertEqual(len(x.own()), 1)
            x.end(); await until(lambda: len(x.own()) == 2)
            [back] = self.notes(x.own()[1]); self.assertIn(self.when(t, AGAIN), back); self.assertNotIn("Don't answer", back)
            await asyncio.sleep(0.2); self.assertEqual(len(x.own()), 2)                                          # told once
        self.replay(f, speaks=False)

    def test_his_lotus_says_nothing_and_hers_had_no_turn_meanwhile(self):
        async def f(x):
            x.end(); await until(lambda: not x.v.out); await asyncio.sleep(0.2); self.assertEqual(x.own(), [])   # as ever: not woken for it
        self.replay(f, speaks=False)

    def test_his_lotus_is_cut_off_and_the_room_still_owes_the_answer(self):
        async def f(x):
            x.ana.cut_after = 5; x.ana.mouth.play = lambda parts: False                                          # whatever plays next is talked over too
            with mock.patch.object(x.ana, "speak", mock.AsyncMock(return_value="stopped")):
                x.v.speak({"s": "s9", "owe": True}); await x.v.body({"t": "part", "s": "s9", "text": ANSWER}); await x.v.body({"t": "done", "s": "s9"})
                await until(lambda: any(o.by is x.v for o in x.ana.owed))
            x.end(); await until(lambda: not x.v.out)
            [note] = self.notes(await x.job()); self.assertIn("Don't answer", note)                              # it has the answer, and says it at a pause
            o = next(o for o in x.ana.owed if o.by is x.v); n = len(x.own()); x.v.said(o, o.text); x.v.back(o, "said")
            await asyncio.sleep(0.2); self.assertEqual(len(x.own()), n)
        self.replay(f, speaks=False)

    def test_the_link_drops_for_good(self):
        async def f(x):
            [_] = self.notes(await x.job())
            x.v.asked["again"] = True; x.v.gone("relay"); await until(lambda: len(x.own()) == 2)                 # it had been sent again already
            [back] = self.notes(x.own()[1]); self.assertNotIn("Don't answer", back)
        self.replay(f, speaks=False)

    def test_the_link_drops_and_the_question_goes_again(self):
        async def f(x):
            [_] = self.notes(await x.job())
            with mock.patch.object(x.v, "open"): x.v.gone("relay"); await asyncio.sleep(0.2)
            self.assertTrue(x.v.wake); self.assertEqual(len(x.own()), 1)                                         # still his Lotus's
            x.v.set("gone"); await x.ana.flush(); await until(lambda: len(x.own()) == 2)                         # it can't be reached after all
            [back] = self.notes(x.own()[1]); self.assertNotIn("Don't answer", back)
        self.replay(f, speaks=False)

    def test_she_asks_her_own_lotus_meanwhile(self):
        async def f(x):
            await self.hear(x.ana, x.at(32), "Ana", "Lotus, is OpenAI their customer?"); await until(lambda: x.own())
            [note] = self.notes(x.own()[0]); self.assertRegex(note, r"If Ana asks? you"); self.assertTrue(x.v.out)   # it didn't wait for his
            self.assertNotIn(self.when(x.own()[0], "Lotus, is OpenAI their customer?"), note)
        self.replay(f, speaks=False)

    def test_not_known_to_be_there_she_isnt_told_he_asked_anything(self):
        async def f(x):
            t = await x.job(); self.assertNotIn(AGAIN, t); self.assertEqual(self.notes(t), []); self.assertNotIn("Ben", t)
            x.end(); await until(lambda: not x.v.out); await asyncio.sleep(0.2); self.assertEqual(len(x.own()), 1)
        self.replay(f, speaks=False, between=None)

    def test_off_the_record_nothing_is_handed_back(self):
        async def f(x):
            [_] = self.notes(await x.job())
            x.ana.set_mute(5, "recording", "Ana asked"); x.end(); await until(lambda: not x.v.out); await asyncio.sleep(0.2)
            self.assertEqual(len(x.own()), 1)
        self.replay(f, speaks=False)


class EachQuestion(unittest.IsolatedAsyncioTestCase):
    """Each question is settled by itself, whatever else his Lotus has going. The room is a stand-in; the
    notebook, the visit and who is told what are the real ones."""
    def setUp(self):
        self.tasks, r = [], types.SimpleNamespace(conv="c1", hushed=0, owed=(), pending=[], wake=False, voiced=[], cut_after=9, looked=None, spoke_at=0, spoke_on=None)
        r.silenced, r.lights, r.event = lambda: False, lambda **k: None, lambda *a, **k: None
        r.flush = mock.Mock(side_effect=lambda: asyncio.sleep(0))
        r.later = lambda f, *a: self.tasks.append(asyncio.ensure_future(f(*a)))
        r.unowe = lambda gone: setattr(r, "owed", tuple(o for o in r.owed if not gone(o)))
        r.mouth = types.SimpleNamespace(make=lambda text, parts: text, t_first=0)
        r.spoke = lambda text, by="", label="Lotus", **k: self.team.notebook.add(text, kind=visits.SAID, by=by, whose=by, conv=r.conv, at=self.tick())
        r.answered = lambda: None
        def owe(name, about, text, by=None, early=None, device=None, miss=None, after=None, **k):
            o = listener.Owed(name, about, text, r.conv, by=by, **k); r.owed = (*r.owed, o); return o
        r.owe, self.room, self.at = owe, r, 0
        self.team = visits.Team(r, "ana", "Ana", 0, ""); self.team.wire = mock.Mock(); self.team.notebook = visits.Notebook(1)
        self.v = self.team.links["ben"] = visits.Visit(self.team, "Ben", "ben"); self.v.id, self.v.state, self.v.conv = "l1", "up", "c1"
        self.heard = {}   # what the room makes of each speech: a future
        async def speak(parts, *a, **k): return await self.heard[parts]
        r.speak = speak

    async def asyncTearDown(self):
        for t in self.tasks: t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def tick(self): self.at += 1; return self.at

    def ask(self, send=True, there=True):
        """Ben asks; it goes to his Lotus (or waits to), and Ana was there for it."""
        at = self.tick(); e = self.team.notebook.add(f"10:00:{at:02} Ben: Question {at}?", whose="ben", conv=self.room.conv, at=at); v = self.v
        if there: self.team.notebook.vouch("ana", [e["seq"]])
        if not v.wake: v.asked = {"lines": []}
        v.asked["lines"].append(e); v.wake = True
        if send: self.send()
        return e

    def send(self): self.team.turn(self.v)

    async def speaks(self, sid="s1", text="The answer."):
        """His Lotus has sent all of a speech. Gives how it's then heard: f("said"), f("stopped")..."""
        self.v.speak({"s": sid, "owe": True}); self.heard[self.v.speeches[sid][0]] = f = asyncio.get_running_loop().create_future()
        await self.v.body({"t": "part", "s": sid, "text": text}); await self.v.body({"t": "done", "s": sid}); await asyncio.sleep(0)
        async def end(how): f.set_result(how); await asyncio.sleep(0.1)
        return end

    def back(self):
        """The times of the questions Ana's Lotus has been given back."""
        return [t for _, n in self.room.pending for t in re.findall(r"10:00:\d\d", n)]
    def when(self, *es): return [e["text"][:8] for e in es]

    async def test_an_old_answer_dropped_while_a_new_question_is_out(self):
        self.ask(); await (await self.speaks())("stopped"); self.team.over(self.v, 1); [o] = self.room.owed
        q = self.ask(); self.team.leave_to(); self.v.back(o, "dropped"); self.team.over(self.v, 1)
        self.assertEqual(self.back(), self.when(q))

    async def test_an_owed_answer_that_was_never_said(self):
        q = self.ask(); self.team.leave_to(); await (await self.speaks())("stopped"); self.team.over(self.v, 1)
        self.assertEqual(self.back(), []); self.v.back(self.room.owed[0], "late"); self.assertEqual(self.back(), self.when(q))

    async def test_saying_that_an_answer_waits_isnt_the_answer(self):
        self.ask(); await (await self.speaks())("stopped"); self.team.over(self.v, 1)
        self.v.said(None, "Ben, I have your answer."); self.assertEqual(len(self.team.leave_to()), 1)
        self.v.said(o := self.room.owed[0], o.text); self.v.back(o, "said"); self.assertEqual(self.back(), []); self.assertEqual(self.team.leave_to(), [])

    async def test_the_link_drops_while_the_answer_plays(self):
        for how in ("said", "stopped"):
            with self.subTest(how):
                self.room.pending.clear(); self.v.id, self.v.state = "l1", "up"
                q = self.ask(); self.team.leave_to(); end = await self.speaks()
                self.v.asked["again"] = True; self.v.gone("relay"); self.assertEqual(self.back(), [])
                await end(how); self.assertEqual(self.back(), [] if how == "said" else self.when(q))

    async def test_a_dropped_link_hands_back_none_of_what_goes_again(self):
        self.ask(); self.ask(); self.team.leave_to()
        with mock.patch.object(self.v, "open"): self.v.gone("relay")
        self.assertTrue(self.v.wake); self.assertEqual(self.back(), [])

    async def test_a_question_asked_over_the_answer_to_another(self):
        self.ask(); self.team.leave_to(); end = await self.speaks(); q = self.ask(send=False); self.team.leave_to()
        await end("said"); self.team.over(self.v, 1); self.send(); self.team.over(self.v, 1)
        self.assertEqual(self.back(), self.when(q))   # and not the first, which was answered

    async def test_asked_again_before_his_lotus_is_through_staying_quiet(self):
        self.ask(); self.team.leave_to(); self.ask(send=False); self.team.over(self.v, 1); self.assertEqual(self.back(), [])   # "Why did you not answer that?"
        self.send(); await (await self.speaks())("said"); self.team.over(self.v, 1); self.assertEqual(self.back(), [])

    async def test_once_the_conversation_is_over_nothing_is_handed_back(self):
        self.ask(); self.team.leave_to(); self.room.conv = None; self.team.over(self.v, 1); self.assertEqual(self.back(), [])

    async def test_her_name_alone_was_said_to_someone_elses_lotus(self):
        q = self.ask(); self.team.leave_to(); self.ask(send=False); self.team.over(self.v, 1); self.assertEqual(self.back(), [])
        self.v.reset(); self.assertEqual(self.back(), self.when(q))   # Room.route: the request after it was another's

    async def test_the_voice_fails_after_the_link_dropped(self):
        q = self.ask(); self.team.leave_to(); await self.speaks(); [f] = self.heard.values()
        self.v.asked["again"] = True; self.v.gone("relay"); f.set_exception(OSError("no sound")); await asyncio.sleep(0.1)
        self.assertEqual(self.back(), self.when(q))

    async def test_one_moment_and_then_the_answer(self):
        self.ask(); await (await self.speaks(text="One moment."))("said"); self.assertEqual(len(self.team.leave_to()), 1)
        await (await self.speaks("s2"))("said"); self.team.over(self.v, 1); self.assertEqual(self.back(), [])

    async def test_one_of_two_is_answered_in_another_room(self):
        for first in ("over", "dup"):
            with self.subTest(first):
                self.room.pending.clear()
                a = self.ask(); self.ask(); self.team.leave_to()
                for t in (first, {"over": "dup", "dup": "over"}[first]): await self.v.body({"t": t, "n": 1})
                self.assertEqual(self.back(), self.when(a))

    async def test_the_day_changes_before_the_answer(self):
        self.ask(); self.ask(); self.team.leave_to(); self.team.open_day(2)
        await (await self.speaks())("said"); self.team.over(self.v, 1); self.team.over(self.v, 1); self.assertEqual(self.back(), [])

    async def test_a_line_of_yesterdays_isnt_taken_for_one_she_was_there_for(self):
        e = self.ask(send=False, there=False); self.v.wake = False; self.team.open_day(2); self.team.notebook.add("10:00:09 Ana: Hi.", whose="ana", conv="c1", at=9)
        self.v.wake, self.v.asked = True, {"lines": [e]}; self.assertEqual(self.team.leave_to(), [])

    async def test_only_what_is_still_hers_to_have_is_handed_back(self):
        self.ask(); self.team.leave_to(); self.room.conv, self.room.hushed = "c2", self.tick()   # off the record, then another conversation
        q = self.ask(); gone = self.ask(); self.team.leave_to(); self.team.notebook.vouched["ana"].discard(gone["seq"])   # she'd left by then, it turns out
        self.team.over(self.v, 3); self.assertEqual(self.back(), self.when(q))


if __name__ == "__main__": unittest.main()
