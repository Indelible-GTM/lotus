"""Who was there (presence.py): what each person's Lotus is sent of a room's day. The rule on its own, then rooms end to end
on localhost with test_visits.py's harness (the real relay, bridges and Rooms, and a model that is a few lines of Python):

    .venv/bin/python -m unittest discover -s tests -p test_presence.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, datetime, os, time, unittest
from unittest import mock

import test_visits as tv   # puts the repo and relay/ on sys.path
import judge, listener, presence, relay, visits

T0 = 1_000_000.0


async def until(cond, seconds=10):
    """test_relay.until, but a condition that never comes true fails the test."""
    end = time.time() + seconds
    while not cond():
        if time.time() > end: raise AssertionError("it never came true")
        await asyncio.sleep(0.02)


class View(unittest.TestCase):
    """Ana's board hears the room. A record from (seconds, whose, text[, conversation[, kind]]) entries."""
    def record(self, *entries):
        r = presence.Record()
        for at, whose, text, *more in entries: self.add(r, at, whose, text, *more)
        return r

    def add(self, r, at, whose, text, conv="c1", kind=presence.LINE):
        return r.add({"at": T0 + at, "whose": whose, "text": text, "conv": conv, "kind": kind})

    def view(self, r, person): return [e["text"] for e in presence.view(r, person)]

    def test_what_was_said_between_your_own_lines_close_together(self):
        r = self.record((0, "ana", "before he came"), (10, "ben", "hi"), (20, "ana", "overheard"), (30, None, "a guest's"),
                        (310, "ben", "still here"), (320, "ana", "after his last word"))
        self.assertEqual(self.view(r, "ben"), ["hi", "overheard", "a guest's", "still here"])
        self.add(r, 611, "ben", "back")                                          # 301 s later: he may have been out
        self.assertEqual(self.view(r, "ben"), ["hi", "overheard", "a guest's", "still here", "back"])

    def test_after_a_goodbye_the_next_line_doesnt_vouch_for_what_came_between(self):
        left = ("Bye, I'm off.", "Right, bye all.", "I'm heading out.", "Be right back.", "I'll take this outside.", "Back in a bit.", "See you at four.",
                "Okay, I\u2019ve got to run.", "I'm going out for lunch, back in an hour.", "I'll be back.", "Good night, everyone.", "Just popping out.",
                "10:00:04 Ben: Need to go.", "I'm going to the store.", "Gonna grab lunch.", "10:00:04 Ben: Later guys.", "Okay, later, everyone.",
                "I'm just running to the bank.", "Let me go get a coffee.", "We're going over to the office.",
                "That's my lift outside, cheerio.", "My ride's here.", "There\u2019s my taxi.", "I'll leave you two to it.")
        stayed = ("Done with that one.", "By the way, the demo moved.", "We have to go with Postgres.", "I see you added a test.", "The email goes out on Friday.",
                  "I'm out of ideas.", "Lotus, let's go off the record.", "Can you send it back?", "We're going to the next slide.", "They're going to market in May.",
                  "I'm going to get the numbers.", "We'll do it later, guys.", "We should grab lunch sometime.", "Let me get that for you.",
                  "My ride in was awful.")
        for last, there in (*((t, False) for t in left), *((t, True) for t in stayed)):
            with self.subTest(last):
                r = self.record((0, "ben", "hi"), (10, "ana", "with him here"), (20, "ben", last), (60, "ana", "in between"), (200, "ben", "hello again"),
                                (210, "ana", "and now"), (220, "ben", "right"))
                self.assertEqual(self.view(r, "ben"), ["hi", "with him here", last, *["in between"] * there, "hello again", "and now", "right"])

    def test_the_boards_owner_has_no_more_than_anyone(self):
        r = self.record((0, "ana", "I'm off"), (10, "ben", "is she gone?"), (20, "cy", "the party is Friday"), (2000, "ana", "I'm back"))
        self.assertEqual(self.view(r, "ana"), ["I'm off", "I'm back"])

    def test_two_conversations_dont_join_up(self):
        r = self.record((0, "ben", "bye"), (30, "ana", "he's out", "c2"), (60, "ben", "forgot my keys", "c3"), (70, "ana", "there", "c3"))
        self.assertEqual(self.view(r, "ben"), ["bye", "forgot my keys"])

    def test_lotuss_words_for_you_are_yours_and_a_job_only_if_its_yours(self):
        r = self.record((0, "ben", "one"), (5, "ana", "handed a worker: Ana's mail", "c1", presence.JOB), (6, "ana", "Done, Ana.", "c1", presence.SAID),
                        (7, "ben", "handed a worker: Ben's mail", "c1", presence.JOB), (9, "ben", "two"), (99, "ben", "Ben, it's sent.", "c1", presence.SAID))
        self.assertEqual(self.view(r, "ben"), ["one", "Done, Ana.", "handed a worker: Ben's mail", "two", "Ben, it's sent."])
        self.assertEqual(self.view(r, "ana"), ["handed a worker: Ana's mail", "Done, Ana."])

    def came(self, r, at, whose, conv="c1", kind=presence.CAME): return self.add(r, at, whose, "", conv, kind)

    def test_joining_with_the_code_counts_as_arriving_and_no_more(self):
        """Their page can stay open for hours after they walk off."""
        r = self.record((0, "ana", "before")); self.came(r, 10, "dee"); self.add(r, 9, "ana", "said before, written down after"); self.add(r, 20, "ana", "with her here")
        self.assertEqual(self.view(r, "dee"), [])                                             # she hasn't been heard yet
        self.add(r, 200, "dee", "hi"); self.assertEqual(self.view(r, "dee"), ["with her here", "hi"])
        self.add(r, 210, "ana", "she has slipped out"); self.add(r, 9000, "dee", "what did I miss")
        self.assertEqual(self.view(r, "dee"), ["with her here", "hi", "what did I miss"])
        r = self.record(); self.came(r, 0, "dee"); self.add(r, 10, "ana", "is she there?"); self.add(r, 400, "dee", "hi"); self.assertEqual(self.view(r, "dee"), ["hi"])

    def test_someone_who_came_just_before_a_conversation_came_to_it(self):
        for wait, there in ((200, ["hello", "hi"]), (400, ["hi"])):
            r = self.record((0, "ana", "an earlier one", "c0")); self.came(r, 100, "dee", None); self.add(r, 100 + wait, "ana", "hello"); self.add(r, 110 + wait, "dee", "hi")
            self.assertEqual(self.view(r, "dee"), there)

    def test_joining_and_leaving_before_a_conversation_both_count_in_it(self):
        r = self.record((0, "ana", "an earlier one", "c0")); self.came(r, 100, "dee", None); self.came(r, 110, "dee", None, presence.LEFT)
        self.add(r, 120, "ana", "she has left"); self.came(r, 130, "dee"); self.add(r, 140, "ana", "welcome back"); self.add(r, 150, "dee", "hi")
        self.assertEqual(self.view(r, "dee"), ["welcome back", "hi"])
        self.assertEqual([r.entries[s.mark]["at"] - T0 for s in presence.stretches(r, "dee", "c1")], [100, 130, 150])     # the conversation by itself

    def test_a_stretch_their_phone_left_in_is_never_sure(self):
        r = self.record((0, "dee", "hi")); self.came(r, 5, "dee", kind=presence.LEFT); self.add(r, 20, "ana", "she has left"); self.came(r, 30, "dee")
        self.add(r, 40, "ana", "welcome back"); self.add(r, 60, "dee", "hello")
        self.assertEqual(self.view(r, "dee"), ["hi", "welcome back", "hello"])
        r = self.record((0, "ben", "hi")); self.came(r, 5, "ben", kind=presence.LEFT); self.add(r, 20, "ana", "has he gone?"); self.add(r, 60, "ben", "no")
        self.assertEqual(self.view(r, "ben"), ["hi", "no"])

    def test_words_begun_before_their_phone_left_dont_bring_them_back(self):
        r = self.record((0, "ben", "hi")); self.came(r, 10, "ben", kind=presence.LEFT); self.add(r, 8, "ben", "right, thanks")   # written down after it
        self.add(r, 20, "ana", "he has left"); self.came(r, 100, "ben"); self.add(r, 110, "ana", "welcome back"); self.add(r, 120, "ben", "hello")
        self.assertEqual(self.view(r, "ben"), ["hi", "right, thanks", "welcome back", "hello"])

    def test_joining_takes_nothing_from_someone_heard_already_and_doesnt_vouch_for_before_it(self):
        r = self.record((0, "ben", "hi"), (50, "ana", "scan the code")); self.came(r, 60, "ben"); self.add(r, 70, "ana", "good"); self.add(r, 90, "ben", "I'm in")
        self.assertEqual(self.view(r, "ben"), ["hi", "scan the code", "good", "I'm in"])
        r = self.record((0, "ben", "hi"), (100, "ana", "he's out")); self.came(r, 290, "ben"); self.add(r, 400, "ben", "back"); self.assertEqual(self.view(r, "ben"), ["hi", "back"])

    def test_a_few_more_words_dont_undo_a_goodbye(self):
        for at, more, there in ((15, "Have a good one.", False), (15, "Lotus, set a timer.", True), (90, "Forgot my keys.", True), (15, "Thanks, Lotus.", False),
                                (15, "Thank you so much for all your help, Lotus.", False), (15, "Thanks, Lotus, what's the weather?", True), (15, "You've been great, Lotus.", False), (15, "10:00:15 Will: Thanks, Lotus.", False)):
            with self.subTest(more):
                r = self.record((10, "ben", "Okay, bye everyone."), (at, "ben", more), (at + 10, "ana", "in between"), (at + 100, "ben", "hello again"), (at + 110, "ana", "and now"), (at + 120, "ben", "right"))
                self.assertEqual(self.view(r, "ben"), ["Okay, bye everyone.", more, *["in between"] * there, "hello again", "and now", "right"])

    def test_someone_who_goes_on_talking_after_a_goodbye_never_left(self):
        """It was to somebody else. Two lines by the door show nothing yet."""
        def go(*lines): return self.view(self.record((0, "cy", "I'm off"), (2, "ben", "Bye, Cy, drive safe."), *lines), "ben")
        on = [(10, "ana", "a1"), (14, "ben", "b1"), (20, "ana", "a2"), (24, "ben", "b2"), (30, "ana", "a3"), (34, "ben", "b3"), (40, "ana", "a4"), (44, "ben", "b4")]
        self.assertEqual(go(*on), ["Bye, Cy, drive safe.", "a1", "b1", "a2", "b2", "a3", "b3", "a4", "b4"])
        self.assertEqual(go(*on[:4], (200, "ben", "b")), ["Bye, Cy, drive safe.", "b1", "b2", "b"])
        long = [(10, "ana", "s1"), (15, "cy", "s2"), (20, "ana", "s3")]                                              # they talked among themselves: he was out for that
        self.assertEqual(go(*long, *((t + 20, w, x) for t, w, x in on))[:2], ["Bye, Cy, drive safe.", "b1"])
        self.assertNotIn("a1", go(*on[:3], (25, "ben", "Right, bye!"), *on[4:6]))                                     # ...and then he does go

    def test_a_back_and_forth_never_fills_a_silence_they_could_have_been_out_for(self):
        """He says bye, they talk behind his back, and he comes back and talks on."""
        talk = lambda t: [x for i in range(4) for x in ((t + 12 * i, "ben", f"b{i}"), (t + 12 * i + 6, "ana", f"a{i}"))]
        for away in (30, 50, 240, 1200):
            for secret in (["We're letting Ben go."], ["We're letting Ben go.", "Does he know?"], ["We're letting Ben go.", "Does he know?", "No.", "Friday, then."]):
                with self.subTest(away=away, lines=len(secret)):
                    r = self.record((0, "ben", "Bye, all."), *((5 + i, "ana", t) for i, t in enumerate(secret)), *talk(away))
                    got = self.view(r, "ben"); self.assertFalse(set(secret) & set(got)); self.assertIn("a1", got)
                    r = self.record((-20, "ana", "x"), (-18, "ben", "Bye, Cy."), (-10, "ana", "x"), (-6, "ben", "Hm."), (-3, "ana", "x"), (0, "ben", "Right."),   # out after two lines of it
                                    *((5 + i, "ana", t) for i, t in enumerate(secret)), *talk(away))
                    self.assertFalse(set(secret) & set(self.view(r, "ben")))
        r = self.record((0, "ben", "Bye, Cy."), (5, "ana", "a1"), (8, None, "Unknown"), (14, "ana", "a2"), (18, None, "Unknown"), (24, "ana", "a3"), (28, None, "Unknown"), (40, "ben", "b"))
        self.assertEqual(self.view(r, "ben"), ["Bye, Cy.", "b"])                                                       # lines no voiceprint named don't count

    def test_a_model_can_say_a_goodbye_wasnt_theirs_and_no_more_than_that(self):
        r = self.record((0, "ben", "Bye, Cy, drive safe."), (20, "ana", "in between"), (100, "ben", "so")); self.assertNotIn("in between", self.view(r, "ben"))
        r.entries[0]["bye"] = False; self.assertIn("in between", self.view(r, "ben"))
        r = self.record((0, "ben", "Bye, Cy, drive safe."), (20, "ana", "in between"), (301, "ben", "so")); r.entries[0]["bye"] = False   # five minutes are still five minutes
        self.assertEqual(self.view(r, "ben"), ["Bye, Cy, drive safe.", "so"]); self.assertEqual([s.sure for s in presence.stretches(r, "ben")], [False, False])

    def test_a_goodbye_a_model_recognised_counts_as_one(self):
        r = self.record((0, "ben", "Right, duty calls."), (20, "ana", "in between"), (150, "ben", "hello again")); self.assertIn("in between", self.view(r, "ben"))
        r.entries[0]["bye"] = True; self.assertEqual(self.view(r, "ben"), ["Right, duty calls.", "hello again"])

    def test_what_a_judge_vouches_for_is_theirs_and_nothing_beside_it(self):
        r = self.record((0, "ben", "hi")); got = [self.add(r, 400, "ana", t) for t in ("one", "two", "three")]; self.add(r, 400, "ana", "four"); self.add(r, 401, "ben", "so?")
        self.assertEqual([s.sure for s in presence.stretches(r, "ben")], [False, False])
        r.vouch("ben", [e["seq"] for e in got[:2]])                                         # all four began in the same second
        self.assertEqual(self.view(r, "ben"), ["hi", "one", "two", "so?"])

    def test_more_evidence_only_adds(self):
        r, had = self.record(), set()
        for e in ((0, "ben", "a"), (10, "ana", "b"), (20, "ben", "c"), (400, "ana", "d"), (500, "ben", "e"), (505, "ana", "f"), (510, "ben", "g")):
            self.add(r, *e); now = set(self.view(r, "ben")); self.assertLessEqual(had, now); had = now
        self.assertEqual(had, set("abcefg"))


