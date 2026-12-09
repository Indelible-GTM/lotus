"""A conversation in Ana's room, and what Ana's team gets of it (visits.Team.share_work, teamshare.py): rooms end to end with test_presence.py's
harness, the model, Lotus ID and the sending stood in for. The hour is cut to nothing except where a test is about it.

    .venv/bin/python -m unittest discover -s tests -p test_team_room.py
"""
import _env  # noqa: F401
import asyncio, datetime, json, os, time, types, unittest
from unittest import mock

import test_presence as tp   # puts the repo and relay/ on sys.path
import attendees, claude_brain, codex_brain, listener, notice, teamshare, visits
from test_presence import until

OLD = {"ana": 1.0, "ben": 1.0, "cy": 1.0}   # in the team since long ago


class Share(unittest.TestCase):
    tearDown, hear = tp.Rooms.tearDown, tp.Rooms.hear

    def setUp(self):
        tp.Rooms.setUp(self); on = mock.patch.dict(os.environ, LOTUS_TEAMS="1"); on.start(); self.addCleanup(on.stop)

    def room(self, talk, reply, team=OLD, hold=0, during=None, end=None, kept=lambda: [], planned=(), first=None, last=None):
        """What each person was sent (their last copy: its words, whether it's the team's) after `talk` [(who, words)] in Ana's room. `reply`: the model's."""
        sent, own, asked, events = {}, [], [], []
        self.told = told = []
        async def ask(t, text, instructions=None, timeout=None):
            if instructions: return json.dumps({"outsider": "unsure"})   # the look while it goes on (test_notice.py)
            asked.append(text)
            return reply if isinstance(reply, str) else json.dumps(reply)
        def send(conv, parts, team=False, own=None):
            for p, es in parts.items(): sent[p] = [e["text"] for e in es], team
        async def f(rooms, *a):
            ana = rooms["Ana"]; ana.logs = self.tmp; real = ana.event
            ana.event = lambda kind, **kw: (events.append((kind, kw)) if kind == "team_share" else None, real(kind, **kw))[1]
            if first: await first(ana)
            for i, (who, text) in enumerate(talk):
                if who == "told": ana.spoke_at = time.time() - 4 * 3600 + i * 6; ana.spoke(text, by=visits.CODE)   # between the lines, as `hear` times them
                else: await self.hear(ana, i / 10, who, text)
            if last: await last(ana)
            await ana.on_end()
            if during: await until(lambda: events); during(ana)
            await asyncio.sleep(0.6)
            if end: await end(ana, sent); await asyncio.sleep(0.1)
        with mock.patch.object(attendees, "send", send), mock.patch.object(attendees, "save_own", lambda c, es: own.append([e["text"] for e in es])), \
             mock.patch.object(attendees, "team", lambda: team[any(k == "team_share" for k, _ in events)] if isinstance(team, list) else team() if callable(team) else team), mock.patch.object(teamshare, "HOLD_S", hold), \
             mock.patch.object(attendees, "kept_talks", lambda: kept()), mock.patch.object(attendees, "keep_talk", lambda *a: told.append(a) or True), \
             mock.patch("attendees.around", lambda a, z: list(planned)), mock.patch("visits.Team.ask_work", ask):
            tp.Rooms.run_rooms(self, f, up=("Ana",))
        self.asked, self.own, self.events = asked, own, events
        return sent

    WORK = [("Ben", "Monthly or annual?"), ("Ana", "Monthly, forty nine dollars."), ("Ana", "How is your mother?"), ("Ben", "Better, thanks.")]
    YES = {"outsider": "no", "members": ["Ana", "Ben"], "work": [[1, 2]], "about": "work", "late": None}

    def test_the_third_gets_the_work_and_only_that(self):
        sent = self.room(self.WORK, self.YES)
        self.assertEqual(sent["cy"], (["Monthly or annual?", "Monthly, forty nine dollars."], True))
        self.assertEqual(sent["ben"], ([w for _, w in self.WORK], False))   # Ben was there: all of it, as ever
        self.assertEqual(self.own, [["Monthly or annual?", "Monthly, forty nine dollars."]])   # Ana's own part begins at their first words

    def test_a_member_who_came_in_late_gets_the_work_before_it_with_their_own_part(self):
        sent = self.room([("Ana", "The price is forty nine."), *self.WORK], {**self.YES, "work": [[1, 3]]})
        self.assertEqual(sent["ben"], (["The price is forty nine.", *(w for _, w in self.WORK)], True))
        self.assertEqual(self.own, [])   # Ana was there for all of it

    def test_a_member_and_someone_else(self):
        sent = self.room([("Ana", "Hi Mom."), (None, "You look thin."), ("Ana", "We're closing a customer.")], self.YES)
        self.assertEqual((sent, self.asked), ({}, []))   # one member: not even read

    def test_not_shared(self):
        for reply in ({**self.YES, "outsider": "yes"}, {**self.YES, "outsider": "unsure"}, {**self.YES, "members": ["Ana"]}, {**self.YES, "members": ["Ana", "Cy"]},
                      {**self.YES, "work": []}, "I can't say", {**self.YES, "work": [[1, 99]]}):
            with self.subTest(reply): self.assertNotIn("cy", self.room(self.WORK, reply)); self.assertEqual(len(self.asked), 1)

    def test_only_in_a_team_and_only_since_they_joined(self):
        now = time.time()
        for team in ({}, {"ana": 1.0, "cy": 1.0}, {"ben": 1.0, "cy": 1.0}, {**OLD, "ben": now}, {**OLD, "ana": now}):
            with self.subTest(team): self.assertNotIn("cy", self.room(self.WORK, self.YES, team=team)); self.assertEqual(self.asked, [])
        self.assertNotIn("cy", self.room(self.WORK, self.YES, team={**OLD, "cy": now}))

    def test_who_left_the_team_in_the_hour(self):
        for gone in OLD:
            with self.subTest(gone): self.assertNotIn("cy", self.room(self.WORK, self.YES, team=[OLD, {p: t for p, t in OLD.items() if p != gone}]))

    def test_nothing_goes_before_the_hour_is_over_or_once_the_day_is_forgotten(self):
        self.assertNotIn("cy", self.room(self.WORK, self.YES, hold=3600))
        self.assertEqual([e[1]["do"] for e in self.events], ["share"])
        def forget(ana): ana.team.notebook = ana.team.yesterday = None
        self.assertNotIn("cy", self.room(self.WORK, self.YES, hold=0.2, during=forget))

    def test_the_owner_wasnt_there(self):
        sent = self.room([("Ben", "Ship it Friday?"), ("Cy", "Friday.")], {**self.YES, "members": ["Ben", "Cy"]})
        self.assertEqual(self.own, [["Ship it Friday?", "Friday."]])
        self.assertNotIn("ana", sent)   # nothing is sent to its own machine

    def test_anyone_who_was_there_stops_it_in_the_hour(self):
        for who in ("ana", "ben", None):   # None: a voice nobody knows
            with self.subTest(who):
                said = []
                self.assertNotIn("cy", self.room(self.WORK, self.YES, hold=0.3, during=lambda ana: said.append(ana.team.keep_between(who))))
                self.assertIn("doesn't go to the team", said[0]); self.assertEqual(self.own, [])

    def test_someone_who_wasnt_there_cant(self):
        said = []
        async def end(ana, sent): said.append(ana.team.keep_between("cy")); said.append(ana.team.keep_between("cy", "what"))
        self.assertIn("cy", self.room(self.WORK, self.YES, end=end)); self.assertTrue(all(s.startswith("Not done") for s in said), said)

    def test_after_the_hour_its_taken_back_and_who_was_there_keeps_their_own_part(self):
        said = []
        async def end(ana, sent): self.assertTrue(sent["cy"][0]); said.append(ana.team.keep_between("ben"))
        sent = self.room([("Ana", "The price is forty nine."), *self.WORK], {**self.YES, "work": [[1, 3]]}, end=end)
        self.assertIn("being taken back", said[0])
        self.assertEqual(sent["cy"], ([], False)); self.assertEqual(sent["ben"], ([w for _, w in self.WORK], False))
        self.room(self.WORK, self.YES, end=end)
        self.assertEqual(self.own, [["Monthly or annual?", "Monthly, forty nine dollars."], []])   # Ana's extra lines go too

    def test_an_earlier_conversation_by_its_time(self):
        """Ben is back an hour later: by the time it's the earlier one, and without it the one he's in now."""
        clock = lambda es: time.strftime("%H:%M", time.localtime(es[0]["at"]))
        async def end(ana, sent):
            first = ana.team.entries_of("c1")
            await self.hear(ana, 60, "Ben", "Lotus, don't share what we said earlier.", conv="c2"); await self.hear(ana, 61, "Ana", "Right.", conv="c2")
            self.assertIn(clock(first), ana.team.keep_between("ben", clock(first))); self.assertEqual(list(ana.team.between_us), ["c1"])
            ana.team.keep_between("ben"); self.assertEqual(list(ana.team.between_us), ["c1", "c2"])
            far = time.strftime("%H:%M", time.localtime(first[0]["at"] - 2 * 3600)); self.assertTrue(ana.team.keep_between("ben", far).startswith("Not done"))
        self.assertEqual(self.room(self.WORK, self.YES, end=end)["cy"], ([], False))

    def test_a_teammates_lotus_that_heard_it_too_was_asked_to_keep_it(self):
        now = time.time() - 4 * 3600; span = now - 60, now + 60   # when tp.Rooms.hear has it
        self.assertNotIn("cy", self.room(self.WORK, self.YES, kept=lambda: [({"ben"}, *span)]))
        self.assertNotIn("cy", self.room(self.WORK, self.YES, kept=lambda: None))   # Lotus ID doesn't answer
        for other in (({"dee"}, *span), ({"ben"}, now - 900, now - 800)):           # another talk then; another time
            with self.subTest(other): self.assertIn("cy", self.room(self.WORK, self.YES, kept=lambda: [other]))

    def test_asked_after_it_went_its_taken_back_here_too(self):
        notes = []
        async def end(ana, sent):
            self.assertTrue(sent["cy"][0]); now = time.time() - 4 * 3600; notes.append(({"ben"}, now - 60, now + 60))
            await ana.team.ask_team(); self.assertEqual(ana.team.shared, {})
        self.assertEqual(self.room(self.WORK, self.YES, end=end, kept=lambda: list(notes))["cy"], ([], False))
        self.assertEqual(self.own[-1], [])

    def test_one_conversation_going_out_doesnt_hide_that_another_was_kept(self):
        """The question that would have said so failed, and the next answer comes with another conversation's sending."""
        notes, down = [], []
        async def end(ana, sent):
            t = ana.team; es = t.entries_of(next(iter(t.shared))); conv = es[0]["conv"]
            other = [t.notebook.add(**{**{k: x for k, x in e.items() if k != "seq"}, "conv": "c9", "at": e["at"] + 7200}) for e in es]
            notes.append(({"ben"}, es[0]["at"], es[-1]["at"])); down.append(1); await t.ask_team(); self.assertIn(conv, t.shared)
            down.clear(); await t.send_work("c9", [t.notebook], set(OLD), {"ana", "ben"}, 2, other[:1])
            self.assertEqual(list(t.shared), ["c9"])
        self.room(self.WORK, self.YES, end=end, kept=lambda: None if down else list(notes))

    def test_keeping_tells_the_teams_other_lotuses(self):
        async def end(ana, sent): ana.team.keep_between("ben"); await asyncio.sleep(0.05)
        self.room(self.WORK, self.YES, end=end)
        (who, a, z), = self.told; self.assertEqual(who, {"ana", "ben"}); self.assertLessEqual(a, z)

    def test_the_calendar_is_read_with_it(self):
        self.room(self.WORK, self.YES, planned=["14:00-15:00 Pricing; invited: Ana, Ben"])
        self.assertIn("event | 14:00-15:00 Pricing; invited: Ana, Ben", self.asked[0])

    UNSURE = {**YES, "outsider": "unsure"}

    def unsure(self, answer, reply=UNSURE, talk=WORK):
        """What the third got, what Lotus was told to ask, and what `answer(team)` said, when a model can't tell whether someone else was there."""
        notes, said = [], []
        async def end(ana, sent):
            self.assertFalse(any(team for _, team in sent.values())); notes.extend(t for _, t in ana.pending if "couldn't tell" in t); self.assertFalse(ana.wake)
            said.append(answer(ana.team)); await asyncio.sleep(0.3)
        return self.room(talk, reply, end=end).get("cy"), notes, said[0]

    def test_unsure_it_asks_and_goes_only_once_the_owner_says_nobody_was(self):
        got, notes, said = self.unsure(lambda t: t.nobody_else())
        self.assertEqual(got, (["Monthly or annual?", "Monthly, forty nine dollars."], True)); self.assertEqual(len(notes), 1); self.assertIn("Ana and Ben", notes[0])
        for w in ("Monthly", "mother"): self.assertNotIn(w, notes[0])
        self.assertEqual(self.unsure(lambda t: "nothing")[0], None)
        got, _, _ = self.unsure(lambda t: (t.keep_between("ben"), t.nobody_else())[1]); self.assertEqual(got, None)   # Ben said no first

    def test_nobody_is_asked_about_a_conversation_the_owner_wasnt_in(self):
        got, notes, said = self.unsure(lambda t: t.nobody_else(), {**self.UNSURE, "members": ["Ben", "Cy"]}, [("Ben", "Ship it Friday?"), ("Cy", "Friday.")])
        self.assertEqual(notes, []); self.assertTrue(said.startswith("Not done"))

    def test_asking_to_share_does_nothing(self):
        async def end(ana, sent): self.assertTrue(ana.team.nobody_else().startswith("Not done"))
        self.assertNotIn("cy", self.room(self.WORK, {**self.YES, "outsider": "yes"}, end=end))

    def test_its_words_go_with_the_day(self):
        async def end(ana, sent):
            team = ana.team; self.assertIn("c1", team.shared); team.unsure["c1"] = team.shared["c1"]
            day = listener.day() + datetime.timedelta(1)
            with mock.patch.object(listener, "day", lambda: day), mock.patch("visits.FORGET_S", -1): team.forget()
            self.assertEqual((team.shared, team.unsure), ({}, {}))
        self.room(self.WORK, self.YES, end=end)

    def test_the_tool(self):
        """As the model calls it: the newest speaker keeps, only the owner's own voice lets it go, and a teammate's Lotus here can keep too."""
        async def end(ana, sent):
            calls, team = [], ana.team
            tool = await self.tool(ana)
            with mock.patch.object(team, "keep_between", lambda *a: calls.append(a) or "kept"), mock.patch.object(team, "nobody_else", lambda *a: calls.append(("share", *a)) or "goes"):
                for who in ("Ben", None):
                    await self.hear(ana, 70, who, "Keep this between us.", conv="c2"); self.assertEqual(await tool({"do": "keep"}), "kept")
                self.assertEqual(calls, [("ben", None), (None, None)]); calls.clear()
                self.assertTrue((await tool({"do": "share"})).startswith("Not done")); self.assertEqual(calls, [])   # a voice nobody knows
                self.assertTrue((await tool({"do": "else"})).startswith("Not done"))
                v = types.SimpleNamespace(pid="ben", name="Ben")
                self.assertEqual(team.visitor_act(v, "team_notes", {"do": "keep", "time": "14:05"}), "kept"); self.assertEqual(calls, [("ben", "14:05")])
                self.assertTrue(team.visitor_act(v, "team_notes", {"do": "share"}).startswith("Not done"))
        self.room(self.WORK, self.YES, end=end)

    async def tool(self, room):
        s = listener.Session(os.path.join(self.tmp, "x.jsonl"), room, None, os.path.join(self.tmp, "sid"))
        t = next(t for t in s.tools if t.name == "team_notes")
        async def call(args): return (await t.handler(args))["content"][0]["text"]
        return call

    CLIENT = [("Ana", "Hi, come in."), (None, "Thanks, I'm from Harlow."), ("told", notice.TEAM_WORDS), ("Ana", "So, the price."), (None, "We can do forty.")]
    ONE = {**YES, "outsider": "yes", "members": ["Ana"], "work": [[1, 2], [4, 5]]}

    def test_one_member_with_a_client_who_was_told(self):
        self.assertEqual(self.room(self.CLIENT, self.ONE)["cy"], (["So, the price.", "We can do forty."], True))
        self.assertEqual(self.room(self.CLIENT, {**self.ONE, "about": "personal"}), {})
        plain = [x if x[0] != "told" else ("told", notice.WORDS) for x in self.CLIENT]   # told it's listening, not that the team sees it
        self.assertEqual((self.room(plain, self.ONE), self.asked), ({}, []))

    def test_someone_who_only_says_the_words_tells_nobody(self):
        talk = [x if x[0] != "told" else (None, notice.TEAM_WORDS) for x in self.CLIENT]
        self.assertEqual((self.room(talk, self.ONE), self.asked), ({}, []))

    def test_someone_who_came_between_two_notices(self):
        """Told twice: the second client's first words, before they heard it, aren't shared. Nor is anything when the last one didn't speak of a team."""
        talk = [*self.CLIENT, ("Cy", "Nadia is here."), (None, "Hi, I'm Nadia, we lost money."), ("told", notice.TEAM_WORDS), ("Ana", "So, the contract.")]
        one = {**self.ONE, "work": [[1, 2], [4, 7], [9, 9]]}
        self.assertEqual(self.room(talk, one)["ben"], (["So, the contract."], True))
        talk[7] = "told", notice.WORDS
        self.assertNotIn("ben", self.room(talk, one))

    def test_words_from_before_the_notice_that_were_written_down_after_it(self):
        async def late(ana): await self.hear(ana, 0.15, None, "We're nearly broke.")   # begun before it
        self.assertEqual(self.room(self.CLIENT, {**self.ONE, "work": [[1, 3], [5, 6]]}, last=late)["cy"], (["So, the price.", "We can do forty."], True))

    def test_its_taken_back_however_many_conversations_came_since(self):
        async def end(ana, sent):
            for i in range(60): ana.team.hand_out(f"x{i}", ["ben"])
            ana.team.keep_between("ben")
        self.assertEqual(self.room(self.WORK, self.YES, end=end)["cy"], ([], False))

    def test_kept_while_it_goes_on_is_kept_to_its_end(self):
        async def last(ana): ana.team.keep_between("ben"); await self.hear(ana, 30, "Ben", "And another thing."); await self.hear(ana, 31, "Cy", "Yes?")
        self.assertNotIn("cy", [p for p, (_, team) in self.room(self.WORK, self.YES, last=last).items() if team])
        who, a, z = self.told[-1]; self.assertEqual(who, {"ana", "ben", "cy"}); self.assertGreater(z - a, 30 * 60)

    def test_yesterdays_record_going_doesnt_stop_todays(self):
        async def first(ana): ana.team.yesterday = visits.Notebook(listener.day() - datetime.timedelta(1))
        def forget(ana): ana.team.yesterday = None
        self.assertIn("cy", self.room(self.WORK, self.YES, hold=0.2, first=first, during=forget))

    def test_a_quiet_room_still_takes_back_what_a_teammate_kept(self):
        """Nobody speaks here any more. Before the day's words go, it looks once more."""
        notes = []
        async def end(ana, sent):
            now = time.time() - 4 * 3600; notes.append(({"ben"}, now - 60, now + 60)); team = ana.team; team.team_at = 0.0
            day = listener.day() + datetime.timedelta(1)
            with mock.patch.object(listener, "day", lambda: day), mock.patch("visits.FORGET_S", -1):
                team.forget(); await asyncio.sleep(0.2); team.forget()
            self.assertEqual(team.shared, {}); self.assertIsNone(team.yesterday)
        self.assertEqual(self.room(self.WORK, self.YES, end=end, kept=lambda: list(notes))["cy"], ([], False))

    def test_no_answer_about_what_was_kept_and_the_days_words_wait_for_one_but_not_for_long(self):
        notes = []
        async def end(ana, sent):
            now = time.time() - 4 * 3600; notes.append(({"ben"}, now - 60, now + 60)); team = ana.team
            day = listener.day() + datetime.timedelta(1)
            async def again(): team.team_at = 0.0; team.forget(); await asyncio.sleep(0.2); team.forget()
            with mock.patch.object(listener, "day", lambda: day), mock.patch("visits.FORGET_S", -1):
                down.append(1); await again(); self.assertTrue(team.shared)
                if answers: down.clear()
                else: team.unkept -= visits.KEPT_S
                await again(); self.assertEqual((team.shared, team.yesterday), ({}, None))
        for answers, got in ((True, ([], False)), (False, (["Monthly or annual?", "Monthly, forty nine dollars."], True))):
            down = []; notes.clear()
            with self.subTest(answers): self.assertEqual(self.room(self.WORK, self.YES, end=end, kept=lambda: None if down else list(notes))["cy"], got)

    def test_who_left_and_came_back_in_the_hour(self):
        for p in OLD:
            with self.subTest(p): self.assertNotIn("cy", self.room(self.WORK, self.YES, team=[OLD, {**OLD, p: time.time()}]))

    def test_off_on_this_machine_there_is_no_word_of_it(self):
        async def end(ana, sent):
            s = listener.Session(os.path.join(self.tmp, "x.jsonl"), ana, None, os.path.join(self.tmp, "sid"))
            self.assertNotIn("team_notes", [t.name for t in s.tools]); self.assertEqual(ana.team.sharing(), {})
            self.assertEqual((ana.team.keep_between("ben"), ana.team.between_us), ("Nothing said here goes to a team.", {}))
            for b in (claude_brain, codex_brain): self.assertNotIn("team_notes", b.instructions())
        asked = []
        with mock.patch.dict(os.environ, LOTUS_TEAMS=""): sent = self.room(self.WORK, self.YES, team=lambda: asked.append(1), end=end)
        self.assertEqual((list(sent), self.asked, self.told, asked), (["ben"], [], [], []))
        for b in (claude_brain, codex_brain): self.assertIn("team_notes", b.instructions())

    def test_a_time_that_isnt_one(self):
        async def end(ana, sent):
            v = types.SimpleNamespace(pid="ben", name="Ben")
            for bad in (1405, ["14:05"], "noon"): self.assertIn("HH:MM", ana.team.visitor_act(v, "team_notes", {"do": "keep", "time": bad}))
        self.room(self.WORK, self.YES, end=end)

    def test_what_the_log_keeps_has_no_words(self):
        self.room(self.WORK, self.YES)
        self.assertEqual(self.events, [("team_share", {"do": "share", "lines": 2, "of": 4})])


if __name__ == "__main__": unittest.main()
