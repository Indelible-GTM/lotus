"""What the review of "who was there" found (Dec 7), each as it went wrong. test_visits.py's rooms on localhost.

    .venv/bin/python -m unittest discover -s tests -p test_who_review.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, datetime, gc, os, time, unittest, weakref
from unittest import mock

import test_owner_view as to
import listen, listener, presence, visits
from test_presence import until


class Review(to.Owner):
    for _n in [n for n in dir(to.Owner) if n.startswith("test_")]: locals()[_n] = None

    def slow_gate(self, ana):
        """The gate, which takes until `go` for a line with "slow" in it, and wakes Lotus for its name alone."""
        go = asyncio.Event()
        async def score(client, earlier, latest, working_on=()):
            if "slow" in latest["text"]: await go.wait()
            return {"addressed": 0.9 if "Lotus" in latest["text"] else 0.1}
        ana.gate_on, ana.jev, ana.gate_at = True, object(), 0.0
        ana.screen = listener.Room.screen.__get__(ana)
        p = mock.patch.object(listener.gate, "score", score); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(listener.gate, "LEAVING_AT", None); p.start(); self.addCleanup(p.stop)
        return go

    def test_a_line_the_gate_is_slow_with_doesnt_lose_what_lotus_was_woken_for_meanwhile(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; go = self.slow_gate(ana); flush = ana.flush
            async def busy(): pass
            ana.flush = busy                                                                     # Lotus is on something: nothing goes yet
            slow = asyncio.ensure_future(self.hear(ana, 0, "Ben", "A slow one, to nobody.")); await asyncio.sleep(0.05)
            await self.hear(ana, 0.1, "Ana", "Lotus, what's first?"); self.assertTrue(ana.wake)
            go.set(); await slow
            self.assertTrue(ana.wake)
            ana.flush = flush; await ana.flush(); await until(lambda: self.turns(sent, "Ana"))
            self.assertIn("Ana: Lotus, what's first?", self.own(sent))
        self.run_rooms(f, up=("Ana",))

    def test_nor_does_it_wake_lotus_itself_for_anothers_reason(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; go = self.slow_gate(ana); routed = []
            async def busy(): pass
            ana.flush, real = busy, ana.team.route
            ana.team.route = lambda ln, *a, **k: (routed.append(ln["text"]), real(ln, *a, **k))[1]
            slow = asyncio.ensure_future(self.hear(ana, 0, "Ben", "A slow one, to nobody.")); await asyncio.sleep(0.05)
            await self.hear(ana, 0.1, "Ana", "Lotus, what's first?"); go.set(); await slow
            self.assertNotIn("A slow one, to nobody.", routed)                                   # or Ben's Lotus is sent it as a request
        self.run_rooms(f, up=("Ana",))

    def test_yesterdays_record_goes_once_its_conversations_are_handed_out(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; team = ana.team
            await self.hear(ana, 0, "Ben", "Morning."); await self.hear(ana, 0.1, "Cy", "One."); await self.hear(ana, 0.2, "Cy", "Two."); await self.hear(ana, 0.3, "Cy", "Three.")
            await self.hear(ana, 10, "Ben", "Back again."); await until(lambda: team.judging.doubts and not team.judging.running)
            team.notebook.day = "yesterday"; old = weakref.ref(team.notebook); team.open_day(listener.day())
            team.forget(); self.assertIs(team.yesterday, old())                                  # its conversation is still going
            await ana.on_end(); team.forget(); self.assertIs(team.yesterday, old())              # on its way to them
            await until(lambda: "c1" in team.handed and not team.handing); team.forget(); await self.settle(); gc.collect()
            self.assertIsNone(team.yesterday); self.assertIsNone(old())
        with mock.patch("attendees.send"), mock.patch.object(visits, "FORGET_S", 0): self.run_rooms(f, up=("Ana",))

    def test_and_the_day_changes_though_nobody_speaks(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; team = ana.team
            await self.hear(ana, 0, "Ben", "Morning."); await ana.on_end(); await until(lambda: "c1" in team.handed)
            team.notebook.day = "yesterday"; team.forget(); self.assertEqual(team.notebook.day, "yesterday")   # a late word on it may come
            team.ended -= visits.FORGET_S; team.forget()
            self.assertIsNone(team.yesterday); self.assertEqual((team.notebook.day, team.notebook.entries), (listener.day(), []))
            self.assertFalse([t for _, t in ana.pending if "Morning" in t] + list(ana.recent))
        with mock.patch("attendees.send"): self.run_rooms(f, up=("Ana",))

    def test_an_owner_with_no_voiceprint_is_called_by_name_in_the_note(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; j = ana.team.judging
            with mock.patch.object(ana.team, "own", lambda ln, solo: ln["who"] is None):         # no voiceprint is hers yet
                await self.hear(ana, 0, None, "Let's see."); await self.hear(ana, 1, "Ben", "I'd wait."); await self.hear(ana, 10, None, "Right.")
            d = next(d for d in j.doubts if d.person == "ana"); self.assertEqual(d.name, "Ana"); self.assertNotIn("None", " ".join(j.notes("ana")))
        self.run_rooms(f, up=("Ana",))

    def test_someone_waiting_to_speak_who_gives_up_doesnt_freeze_the_room(self):
        async def f(rooms, say, played, sent):
            ana, tries = rooms["Ana"], 0; release = ana.say_lock.release
            def counted():
                nonlocal tries; tries += 1
                if tries > 50: raise RuntimeError("it never let anyone else run")
                release()
            first = ana.floor(0.0); await first.__aenter__()
            async def waits(asked):
                async with ana.floor(asked): return "spoke"
            late = asyncio.ensure_future(waits(2.0)); await asyncio.sleep(0); early = asyncio.ensure_future(waits(1.0)); await asyncio.sleep(0)
            ana.say_lock.release = counted
            await first.__aexit__(None, None, None)
            asyncio.get_running_loop().call_soon(early.cancel)                                    # late has the floor next, and early gives up just then
            early.cancel()
            self.assertEqual(await asyncio.wait_for(late, 2), "spoke")
        self.run_rooms(f, up=("Ana",))

    def test_an_owed_answer_isnt_begun_over_someone_who_spoke_up_in_the_gap_before_it(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; ana.said_to, ana.voice_at = ("ben", time.time()), time.time() - 10
            t = asyncio.ensure_future(ana.speak(ana.whole("It's forty."), ready=True, whom="cy")); await asyncio.sleep(0.1)
            ana.voice_at = time.time() + 0.3                                                       # Ben goes on, in that gap
            self.assertEqual(await t, "held"); self.assertNotIn("It's forty.", played["Ana"])
        with mock.patch.object(listener, "BETWEEN_S", 0.3): self.run_rooms(f, up=("Ana",))

    def test_before_her_voiceprint_what_she_said_before_off_the_record_is_kept(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; ana.conv = None
            with mock.patch.object(ana.team, "own", lambda ln, solo: ln["who"] is None):         # no voiceprint is hers yet
                await self.hear(ana, 0, None, "The price is forty."); self.assertEqual(len(ana.waiting), 1)
                ln = {"t": ana.waiting[0]["t"], "who": None, "text": "Lotus, off the record.", "conv": "c1"}
                await ana.on_line({**ln, "off_record": (None, len(ln["text"]))}); await self.hear(ana, 1, None, "A secret.")
            self.assertEqual([presence.words(e) for e in presence.view(ana.team.notebook, "ana")], ["The price is forty.", "Lotus, off the record."])
        self.run_rooms(f, up=("Ana",))

    def test_removed_from_the_room_they_left_it_once(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; await ana.team.on_wire({"type": "jam_in", "person": "zed", "name": "Zed"})
            ana.team.remove("Zed"); await ana.team.on_wire({"type": "jam_out", "person": "zed", "why": "removed"})   # the relay says so too
            self.assertEqual(sum(e["kind"] == presence.LEFT for e in ana.team.notebook.entries), 1)
        self.run_rooms(f, up=("Ana",))

    def test_a_restart_goes_on_from_the_days_last_guest_though_no_line_of_theirs_was_written(self):
        os.makedirs(os.path.join(self.tmp, "logs"), exist_ok=True)
        with mock.patch.object(listen, "HERE", self.tmp):
            self.assertEqual(listen.guests_today(), 0); listen.guest_number(2); self.assertEqual(listen.guests_today(), 2)
            day = listener.day() + datetime.timedelta(1)
            with mock.patch.object(listener, "day", lambda: day): self.assertEqual(listen.guests_today(), 0)

    def test_after_her_goodbye_and_a_last_word_a_voice_on_her_phone_isnt_hers(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; phone = {"device": "Ana's phone", "device_kind": "phone"}
            at = time.time() - 60
            for i, (who, text) in enumerate([("Ana", "Bye, all."), ("Ana", "Have a good one."), (None, "Is she gone?")]):
                t = datetime.datetime.fromtimestamp(at + 5 * i).isoformat(timespec="seconds")
                await ana.on_line({"t": t, "who": who, "text": text, "conv": "c1", **({"pid": "ana"} if who else {}), **phone})
            self.assertEqual([e["whose"] for e in ana.team.notebook.entries if e["kind"] == presence.LINE], ["ana", "ana", None])
            self.assertNotIn("Is she gone?", [presence.words(e) for e in presence.view(ana.team.notebook, "ana")])
        self.run_rooms(f, up=("Ana",))

    def test_someone_in_by_the_code_whose_voice_was_never_named_gets_the_part_the_judge_gave_them(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; team = ana.team; team.notebook.join("cy", "Cy", "c1", time.time() - 10)
            await self.hear(ana, 0, "Ben", "One."); await self.hear(ana, 0.1, "Ana", "Two.")
            team.notebook.vouch("cy", [e["seq"] for e in team.notebook.entries if e["kind"] == presence.LINE])   # answered before the hand-out
            copies = {}
            with mock.patch("attendees.send", lambda conv, parts: copies.update(parts)): await team.friends_parts("c1")
            self.assertEqual([x["text"] for x in copies.get("cy", [])], ["One.", "Two."])
        self.run_rooms(f, up=("Ana",))


if __name__ == "__main__":
    unittest.main()