class Rooms(unittest.TestCase):
    """Ana's room, and what reaches Ben's, Cy's (her teammates) and Dee's (in with the code) own Lotus from it."""
    setUp, tearDown, run_rooms, turns, linked = (getattr(tv.Rooms, n) for n in ("setUp", "tearDown", "run_rooms", "turns", "linked"))

    async def hear(self, r, mins, who, text, conv="c1", **kw):
        """A line heard in r `mins` into a day that began four hours ago."""
        r.voice_at = time.time() - 1; r.stamp({"end": time.time()}); r.spoke_at = 0   # not in the minute after Lotus spoke
        if r.conv != conv: await r.on_end()
        t = datetime.datetime.fromtimestamp(time.time() - 4 * 3600 + mins * 60)
        ln = {"t": t.isoformat(timespec="seconds"), "who": who, "pid": tv.PEOPLE.get(who), "text": text, "conv": conv, "top": 0.7, **kw}
        tv.MACHINE.set(r.team.me); await r.on_line({**ln, "off_record": r.asks_off_record(ln)})   # as listen.py decides it

    async def ask(self, r, sent, person, mins, text, who="", **kw):
        """Someone asks Lotus something in r; the room's lines (no header) that `person`'s own Lotus is then sent."""
        n = len(self.turns(sent, person))
        await self.hear(r, mins, person if who == "" else who, text, **kw)
        await until(lambda: len(self.turns(sent, person)) > n)
        await until(lambda: all(v.out == 0 for v in r.team.links.values()))
        return [f"{who}: {said}" for _, who, said in visits.lines_of(self.turns(sent, person)[n])]

    def test_a_friend_gets_nothing_from_before_they_came_or_while_they_were_out(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.hear(ana, 0, "Ana", "Secret one, before he came.")
            await self.hear(ana, 1, "Ben", "Hi Ana."); await self.linked(ana, "Ben")
            await self.hear(ana, 2, "Ana", "We launch on Tuesday.")
            self.assertEqual(await self.ask(ana, sent, "Ben", 3, "Lotus, what's on today?"),
                             ["Ben: Hi Ana.", "Ana: We launch on Tuesday.", "Ben: Lotus, what's on today?"])
            await self.hear(ana, 4, "Ben", "I'm going out for lunch.")
            await self.hear(ana, 5, "Ana", "He's gone. Secret two.")                              # the same conversation
            await self.hear(ana, 60, "Cy", "I'll write the letter.")
            back = await self.ask(ana, sent, "Ben", 64, "I'm back. Lotus, what did I miss?")
            self.assertEqual(back, ["Ben: I'm going out for lunch.", "Ben: I'm back. Lotus, what did I miss?"])
            await self.hear(ana, 120, "Ana", "Secret three.", conv="c2")                           # another, without him
            self.assertEqual(await self.ask(ana, sent, "Ben", 180, "Lotus, what's next?", conv="c3"), ["Ben: Lotus, what's next?"])
            self.assertEqual(await self.ask(ana, sent, "Cy", 181, "Lotus, and me?", conv="c3"), ["Cy: I'll write the letter.", "Cy: Lotus, and me?"])
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_a_friend_who_says_bye_and_is_back_in_three_minutes_missed_them(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.hear(ana, 0, "Ben", "Morning."); await self.linked(ana, "Ben")
            for at, last, between in ((10, "Okay, that's the list.", ["Ana: We're giving Ben the corner desk."]), (20, "Bye, I'm off.", [])):
                await self.hear(ana, at, "Ben", last); await self.hear(ana, at + 1, "Ana", "We're giving Ben the corner desk.")
                got = await self.ask(ana, sent, "Ben", at + 3, "Lotus, what's next?")
                self.assertEqual([l for l in got if l != "Ben: Morning."], [f"Ben: {last}", *between, "Ben: Lotus, what's next?"])
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_friend_alone_there_is_answered_from_their_first_words(self):
        async def f(rooms, say, played, sent):
            self.assertEqual(await self.ask(rooms["Ana"], sent, "Ben", 0, "Lotus, what's on my calendar?"), ["Ben: Lotus, what's on my calendar?"])
            await until(lambda: any(p.startswith("Ben,") for p in played["Ana"]))
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_request_no_voiceprint_named_goes_at_once_and_whats_around_it_once_its_his(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.hear(ana, 0, "Ben", "Morning."); await self.linked(ana, "Ben")
            await self.ask(ana, sent, "Ben", 0.1, "Lotus, what time is standup?")
            await self.hear(ana, 0.3, "Ana", "Half nine, I think.")
            self.assertEqual(await self.ask(ana, sent, "Ben", 0.5, "And Lotus, is it on Zoom?", who=None), ["Unknown: And Lotus, is it on Zoom?"])
            self.assertEqual(await self.ask(ana, sent, "Ben", 1, "Lotus, thanks."), ["Ana: Half nine, I think.", "Ben: Lotus, thanks."])   # each line once
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_friends_lotus_isnt_sent_the_owners_jobs(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.hear(ana, 0, "Ben", "Morning."); await self.linked(ana, "Ben")
            ana.session.task_started("w1", "read Ana's inbox"); await ana.session.task_ended("w1")
            ana.session.job_note("w1", "a job finished: the clinic moved her scan")
            self.assertEqual(await self.ask(ana, sent, "Ben", 1, "Lotus, what's on today?"), ["Ben: Morning.", "Ben: Lotus, what's on today?"])
            self.assertNotIn("inbox", "".join(self.turns(sent, "Ben"))); self.assertNotIn("clinic", "".join(self.turns(sent, "Ben")))
        self.run_rooms(f, up=("Ana", "Ben"))

    def jam(self, f, up=("Ana", "Dee")):
        with mock.patch.object(relay.Relay, "hosting", lambda self, h, g: (h, g) == ("ana", "dee")), mock.patch.object(visits, "SAID_S", 60):
            self.run_rooms(f, up=up)

    NOW = 240 + 2 / 60   # a line that begins now, for someone whose coming and going is on the clock (the line's time is in whole seconds)

    async def said_now(self, r, who, text): await self.hear(r, self.NOW, who, text)

    IN, OUT = {"type": "jam_in", "person": "dee", "name": "Dee", "teammates": False}, {"type": "jam_out", "person": "dee", "why": "left"}

    def test_someone_in_with_the_code_gets_whats_said_from_then_on(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.said_now(ana, "Ana", "Before she joined."); await ana.team.on_wire(self.IN)
            await self.said_now(ana, "Ana", "Dee is here, saying nothing.")
            ana.session.job_note("w1", "a job finished: Ana's mail")
            self.assertEqual(await self.ask(ana, sent, "Dee", self.NOW, "Lotus, what's on my list?"), ["Ana: Dee is here, saying nothing.", "Dee: Lotus, what's on my list?"])
        self.jam(f)

    def test_someone_who_joined_and_left_while_nobody_talked_wasnt_there(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; await self.said_now(ana, "Ana", "An earlier talk."); await ana.on_end()
            await ana.team.on_wire(self.IN); await ana.team.on_wire(self.OUT)
            await self.hear(ana, self.NOW, "Ana", "Secret, she has left.", conv="c2"); await ana.team.on_wire(self.IN)
            self.assertEqual(await self.ask(ana, sent, "Dee", self.NOW, "Lotus, what's on?", conv="c2"), ["Dee: Lotus, what's on?"])
        self.jam(f)

    def test_someone_whose_phone_left_and_came_back_missed_what_was_said_between(self):
        for person, up in (("Dee", ("Ana", "Dee")), ("Ben", ("Ana", "Ben"))):                         # in only with the code, and a friend too
            who = {"person": person.lower(), "name": person, "teammates": person == "Ben"}
            async def f(rooms, say, played, sent):
                ana = rooms["Ana"]
                await ana.team.on_wire({"type": "jam_in", **who}); await self.said_now(ana, person, "Hello."); await self.said_now(ana, "Ana", "Hello.")
                await ana.team.on_wire({"type": "jam_out", "person": who["person"], "why": "left"}); await self.said_now(ana, "Ana", "Secret, now that they've left.")
                await ana.team.on_wire({"type": "jam_in", **who}); await self.said_now(ana, "Ana", "Welcome back.")
                self.assertEqual(await self.ask(ana, sent, person, self.NOW, "Lotus, what's on?"), [f"{person}: Hello.", "Ana: Welcome back.", f"{person}: Lotus, what's on?"])
            self.jam(f, up=up)

    def test_someone_who_walks_off_without_a_word_gets_nothing_though_their_page_is_open(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = []
            async def judged(*a): asked.append(a); return judge.Verdict("left")
            ana.team.judging.judge = judged
            await ana.team.on_wire(self.IN); await self.said_now(ana, "Dee", "Morning.")
            for t in ("Dee's gone, finally.", "Secret one.", "Secret two."): await self.said_now(ana, "Ana", t)
            self.assertEqual(await self.ask(ana, sent, "Dee", self.NOW, "Lotus, hi.", conv="c2"), ["Dee: Morning.", "Dee: Lotus, hi."]); self.assertEqual(len(asked), 1)
        self.jam(f)

    def test_a_goodbye_holds_through_a_relay_that_comes_back_and_a_new_day(self):
        async def blip(ana): await ana.team.on_wire({"type": "relay", "up": False}); await ana.team.on_wire({**self.IN, "again": True})
        async def day(ana): ana.team.open_day(datetime.date.today() + datetime.timedelta(1))
        async def nothing(ana): pass
        for then in (nothing, blip, day):
            async def f(rooms, say, played, sent):
                ana = rooms["Ana"]
                await ana.team.on_wire(self.IN); await self.said_now(ana, "Dee", "Okay, bye everyone."); await self.said_now(ana, "Dee", "Have a good one.")
                await self.said_now(ana, "Ana", "Secret one."); await then(ana); await self.said_now(ana, "Ana", "Secret two.")
                self.assertNotIn("Secret", str(await self.ask(ana, sent, "Dee", self.NOW, "Lotus, hi.")))
            with self.subTest(then.__name__): self.jam(f)

    def test_a_restart_sends_nothing_twice_and_lets_nothing_through(self):
        """The record is in memory: what nobody had been given yet is lost with it."""
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            def restart(): ana.team.notebook, ana.team.guests = visits.Notebook(), {}
            await self.hear(ana, 0, "Ana", "Before anyone came."); await self.hear(ana, 1, "Ben", "Morning."); await self.linked(ana, "Ben")
            await self.ask(ana, sent, "Ben", 2, "Lotus, what's on today?")
            await self.hear(ana, 3, "Ben", "Thanks."); await ana.team.on_wire(self.IN); await self.said_now(ana, "Ana", "Dee is here.")
            restart(); await ana.team.on_wire({**self.IN, "again": True})                                # the relay says again who's in
            ana.session.job_note("w1", "a job finished: Ana's mail")
            self.assertEqual(await self.ask(ana, sent, "Dee", self.NOW, "Lotus, what's on my list?"), ["Dee: Lotus, what's on my list?"])
            await self.said_now(ana, "Ana", "Hello again, Dee.")
            self.assertEqual(await self.ask(ana, sent, "Dee", self.NOW, "Lotus, and tomorrow?"), ["Ana: Hello again, Dee.", "Dee: Lotus, and tomorrow?"])
            self.assertEqual(await self.ask(ana, sent, "Ben", 100, "Lotus, what's next?"), ["Ben: Lotus, what's next?"])
        self.jam(f, up=("Ana", "Ben", "Dee"))

    def test_words_from_before_a_mute_are_never_written_down(self):
        """A conversation nobody known is in waits, for Lotus and the notebook alike, until someone known speaks."""
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            async def line(conv, who, text):
                await ana.on_line({"t": datetime.datetime.now().isoformat(timespec="seconds"), "who": who, "pid": tv.PEOPLE.get(who), "text": text, "conv": conv, "top": 0.7})
            for conv, wake in (("c8", "its time"), ("c9", "its name")):
                await line(conv, None, f"Before the mute, {conv}."); self.assertEqual(len(ana.waiting), 1)
                ana.set_mute(30, "agent", "focus"); await line(conv, "Ana", "While it's muted.")
                if wake == "its time": ana.muted = {None: {**ana.muted[None], "until": datetime.datetime.now().isoformat()}}
                await line(conv, "Ana", "Lotus, good morning."); await ana.on_end()
            self.assertEqual([e["text"][9:] for e in ana.team.notebook.entries if e["kind"] == presence.LINE], ["Ana: Lotus, good morning."] * 2)
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_request_is_never_sent_as_something_from_earlier(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; await self.hear(ana, 0, "Ben", "Morning."); await self.linked(ana, "Ben"); await self.ask(ana, sent, "Ben", 0.1, "Lotus, hello.")
            async def screen(ln, **kw):
                if "milk" in ln["text"]: await asyncio.sleep(0.6)                                     # the gate is slower with the first than with the next
            ana.screen = screen; n = len(self.turns(sent, "Ben"))
            await asyncio.gather(self.hear(ana, 1, None, "Lotus, add milk."), self.hear(ana, 1.05, "Ben", "Lotus, and what time is it?"))
            await until(lambda: len(self.turns(sent, "Ben")) == n + 2); last = self.turns(sent, "Ben")[-1]; self.assertIn("add milk", last); self.assertNotIn("From earlier", last)
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_the_first_words_of_a_new_day_still_reach_them(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.hear(ana, 0, "Ben", "Night, all."); await self.linked(ana, "Ben")
            async def open_day(): ana.day = listener.day(); ana.team.open_day(ana.day)
            ana.open_day, ana.day = open_day, None                                                      # it's past 4 am: the next flush opens the day
            self.assertEqual(await self.ask(ana, sent, "Ben", 200, "Lotus, what's on today?", conv="c2"), ["Ben: Lotus, what's on today?"])
        self.run_rooms(f, up=("Ana", "Ben"))


class Judged(Rooms):
    """Ben was quiet for a while, or said bye: nobody can tell from the voices alone whether he was there. A model judges it
    (judge.py; here, a few lines that answer what the test says), and his turn waits for it, a little."""
    TALK = ("We launch on Tuesday.", "The price is forty dollars.", "So what does everyone think?")
    for _n in [n for n in dir(Rooms) if n.startswith("test_")]: locals()[_n] = None   # Rooms' own tests run once

    def judge(self, ana, *verdicts, after=0.0):
        """`verdicts`, one for each call in turn: an answer and the lines of the stretch (from 1) he was there for."""
        asked, left = [], list(verdicts)
        async def judged(name, stretch, before, after_):
            asked.append({"name": name, "stretch": stretch, "before": before, "after": after_})
            answer, *ranges = left.pop(0); await asyncio.sleep(after)
            return judge.Verdict(answer, tuple((stretch[a - 1][0], stretch[b - 1][0]) for a, b in ranges), "what shows it")
        ana.team.judging.judge = judged
        return asked

    async def quiet(self, ana, start=1, gap=10, last="Morning."):
        await self.hear(ana, start - 1, "Ben", last); await self.linked(ana, "Ben")
        for i, text in enumerate(self.TALK): await self.hear(ana, start + gap * i / 4, "Ana", text)

    def says(self, ben, words):
        """Ben's Lotus answers each turn with the next of `words`, whoever the voiceprints say asked."""
        words = list(words)
        async def answer(text):
            await ben.session.say({"text": words.pop(0), "last": True})
            ben.session.idle_turn = True; ben.session.turn_over("s", tv.types.SimpleNamespace(duration_ms=1, duration_api_ms=1), 0.0, {})
        ben.session.answer = answer

    def notes(self, sent, n=-1): return [l for l in self.turns(sent, "Ben")[n].splitlines()[1:] if l.startswith("[automated]")]
    def hm(self, mins): return f"{datetime.datetime.fromtimestamp(time.time() - 4 * 3600 + mins * 60):%H:%M}"

    def test_someone_who_listened_quietly_is_answered_with_what_was_said(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judge(ana, ("there", (1, 3)), after=0.3); await self.quiet(ana)
            got = await self.ask(ana, sent, "Ben", 11, "Lotus, what do you think of that?")
            self.assertEqual(got, ["Ben: Morning.", *(f"Ana: {t}" for t in self.TALK), "Ben: Lotus, what do you think of that?"])
            self.assertEqual(self.notes(sent), []); self.assertEqual(len(asked), 1)
            a = asked[0]; self.assertEqual(a["name"], "Ben"); self.assertEqual([t[9:] for _, t in a["stretch"]], [f"Ana: {t}" for t in self.TALK])
            self.assertTrue(a["before"][-1][1].endswith("Ben: Morning.")); self.assertTrue(a["after"][0][1].endswith("Ben: Lotus, what do you think of that?"))
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_part_of_it_or_none_and_his_lotus_is_told_which(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; self.judge(ana, ("part", (1, 1)), ("left",)); await self.quiet(ana)
            self.assertEqual(await self.ask(ana, sent, "Ben", 11, "Lotus, what do you think?"), ["Ben: Morning.", f"Ana: {self.TALK[0]}", "Ben: Lotus, what do you think?"])
            self.assertEqual(len(self.notes(sent)), 1); self.assertIn("some of", self.notes(sent)[0])
            await self.quiet(ana, start=30, last="Bye, I'm off.")
            got = await self.ask(ana, sent, "Ben", 41, "Lotus, I'm back.")
            self.assertEqual(got, ["Ben: Bye, I'm off.", "Ben: Lotus, I'm back."])
            note, = self.notes(sent); self.assertIn("Ben was out", note); self.assertIn(self.hm(30), note); self.assertNotIn("ask", note.lower())
            self.assertFalse(any(w in "".join(self.turns(sent, "Ben")) for w in ("what shows it", "forty")))
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_not_settled_his_lotus_is_told_asks_and_his_answer_settles_it(self):
        async def f(rooms, say, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]; asked = self.judge(ana, ("unsure",), ("there", (1, 3))); await self.quiet(ana)
            self.says(ben, ["You've been on the couch all along. Were you here for that, Ben?", "I'd go higher.", "Sure."])            # told there's a part it can't see, it asks
            self.assertEqual(await self.ask(ana, sent, "Ben", 11, "Lotus, what do you think of that?"), ["Ben: Morning.", "Ben: Lotus, what do you think of that?"])
            note, = self.notes(sent); self.assertIn("isn't settled whether Ben was there", note); self.assertIn(self.hm(1), note); self.assertIn("What were they saying?", note)
            await until(lambda: any("Were you here" in p for p in played["Ana"]))
            got = await self.ask(ana, sent, "Ben", 11.3, "Yes Lotus, I was reading over there.", who=None)   # a short answer mostly goes unnamed
            self.assertEqual(got, [*(f"Ana: {t}" for t in self.TALK), "Unknown: Yes Lotus, I was reading over there."])
            self.assertIn("Ben was there", self.notes(sent)[0]); self.assertIn("answer that now", self.notes(sent)[0])   # what he asked in the first place
            self.assertIn("earlier", self.notes(sent)[1])                                                # not as if it had just been said
            self.assertEqual(len(asked), 2); self.assertTrue(asked[1]["after"][-1][1].endswith("I was reading over there."))
            self.assertTrue(asked[1]["after"][-2][1].endswith("Lotus (for Ben): Were you here for that, Ben?"))   # what it asked, and nothing else of what his machine said
            self.assertNotIn("couch", str(asked))
            await self.ask(ana, sent, "Ben", 11.5, "Lotus, thanks."); self.assertEqual(len(asked), 2); self.assertEqual(self.notes(sent), [])
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_request_no_voiceprint_named_after_a_long_silence_is_judged_too(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judge(ana, ("there", (1, 3))); await self.hear(ana, 0, "Ben", "Hi."); await self.linked(ana, "Ben")
            self.says(rooms["Ben"], ["Hello, Ben.", "I'd go higher.", "Tuesday."])
            def answered(mins):   # Lotus's words are on the real clock; the day here began four hours ago
                for e in ana.team.notebook.entries:
                    if e["kind"] == presence.SAID and e["at"] > time.time() - 3600: e["at"] = time.time() - 4 * 3600 + mins * 60
            await self.ask(ana, sent, "Ben", 0.1, "Lotus, hello."); answered(0.2); await self.quiet(ana, start=2)
            got = await self.ask(ana, sent, "Ben", 11, "Lotus, what do you think of that?", who=None)        # it follows his exchange
            await until(lambda: "I'd go higher." in played["Ana"] and any("go higher" in e["text"] for e in ana.team.notebook.entries))
            self.assertEqual(got, ["Ben: Morning.", *(f"Ana: {t}" for t in self.TALK), "Unknown: Lotus, what do you think of that?"])
            self.assertEqual([t[9:] for _, t in asked[0]["stretch"]], [f"Ana: {t}" for t in self.TALK]); self.assertEqual(len(asked), 1)
            answered(11.1)
            for t in self.TALK: await self.hear(ana, 11.5, "Ana", t)
            await self.ask(ana, sent, "Ben", 12, "And Lotus, when?", who=None); self.assertEqual(len(asked), 1)   # Lotus was only just talking with him: no wait
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_an_answer_that_comes_just_as_theres_more_to_go_by_stands(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; calls = []
            async def judged(name, stretch, before, after):
                calls.append(name); j = ana.team.judging; now, j.now = j.now, None; j.put(j.doubts[-1]); j.now = now   # he said more, too late to stop this
                return judge.Verdict("there", ((stretch[0][0], stretch[-1][0]),))
            ana.team.judging.judge = judged; await self.quiet(ana)
            self.assertEqual(len(await self.ask(ana, sent, "Ben", 11, "Lotus, what do you think of that?")), 5); await asyncio.sleep(0.1)
            self.assertEqual((calls, self.notes(sent)), (["Ben"], []))
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_two_people_back_at_once_are_both_judged(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judge(ana, ("there", (1, 3)), ("there", (1, 3)), after=0.1)
            await self.hear(ana, 0, "Cy", "Hello."); await self.linked(ana, "Cy"); await self.quiet(ana, start=1)
            await asyncio.gather(self.hear(ana, 11, "Ben", "Hm."), self.hear(ana, 11, "Cy", "Right."))
            await until(lambda: len(ana.team.notebook.vouched) == 2); self.assertEqual(sorted(a["name"] for a in asked), ["Ben", "Cy"])
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_a_turn_waits_only_so_long_and_a_late_verdict_comes_as_earlier(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; self.judge(ana, ("there", (1, 3)), after=0.8); await self.quiet(ana); t0 = time.time()
            self.assertEqual(await self.ask(ana, sent, "Ben", 11, "Lotus, what do you think of that?"), ["Ben: Morning.", "Ben: Lotus, what do you think of that?"])
            self.assertLess(time.time() - t0, 0.75); self.assertIn("isn't settled", self.notes(sent)[0])
            await until(lambda: ana.team.notebook.vouched); n = len(self.turns(sent, "Ben")); await asyncio.sleep(0.2)
            self.assertEqual(len(self.turns(sent, "Ben")), n)                                             # no turn of its own
            self.assertEqual(await self.ask(ana, sent, "Ben", 12, "Lotus, and now?"), [*(f"Ana: {t}" for t in self.TALK), "Ben: Lotus, and now?"])
            self.assertIn("earlier", self.notes(sent)[1])
        with mock.patch.object(visits, "JUDGE_WAIT_S", 0.3): self.run_rooms(f, up=("Ana", "Ben"))

    def test_nobody_else_waits_and_too_little_said_isnt_judged(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judge(ana, ("there", (1, 3)), after=1.5); await self.quiet(ana); t0 = time.time()
            await self.hear(ana, 11, "Ben", "Hm."); self.assertEqual(await self.ask(ana, sent, "Cy", 11.1, "Lotus, and me?"), ["Cy: Lotus, and me?"])
            await self.hear(ana, 11.2, "Ana", "Lotus, what's first?"); await until(lambda: self.turns(sent, "Ana")); self.assertLess(time.time() - t0, 1.4)
            await until(lambda: ana.team.notebook.vouched)
            await self.hear(ana, 59, "Ben", "Hm."); await self.hear(ana, 60, "Ana", "Just one thing.")
            got = await self.ask(ana, sent, "Ben", 70, "Lotus, what's next?"); self.assertNotIn("Ana: Just one thing.", got); self.assertEqual(len(asked), 1)
            self.assertIn("isn't shown", self.notes(sent)[-1])
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_the_end_of_a_conversation_is_judged_after_anyone_whos_waiting(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; order = []
            async def judged(name, stretch, before, after):
                order.append((name, bool(after))); await asyncio.sleep(0.3)
                return judge.Verdict("there", ((stretch[0][0], stretch[-1][0]),))
            ana.team.judging.judge = judged
            await self.quiet(ana); await self.hear(ana, 10, "Ana", "That's it.", conv="c2")                  # c1 is over: its tail is judged...
            await until(lambda: order == [("Ben", False)])
            await self.hear(ana, 11, "Cy", "Hi.", conv="c2"); await self.linked(ana, "Cy")
            for i in range(3): await self.hear(ana, 12 + i, "Ana", f"Point {i}.", conv="c2")
            got = await self.ask(ana, sent, "Cy", 21, "Lotus, what do you think?", conv="c2")               # ...but Cy is waiting for an answer
            self.assertEqual(got, ["Cy: Hi.", *(f"Ana: Point {i}." for i in range(3)), "Cy: Lotus, what do you think?"])
            await until(lambda: "ben" in ana.team.notebook.vouched); self.assertEqual(order, [("Ben", False), ("Cy", True), ("Ben", False)])
            self.assertEqual(await self.ask(ana, sent, "Ben", 22, "Lotus, where were we?", conv="c2"),
                             ["Ben: Morning.", *(f"Ana: {t}" for t in self.TALK), "Ben: Lotus, where were we?"])
            self.assertNotIn("Ana", [n for n, _ in order])                                                  # the room's owner: not in this step
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_the_owner_is_answered_while_a_friends_turn_waits(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; self.judge(ana, ("there", (1, 3)), after=1.5); await self.quiet(ana); n, t0 = len(self.turns(sent, "Ben")), time.time()
            await self.hear(ana, 11, "Ben", "Lotus, what do you think of that?"); await self.hear(ana, 11.1, "Ana", "Lotus, what's first?")
            await until(lambda: any("what's first" in t for t in self.turns(sent, "Ana"))); self.assertLess(time.time() - t0, 1.4)
            self.assertEqual(len(self.turns(sent, "Ben")), n); await until(lambda: len(self.turns(sent, "Ben")) > n)
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_two_who_ask_at_once_are_both_answered_whoever_calls_lotus_meanwhile(self):
        async def f(rooms, say, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]; self.judge(ana, ("there", (1, 3)), after=0.3); await self.quiet(ana); n = len(self.turns(sent, "Ben"))
            async def answer(text):
                await asyncio.sleep(0.5); await ben.session.say({"text": "Forty dollars.", "last": True})
                ben.session.idle_turn = True; ben.session.turn_over("s", tv.types.SimpleNamespace(duration_ms=1, duration_api_ms=1), 0.0, {})
            ben.session.answer = answer
            await self.hear(ana, 11, "Ben", "Lotus, what was the price?"); await until(lambda: len(self.turns(sent, "Ben")) > n)
            await self.hear(ana, 11.1, "Ana", "Lotus, what's the capital of France?")                       # after his turn went, before he's answered
            await until(lambda: "Forty dollars." in played["Ana"] and any(p.startswith("Ana,") for p in played["Ana"])); self.assertIn("Forty dollars.", played["Ana"])
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_answers_ready_together_are_said_in_the_order_they_were_asked_with_a_pause_between(self):
        async def f(rooms, say, played, sent):
            ana, at = rooms["Ana"], []; real = ana.mouth.play
            def play(parts): t = time.time(); r = real(parts); time.sleep(0.05); at.append((t, time.time())); return r
            ana.mouth.play = play; ana.asked_at = 30.0; n = len(played["Ana"])
            await asyncio.gather(*(ana.speak(ana.whole(t), whom=w, asked=a) for t, w, a in (("The first in line.", "cy", 1.0), ("Third.", "ben", 20.0), ("Second.", None, 10.0), ("Last.", None, None))))
            self.assertEqual(played["Ana"][n:], ["The first in line.", "Second.", "Third.", "Last."])
            self.assertTrue(all(b - a >= 0.29 for (_, a), (b, _) in zip(at, at[1:])), at)
        with mock.patch.object(listener, "BETWEEN_S", 0.3): self.run_rooms(f, up=("Ana",))

    def test_a_turn_that_waits_says_one_moment_and_then_comes_with_what_was_said(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; self.judge(ana, ("there", (1, 3)), after=1.0); await self.quiet(ana)
            got = await self.ask(ana, sent, "Ben", 11, "Lotus, what do you think of that?"); self.assertEqual(len(got), 5 + 1); self.assertIn("One moment, Ben.", played["Ana"])
            self.assertEqual(got[1:4], [f"Ana: {t}" for t in self.TALK])
        with mock.patch.object(visits, "JUDGE_SAY_S", 0.2): self.run_rooms(f, up=("Ana", "Ben"))

    async def exchange(self, ana, sent):
        """Ben has just been answered by his Lotus, so what an unnamed voice says next is likely his; then he's quiet for long."""
        await self.hear(ana, 0, "Ben", "Hi."); await self.linked(ana, "Ben"); await self.ask(ana, sent, "Ben", 0.1, "Lotus, hello.")
        await until(lambda: any(e["kind"] == presence.SAID for e in ana.team.notebook.entries))
        for e in ana.team.notebook.entries:
            if e["kind"] == presence.SAID: e["at"] = time.time() - 4 * 3600 + 12
        await self.quiet(ana, start=2)

    def test_one_silence_is_judged_once_however_often_they_speak_up_after_it(self):
        """The first answer stands: a later one once gave what "Ben was out" had held back, and each began the wait again."""
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judge(ana, *[("left",)], *[("there", (1, 3))] * 9, after=0.9); self.says(rooms["Ben"], ["ok"] * 12)
            await self.exchange(ana, sent); n, t0 = len(self.turns(sent, "Ben")), time.time()
            for i, who in enumerate((None, None, "Ben", None)): await self.hear(ana, 11 + i / 50, who, f"Lotus, try {i}."); await asyncio.sleep(0.2)
            await until(lambda: len(self.turns(sent, "Ben")) > n); self.assertLess(time.time() - t0, 1.1); await asyncio.sleep(1.2)
            for i in range(3): await self.hear(ana, 11.2 + i, None, f"Lotus, and {i}."); await asyncio.sleep(0.1)
            self.assertEqual(len(asked), 1); got = "".join(self.turns(sent, "Ben")[n:]); self.assertIn("Ben was out", got); self.assertNotIn("forty", got)
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_second_long_silence_is_judged_though_no_voiceprint_named_him_after_either(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judge(ana, ("unsure",), ("left",)); self.says(rooms["Ben"], ["ok"] * 12); await self.exchange(ana, sent)
            await self.ask(ana, sent, "Ben", 11, "Lotus, hm.", who=None)
            for e in ana.team.notebook.entries:   # Lotus's words are on the real clock
                if e["kind"] == presence.SAID and e["at"] > time.time() - 3600: e["at"] = time.time() - 4 * 3600 + 11.1 * 60
            for i in range(3): await self.hear(ana, 12 + i, "Ana", f"Point {i}.")
            await self.ask(ana, sent, "Ben", 20, "Lotus, and now?", who=None)
            self.assertEqual([[t[9:] for _, t in a["stretch"]] for a in asked][1:], [[f"Ana: Point {i}." for i in range(3)]]); self.assertIn("Ben was out", self.notes(sent)[0])
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_another_question_of_his_lotuss_isnt_about_whether_he_was_there(self):
        for q, about in (("Which slot do you want?", False), ("Is there anything else, Ben?", False), ("If it came up in the last few minutes, were you here for that?", True),
                         ("Were you here when it came up, and what do you remember them saying?", True), ("What do you remember of it?", True), ("What did they say?", True)):
            self.assertEqual(bool(visits.ABOUT_IT.search(q)), about, q)
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judge(ana, ("unsure",), ("there", (1, 3))); self.says(rooms["Ben"], ["Which slot do you want?", "Booked."]); await self.quiet(ana)
            await self.ask(ana, sent, "Ben", 11, "Lotus, book the dentist."); await until(lambda: any("slot" in e["text"] for e in ana.team.notebook.entries))
            await self.ask(ana, sent, "Ben", 11.2, "Lotus, the first one."); self.assertEqual(len(asked), 1)
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_the_owners_request_isnt_lost_if_the_judge_answers_while_the_gate_scores_it(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; self.judge(ana, ("there", (1, 3)), after=0.3); await self.quiet(ana); n = len(self.turns(sent, "Ben"))
            async def screen(ln, waking=False, **kw):
                if ln["who"] == "Ana": await asyncio.sleep(0.8)
                return None if waking or "Lotus" in ln["text"] else {}
            ana.screen = screen
            await asyncio.gather(self.hear(ana, 11, "Ben", "Lotus, what do you think of that?"), self.hear(ana, 11.1, "Ana", "Lotus, what's first?"))
            await until(lambda: len(self.turns(sent, "Ben")) > n and any("what's first" in t for t in self.turns(sent, "Ana"))); self.assertIn("what's first", "".join(self.turns(sent, "Ana")))
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_bye_to_someone_else_and_a_few_words_are_judged_together_with_one_note_at_most(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judge(ana, ("unsure",)); await self.hear(ana, 0, "Cy", "I'm off."); await self.hear(ana, 0.1, "Ben", "Bye, Cy, drive safe."); await self.linked(ana, "Ben")
            for i, (who, text) in enumerate((("Ana", "One."), ("Ana", "Two."), ("Ben", "Hm."), ("Ana", "Three."))): await self.hear(ana, 0.2 + i / 20, who, text)
            await self.ask(ana, sent, "Ben", 0.5, "Lotus, what do you think of that?"); self.assertEqual(len(self.notes(sent)), 1)
            self.assertEqual([t[9:] for _, t in asked[0]["stretch"]], ["Ana: One.", "Ana: Two.", "Ben: Hm.", "Ana: Three."])
            j = ana.team.judging; at = lambda n: [{"at": T0 + n, "seq": 900 + n}]
            j.doubts = [visits.Doubt(ana.team.notebook, "ben", "Ben", "c1", n, at(n * 60), {"seq": 1}, s) for n, s in enumerate(("short", "left", "open", "short"))]
            note, = j.notes("ben"); self.assertIn("What were they saying?", note); self.assertEqual(note.count(" to "), 1 + 3 + note.count("shown to")); self.assertEqual(j.notes("ben"), [])
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_the_rest_of_a_silence_is_judged_by_itself_once_hes_surely_back(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judge(ana, ("unsure",), ("there", (1, 3))); self.says(rooms["Ben"], ["ok"] * 12); await self.exchange(ana, sent)
            await self.ask(ana, sent, "Ben", 11, "Lotus, hm.", who=None)
            for i in range(3): await self.hear(ana, 12 + i, "Ana", f"Point {i}.")
            got = await self.ask(ana, sent, "Ben", 20, "Lotus, what do you think?"); self.assertEqual(got, ["Ana: Point 0.", "Ana: Point 1.", "Ana: Point 2.", "Ben: Lotus, what do you think?"])
            self.assertEqual([[t[9:] for _, t in a["stretch"]] for a in asked], [[f"Ana: {t}" for t in self.TALK], [f"Ana: Point {i}." for i in range(3)]])
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_his_answer_is_judged_before_his_lotus_goes_on(self):
        """What he asked first is answered then, or he's told plainly; and an answer in two breaths is judged by both."""
        for verdict, says in ((("there", (1, 3)), "answer that now"), (("unsure",), "say plainly that you can't share that part")):
            async def f(rooms, say, played, sent):
                ana, ben = rooms["Ana"], rooms["Ben"]; asked = self.judge(ana, ("unsure",), verdict, verdict, after=0.4); await self.quiet(ana)
                self.says(ben, ["Were you here for that? What were they saying?", "Right.", "Right."])
                await self.ask(ana, sent, "Ben", 11, "Lotus, what do you think of that?"); await until(lambda: any("Were you here" in e["text"] for e in ana.team.notebook.entries))
                n = len(self.turns(sent, "Ben")); await self.hear(ana, 11.3, "Ben", "Yeah, Lotus, I was."); await asyncio.sleep(0.2); await self.hear(ana, 11.4, "Ben", "Lotus, it was forty dollars, launching Tuesday.")
                await until(lambda: len(self.turns(sent, "Ben")) > n); turn = self.turns(sent, "Ben")[n]
                self.assertIn(says, turn); self.assertIn("it was forty dollars, launching Tuesday.", turn); self.assertEqual("The price is forty" in turn, verdict[0] == "there")
                self.assertTrue(asked[-1]["after"][-1][1].endswith("launching Tuesday."))
            with self.subTest(verdict[0]): self.run_rooms(f, up=("Ana", "Ben"))

    def test_someone_who_only_says_yes_is_asked_once_more_what_they_remember(self):
        """Most people do just say yes, and that can't settle it."""
        for last, says in ((("there", (1, 3)), "answer that now"), (("unsure",), "Don't ask again")):
            async def f(rooms, say, played, sent):
                ana, ben = rooms["Ana"], rooms["Ben"]; asked = self.judge(ana, ("unsure",), ("unsure",), last); await self.quiet(ana)
                self.says(ben, ["Were you here for that?", "What do you remember of it?", "Right.", "Right."])
                await self.ask(ana, sent, "Ben", 11, "Lotus, what do you think of that?"); await until(lambda: any("Were you here" in e["text"] for e in ana.team.notebook.entries))
                await self.ask(ana, sent, "Ben", 11.2, "Yes Lotus, I was sitting right here."); self.assertIn("What do you remember of it?", self.notes(sent)[0])
                await until(lambda: any("remember of it" in e["text"] for e in ana.team.notebook.entries))
                got = await self.ask(ana, sent, "Ben", 11.4, "Lotus, it was forty dollars."); self.assertIn(says, self.notes(sent)[0]); self.assertEqual(len(got), 4 if last[0] == "there" else 1)
                await self.ask(ana, sent, "Ben", 11.6, "Lotus, really?"); self.assertEqual(len(asked), 3)
            with self.subTest(last[0]): self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_judge_that_never_answers_holds_a_turn_no_longer_than_it_may(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            async def judged(*a): await asyncio.sleep(60)
            ana.team.judging.judge = judged; await self.quiet(ana); n, t0 = len(self.turns(sent, "Ben")), time.time(); put = []
            real = ana.team.links["ben"].send
            ana.team.links["ben"].send = lambda b: (put.append(time.time() - t0) if b["t"] == "turn" else None, real(b))
            await self.hear(ana, 11, "Ben", "Lotus, what do you think?"); await asyncio.sleep(0.5); await self.hear(ana, 11.1, "Ben", "Lotus, well?")
            await until(lambda: len(self.turns(sent, "Ben")) > n); self.assertGreaterEqual(put[0], 1.0); self.assertLess(put[0], 1.1)
        with mock.patch.object(visits, "JUDGE_WAIT_S", 1.0): self.run_rooms(f, up=("Ana", "Ben"))

    def test_the_judge_reads_no_words_of_his_own_lotus_and_no_name_someone_gave_a_voice(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judge(ana, ("unsure",)); self.says(rooms["Ben"], ["You're on the couch, Ben, listening.", "ok"])
            await self.hear(ana, 0, "Ben", "Hi."); await self.linked(ana, "Ben"); await self.ask(ana, sent, "Ben", 0.1, "Lotus, hello.")
            await until(lambda: any("couch" in e["text"] for e in ana.team.notebook.entries)); await self.hear(ana, 1, "Ben", "Thanks.")
            for i, g in enumerate(("Ben", "Guest 2", "Benny")): await self.hear(ana, 2 + i, None, "The sink's done.", guest=g, scores={"Ana": .2, "Ben": .1}, dur=3.0)
            await self.ask(ana, sent, "Ben", 11, "Lotus, what's next?")
            self.assertEqual([t[9:].split(" [")[0] for _, t in asked[0]["stretch"]], ["Guest", "Guest 2", "Guest"]); self.assertNotIn("couch", str(asked))
        self.run_rooms(f, up=("Ana", "Ben"))


class Leaving(Judged):
    """The goodbyes no pattern knows (gate.leaving), with a stand-in for the gate's model."""
    for _n in [n for n in dir(Judged) if n.startswith("test_")]: locals()[_n] = None
    BYE = "Right, duty calls."

    def gate(self, ana, p, after=0.0):
        asked = []
        async def leaving(client, earlier, latest):
            asked.append(latest["text"]); await asyncio.sleep(after)
            if isinstance(p, Exception): raise p
            return p if latest["text"] == self.BYE else 0.2
        async def screen(ln, waking=False, **kw): return None if waking or "Lotus" in ln["text"] else {}
        ana.gate_on, ana.jev, ana.screen = True, object(), screen
        return asked, [mock.patch.object(listener.gate, "leaving", leaving), mock.patch.object(listener.gate, "LEAVING_AT", 0.5)]

    def out_for_a_while(self, p, gets_it, after=0.0, pause=0.1):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked, ps = self.gate(ana, p, after); self.judge(ana, ("left",), ("left",))
            for x in ps: x.start()
            try:
                await self.hear(ana, 0, "Ana", "Morning."); await self.hear(ana, 1, "Ben", "Morning."); await self.linked(ana, "Ben")
                t0 = time.time(); await self.hear(ana, 2, "Ben", self.BYE); self.assertLess(time.time() - t0, 0.2)      # nothing waits for it
                for i, t in enumerate(self.TALK): await self.hear(ana, 2.5 + i / 4, "Ana", t)
                await asyncio.sleep(pause); got = await self.ask(ana, sent, "Ben", 4.5, "Lotus, what's next?")
                self.assertEqual([l for l in got if l.startswith("Ana: ")], [f"Ana: {t}" for t in self.TALK] if gets_it else []); self.assertIn(self.BYE, asked)
                self.assertFalse(any(t in open(os.path.join(self.tmp, "listener-Ana.jsonl")).read() for t in (self.BYE, "duty")) if p == 0.9 else False)
            finally:
                for x in ps: x.stop()
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_goodbye_the_model_hears(self): self.out_for_a_while(0.9, False)
    def test_not_a_goodbye_or_no_answer_and_the_pattern_decides(self):
        for p in (0.1, RuntimeError("down")):
            with self.subTest(p): self.out_for_a_while(p, True)

    def test_an_answer_once_theyre_back_still_counts_if_nothing_was_sent(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; _, ps = self.gate(ana, 0.9, after=0.5); asked = self.judge(ana, ("left",))
            for x in ps: x.start()
            try:
                await self.hear(ana, 0, "Ana", "Morning."); await self.hear(ana, 1, "Ben", "Morning."); await self.linked(ana, "Ben"); await self.hear(ana, 2, "Ben", self.BYE)
                for i, t in enumerate(self.TALK): await self.hear(ana, 2.5 + i / 4, "Ana", t)
                await self.hear(ana, 4.5, "Ben", "I'm back."); self.assertEqual(asked, []); await until(lambda: len(asked) == 1)
                self.assertNotIn("forty", str(await self.ask(ana, sent, "Ben", 5, "Lotus, what's next?"))); self.assertIn("Ben was out", "".join(self.turns(sent, "Ben")))
            finally:
                for x in ps: x.stop()
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_the_model_tells_bye_to_someone_else_from_leaving(self):
        with mock.patch.object(Leaving, "BYE", "Bye, Cy, drive safe."):
            self.out_for_a_while(0.02, True); self.out_for_a_while(0.2, False); self.out_for_a_while(RuntimeError("down"), False)

    def test_bye_to_someone_else_said_late_changes_nothing(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; _, ps = self.gate(ana, 0.02, after=0.5); asked = self.judge(ana, ("left",))
            for x in ps: x.start()
            try:
                await self.hear(ana, 0, "Ana", "Morning."); await self.hear(ana, 1, "Ben", "Morning."); await self.linked(ana, "Ben"); await self.hear(ana, 2, "Ben", self.BYE)
                for i, t in enumerate(self.TALK): await self.hear(ana, 2.5 + i / 4, "Ana", t)
                await self.hear(ana, 4.5, "Ben", "I'm back."); await until(lambda: len(asked) == 1); await asyncio.sleep(0.6)
                self.assertNotIn("forty", str(await self.ask(ana, sent, "Ben", 5, "Lotus, what's next?")))
            finally:
                for x in ps: x.stop()
        with mock.patch.object(Leaving, "BYE", "Bye, Cy, drive safe."): self.run_rooms(f, up=("Ana", "Ben"))

    def test_nobody_is_asked_about_when_theyre_alone(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked, ps = self.gate(ana, 0.9)
            for x in ps: x.start()
            try: await self.hear(ana, 1, "Ben", "Morning."); await self.hear(ana, 2, "Ben", self.BYE); await asyncio.sleep(0.05); self.assertEqual(asked, [])
            finally:
                for x in ps: x.stop()
        self.run_rooms(f, up=("Ana", "Ben"))



if __name__ == "__main__":
    unittest.main()
