"""Who was there, off the record and two people with one name, all at once: what each friend's Lotus, the judge and a model handed
the day get, where one of them touches another. Lines go the whole way, as in test_same_name.py: a made-up voice, the real
speaker.py and listen.py, a listener Room, the notebook, the real relay and bridges, and each friend's own Lotus on a machine of its
own. Of judge.py, only the program is made up (judge.ask). No model, board or network:

    .venv/bin/python -m unittest discover -s tests -p test_friends_merged.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import clock
import asyncio, datetime, json, os, tempfile, time, types, unittest
from unittest import mock

import test_same_name as same   # puts the repo and relay/ on sys.path
import gate, judge, listener, presence, visits
tv = same.test_visits
if tv: from test_relay import until

SECRET = "ninety thousand"   # in whatever is said off the record


@unittest.skipIf(tv is None, "relay/ isn't in this tree")
class Friends(same.Rooms):
    """Ana's room. Ben and Cy are her friends; Dee comes with the code. What they call themselves is each test's."""
    for _n in [n for n in dir(same.Rooms) if n.startswith("test_")]: locals()[_n] = None   # those run in their own files

    def day(self, ears, sent, played):
        """`at(secs, person id, words)`: they speak, that long into a day that began four hours ago. `asks(...)`: ...to Lotus; the lines
        of the turn that their own Lotus then gets, {words: who said them}, and its notes."""
        ana, began = ears.lis.room, datetime.datetime.now().replace(microsecond=0) - datetime.timedelta(hours=4)
        machine = {p: n for n, p in tv.PEOPLE.items()}
        async def at(secs, pid, text):
            ears.lis.t0 = began + datetime.timedelta(seconds=secs); ana.spoke_at = 0.0   # not in the minute after Lotus spoke
            ears.hear(pid, text); await asyncio.sleep(0.03)
        async def asks(secs, pid, text):
            n = len(self.turns(sent, machine[pid]))
            await at(secs, pid, text); await until(lambda: len(self.turns(sent, machine[pid])) > n)
            await until(lambda: all(v.out == 0 for v in ana.team.links.values())); await until(lambda: ana.session.idle_turn)
            for e in ana.team.notebook.entries:   # Lotus's words are on the real clock
                if e["kind"] == presence.SAID and e["at"] > time.time() - 3600: e["at"] = (began + datetime.timedelta(seconds=secs + 1)).timestamp()
            turn = self.turns(sent, machine[pid])[n]
            return self.names(turn), [l for l in turn.splitlines()[1:] if l.startswith("[automated]")]
        return at, asks

    def judged(self, ana, *answers, after=0.0):
        """The judge's program: `answers` in turn, each an answer and the ranges of lines, then "unsure". What it was given, each time."""
        asked, left = [], list(answers); del ana.team.judging.judge   # test_visits' own stand-in: here it's the real one
        async def ask(text, brain, model, timeout):
            asked.append(text); answer, *ranges = left.pop(0) if left else ("unsure",)
            await asyncio.sleep(after)
            return json.dumps({"why": "x", "answer": answer, "there": ranges if answer == "part" else []})
        p = mock.patch.object(judge, "ask", ask); p.start(); self.addCleanup(p.stop)
        return asked

    async def again(self, ana, person):
        """They've told their Lotus something about the stretch it couldn't settle: it's judged again, and vouched for."""
        j = ana.team.judging; j.put(next(d for d in j.doubts if d.person == person and d.state == "open")); await until(lambda: person in ana.team.notebook.vouched)

    def said(self, es): return [presence.words(e) for e in es]

    async def back(self, ana): await until(lambda: ana.mute_level() is None); await asyncio.sleep(0.05)

    # Off the record ---------------------------------------------------------------------------------------------------

    @clock.afternoon
    def test_what_is_said_off_the_record_reaches_nobody(self):
        """Not the record, a view, the judge, a catch-up or a model handed the day; not even what they say in the same breath."""
        self.people(("Ana", "ana"), ("Sara", "ben"), ("Sara", "cy"))
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; ears = self.ears(ana); at, asks = self.day(ears, sent, played); asked = self.judged(ana, ("unsure",), ("unsure",), ("there",))   # for cy, for Ben, and for him again
            for t, p in ((0, "ben"), (1, "cy")): await at(t, p, "Morning.")
            await self.linked(ana, "Ben"); await self.linked(ana, "Cy")
            await at(10, "ana", "We launch on Tuesday.")
            for start in (20, 1000):   # once while Ben is heard close by, and once in a long silence of his
                await at(start, "cy", f"Lotus, off the record. It's {SECRET}."); self.assertEqual(ana.mute_level(), "recording")
                for i, (p, t) in enumerate((("ana", f"Who gets {SECRET}?"), ("ben", f"Me, {SECRET}. Bye, I'm off."), ("cy", f"I never said {SECRET}."), ("dee", f"Nor did I, {SECRET}."))):
                    await at(start + 5 + i, p, t)
                await at(start + 40, "ana", "Lotus, you can come back."); await self.back(ana)
                for i, t in enumerate(("The price is forty.", "The hall is booked.", "The band said yes.")): await at(start + 50 + i, "ana", t)
                got, notes = await asks(start + 60 if start == 20 else start + 900, "ben", f"Lotus, what's next, {start}?")
                self.assertEqual("The price is forty." in got, start == 20); self.assertEqual(bool(notes), start == 1000)
            await self.again(ana, "ben"); got, notes = await asks(1950, "ben", "Lotus, and now?")          # what's settled late, as earlier
            self.assertIn("earlier", notes[1]); self.assertIn("The band said yes.", got)
            await asks(1960, "cy", "Lotus, and me?")
            with mock.patch.object(listener, "BRAIN", "codex"): same.test_visits.MACHINE.set("ana"); self.own_logs(ana); ana.session.catch_up(False, "", restarted=True)
            self.assertIn("We launch on Tuesday.", ana.session.handover[0]); self.assertGreaterEqual(len(asked), 3)
            book = ana.team.notebook; self.assertIn("Lotus, off the record.", self.said(presence.view(book, "cy")))   # asking for it was on the record
            for what, got in {"judge": asked, "handed over": ana.session.handover, "models": sent, "record": book.entries, "recent": list(ana.recent), "seen": [ana.seen, ana.pending],
                              "views": [presence.view(book, p) for p in ("ana", "ben", "cy", "dee")]}.items(): self.assertNotIn(SECRET, str(got), what)
            for d, _, fs in os.walk(self.tmp):
                for x in fs:
                    with open(os.path.join(d, x), "rb") as h: self.assertNotIn(SECRET.encode(), h.read(), x)
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_going_off_the_record_and_back_is_no_sign_that_anyone_left_or_stayed(self):
        """The same lines, with and without a spell off the record among them, give each person the same."""
        lines = [(0, "ben", "Morning."), (1, "cy", "Morning."), (10, "ana", "One."), None, (100, "ana", "Two."), (110, "cy", "Right."), (280, "ben", "Three."), None,
                 (290, "ana", "Four."), (700, "ben", "Five."), (710, "ana", "Six.")]
        off = (("ben", "I'm still here."), ("cy", "Bye, I'm off."), ("ana", "Where's Ben gone?"))
        views = []
        for spells in (True, False):
            self.people(("Ana", "ana"), ("Ben", "ben"), ("Cy", "cy"))
            async def f(rooms, say, played, sent):
                ana = rooms["Ana"]; at, _ = self.day(self.ears(ana), sent, played); now = 0
                for x in lines:
                    if x: now = x[0]; await at(*x); continue
                    if spells: await at(now + 1, "ana", "Lotus, off the record.")
                    else: await at(now + 1, "ana", "Lotus, hello.")
                    for i, (p, t) in enumerate(off):
                        if spells: await at(now + 2 + i, p, t)
                    await at(now + 6, "ana", "Lotus, you can come back."); await self.back(ana)
                book = ana.team.notebook; mine = lambda es: [t for t in self.said(es) if "Lotus" not in t and "answer" not in t]
                views.append({p: (mine(presence.view(book, p)), [(s.sure, s.bye) for s in presence.stretches(book, p)]) for p in ("ben", "cy")})
            self.run_rooms(f, up=("Ana", "Ben", "Cy"))
        self.assertEqual(*views)
        self.assertEqual(views[0]["ben"][0], ["Morning.", "Morning.", "One.", "Two.", "Right.", "Three.", "Five."])   # "I'm still here" isn't kept, so it shows nothing
        self.assertEqual(views[0]["cy"][0], ["Morning.", "One.", "Two.", "Right."])                                    # nor does a goodbye

    def test_what_was_said_before_it_still_reaches_lotus_though_the_gate_was_slow(self):
        self.people(("Ana", "ana"), ("Ben", "ben"))
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; at, asks = self.day(self.ears(ana), sent, played); real, held = ana.screen, asyncio.Event()
            async def screen(ln, **kw):
                if "forty" in ln["text"]: await held.wait()
                return await real(ln, **kw)
            ana.screen = screen
            await at(0, "ben", "Morning."); await at(1, "ana", "The price is forty."); await at(2, "ben", "Lotus, off the record."); held.set(); await asyncio.sleep(0.05)
            await at(10, "ana", "Lotus, what did I just say?"); await until(lambda: self.turns(sent, "Ana"))
            self.assertIn("The price is forty.", "\n".join(self.turns(sent, "Ana")))
        self.run_rooms(f, up=("Ana", "Ben"))

    # Two people with one name -------------------------------------------------------------------------------------------

    def test_one_saras_goodbye_isnt_the_others(self):
        """Both friends are called Sara. One leaves, and what's said then is only the other's, whichever it is and however it's known."""
        for leaves, stays in (("ben", "cy"), ("cy", "ben")):
            for how in ("the pattern", "a model", "her phone"):
                self.people(("Ana", "ana"), ("Sara", "ben"), ("Sara", "cy"))
                bye = {"the pattern": "Bye, I'm off.", "a model": "Right, duty calls.", "her phone": "Hm."}[how]
                async def leaving(client, earlier, latest): return 0.9 if latest["pid"] == leaves and latest["text"] == bye else 0.2
                async def f(rooms, say, played, sent):
                    ana = rooms["Ana"]; at, asks = self.day(self.ears(ana), sent, played); asked = self.judged(ana, ("left",)); ana.gate_on = how == "a model"
                    label = {p: n for n, p in listener.people()}; self.assertEqual(sorted(label.values()), ["Ana", "Sara 1", "Sara 2"])
                    for i, p in enumerate((leaves, stays)): await at(i, p, "Morning.")
                    await self.linked(ana, "Ben"); await self.linked(ana, "Cy")
                    await at(10, "ana", "We launch on Tuesday."); await at(20, stays, bye if how == "a model" else "Right."); await at(21, leaves, bye)
                    if how == "her phone":
                        await ana.team.on_wire({"type": "jam_in", "person": stays, "name": "Sara", "teammates": True}); await ana.team.on_wire({"type": "jam_out", "person": leaves, "why": "left"})
                        for e in ana.team.notebook.entries:
                            if e["kind"] in (presence.CAME, presence.LEFT): e["at"] = ana.team.notebook.entries[-3]["at"]
                    for i, t in enumerate(("We're giving Sara the corner desk.", "Don't tell her.", "Not before Friday.")): await at(30 + i, "ana", t)
                    here, notes = await asks(60, stays, "Lotus, what did she say?"); self.assertEqual(notes, [])
                    out, notes = await asks(90, leaves, "Lotus, what did I miss?")
                    self.assertIn("Not before Friday.", here); self.assertFalse({"We're giving Sara the corner desk.", "Don't tell her.", "Not before Friday."} & set(out), (how, out))
                    self.assertIn("We launch on Tuesday.", out); self.assertIn("Sara was out", notes[0])
                    q, = asked; lines = q.splitlines()                                          # one call, for the one who left, who is told apart from the other
                    self.assertEqual(lines[0], f"The person: {label[leaves]}"); self.assertTrue(lines[1].startswith(f"Not the same person: {label[stays]}."), lines[1])
                    self.assertEqual([l for l in lines if l.endswith(f"{label[leaves]}: {bye}")] != [], True); self.assertNotIn(" Sara: ", q)
                    if how == "her phone": self.assertIn(f"[automated] {label[leaves]}'s phone left this room.", q)
                with self.subTest(leaves=leaves, how=how), mock.patch.object(gate, "leaving", leaving): self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_one_sara_never_gets_what_only_the_other_was_there_for(self):
        self.people(("Ana", "ana"), ("Sara", "ben"), ("Sara", "cy"))
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; at, asks = self.day(self.ears(ana), sent, played); self.judged(ana)
            await at(0, "ben", "Morning."); await self.linked(ana, "Ben"); await at(10, "ana", "For ben alone."); await asks(20, "ben", "Lotus, what's first?")
            await at(2000, "cy", "Hello."); await self.linked(ana, "Cy"); await at(2010, "ana", "For cy alone."); got, _ = await asks(2020, "cy", "Lotus, what's first for me?")
            self.assertEqual(set(got), {"Hello.", "For cy alone.", "Lotus, what's first for me?"})
            got, _ = await asks(4000, "ben", "Lotus, and now?"); self.assertEqual({t for t in got if not t.startswith("Sara, that's")}, {"Lotus, and now?"})
            self.assertEqual(set(ana.team.notebook.sent), {"ben", "cy"})
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_the_judge_reads_one_name_for_each_person_though_names_changed_meanwhile(self):
        """In the morning Ben was the only Sara. By the time it's judged there are two."""
        self.people(("Ana", "ana"), ("Sara", "ben"), ("Theo", "cy"))
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; ears = self.ears(ana); at, asks = self.day(ears, sent, played); asked = self.judged(ana)
            await at(0, "ben", "I'm ben."); await self.linked(ana, "Ben"); await at(1, "cy", "I'm cy.")
            for i in range(3): await at(10 + i, "cy", f"Point {i}.")
            for p in self.files.values(): same.save(p, [("Ana", "ana"), ("Sara", "ben"), ("Sara", "cy")])
            ears.synced(); self.called.update(cy="Sara"); await asks(900, "ben", "Lotus, what now?")
            q, = asked; self.assertEqual(q.splitlines()[0], "The person: Sara 1")
            for l in ("Sara 1: I'm ben.", "Sara 2: I'm cy.", "Sara 2: Point 1.", "Sara 1: Lotus, what now?"): self.assertIn(l, q)
            self.assertNotIn("Theo", q); self.assertNotIn(" Sara: ", q)
        self.run_rooms(f, up=("Ana", "Ben"))

    # Names on the visitor's machine -------------------------------------------------------------------------------------

    def test_a_visitor_reads_their_own_names_in_the_view_the_notes_and_the_catch_up(self):
        """Cy is "Sara 2" in Ana's room and "Sara" on her own machine, where "Sara 2" is Ben."""
        self.people(("Ana", "ana"), ("Sara", "ben"), ("Sara", "cy"))
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; at, asks = self.day(self.ears(ana), sent, played); self.judged(ana, ("unsure",), ("there",))
            await at(0, "cy", "Hi, all."); await self.linked(ana, "Cy"); await at(5, "ben", "I'm ben."); await at(10, "cy", "I'm cy.")
            for i in range(3): await at(20 + i, "ben", f"Point {i}.")
            got, notes = await asks(900, "cy", "Lotus, what do you think?")
            self.assertEqual(got, {"Hi, all.": "Sara", "I'm ben.": "Sara 2", "I'm cy.": "Sara", "Lotus, what do you think?": "Sara"})   # what she was there for, and the live line
            note, = notes; self.assertIn("isn't settled whether Sara was there", note); self.assertNotIn("Sara 2", note)                  # the note is about her
            await self.again(ana, "cy"); got, notes = await asks(920, "cy", "Lotus, and now?")
            self.assertIn("It's settled that Sara was there", notes[0]); self.assertNotIn("Sara 2", notes[0]); self.assertIn("From earlier", notes[1])
            self.assertEqual({got[f"Point {i}."] for i in range(3)}, {"Sara 2"})                                                          # the catch-up
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    # A model handed the day, and a Lotus that restarts ------------------------------------------------------------------

    def own_logs(self, *rooms):
        """Each machine's session keeps its files beside the lines that machine wrote (the harness has them all in one folder)."""
        for r in rooms: r.session.out, r.session.sidfile = os.path.join(r.logs, "listener-x.jsonl"), os.path.join(r.logs, "sid")

    @clock.afternoon
    def test_a_switch_of_model_gives_nobody_a_line_their_view_wouldnt(self):
        """Ana's own Lotus, on a new model, is handed her room's day. A friend's gets what it did before: that day never goes with a turn
        in someone else's room, and its place isn't the friend's."""
        self.people(("Ana", "ana"), ("Sara", "ben"), ("Sara", "cy"))
        async def f(rooms, say, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]; at, asks = self.day(self.ears(ana), sent, played); self.judged(ana); self.own_logs(ana, ben); wire = []
            send = ana.team.wire.send; ana.team.wire.send = lambda m: (wire.append(m), send(m))
            await at(0, "ana", "Before he came."); await at(10, "ben", "Morning."); await self.linked(ana, "Ben"); await at(20, "ana", "While he's here."); await at(30, "ben", "Bye, I'm off.")
            await at(40, "ana", "Once he's gone.")
            tv.MACHINE.set("ana")
            with mock.patch.object(listener, "BRAIN", "codex"):
                ana.session.catch_up(False, "", restarted=True); told = ana.session.handover[0]
                for t in ("Before he came.", "While he's here.", "Once he's gone.", "Sara 1: Morning."): self.assertIn(t, same.bare(told))
                got, _ = await asks(700, "ben", "Lotus, what did I miss?")
                self.assertEqual({t for t in got if "Sara, " not in t}, {"Morning.", "While he's here.", "Bye, I'm off.", "Lotus, what did I miss?"})
                await at(710, "ana", "Lotus, where were we?"); await until(lambda: any("where were we" in t for t in self.turns(sent, "Ana")))
                self.assertIn("Once he's gone.", self.turns(sent, "Ana")[-1]); self.assertIsNone(ana.session.handover)       # hers alone, once
            self.assertNotIn("Once he's gone.", json.dumps(wire)); self.assertNotIn("Before he came.", json.dumps(wire))
            tv.MACHINE.set("ben")
            with mock.patch.object(listener, "BRAIN", "codex"): ben.session.catch_up(False, "", restarted=True)                 # and his own Lotus, switched at home
            told = ben.session.handover[0]; self.assertIn("While he's here.", told)                                              # what his Lotus was sent there, and no more
            for t in ("Before he came.", "Once he's gone.", "where were we"): self.assertNotIn(t, told)
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_request_sent_again_carries_no_more_than_the_view_and_that_lotuss_own_words(self):
        """His Lotus restarts with two requests unanswered, in a voice nobody named. Meanwhile he has gone, and they talk on."""
        self.people(("Ana", "ana"), ("Sara", "ben"), ("Sara", "cy"))
        async def f(rooms, say, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]; ears = self.ears(ana); at, asks = self.day(ears, sent, played); self.judged(ana)
            await at(0, "ben", "Morning."); await self.linked(ana, "Ben"); await at(5, "ana", "We launch on Tuesday."); await asks(10, "ben", "Lotus, what's first?")
            self.assertIn("that's answer", "".join(e["text"] for e in ana.team.notebook.entries if e["by"] == "ben"))
            async def hang(t): ben.session.sent_log.append(("Ben", t)); ben.session.to.send({"t": "note", "text": "started a worker: send the invoice"})
            real, ben.session.ask = ben.session.ask, hang; n = len(self.turns(sent, "Ben"))
            async def unnamed(secs, text):
                ana.voice_at = time.time() - 1
                await ana.on_line({"t": (ears.lis.t0 + datetime.timedelta(seconds=secs)).isoformat(timespec="seconds"), "conv": "c1", "who": None, "pid": None, "text": text, "dur": 2.0})
            await unnamed(10, "Lotus, send the invoice.")
            await until(lambda: len(self.turns(sent, "Ben")) > n and any("send the invoice" in e["text"] for e in ana.team.notebook.entries if e["by"] == "ben"))
            await unnamed(20, "Lotus, to Globex."); await asyncio.sleep(0.1)
            for i, t in enumerate(("He's gone.", "It's the corner desk.")): await at(50 + i, "cy", t)
            ben.session.ask, ben.session.idle_turn, ben.session.to = real, True, None; ben.team.queue, n = [], len(self.turns(sent, "Ben"))   # a new process
            await ben.team.wire.ws.close(); await until(lambda: any("don't do that again" in t for t in self.turns(sent, "Ben")[n:]))
            again = next(t for t in self.turns(sent, "Ben") if "don't do that again" in t); got = self.names(again)
            self.assertIn("Lotus, send the invoice.", got); self.assertIn("Lotus, to Globex.", got)          # both requests
            self.assertIn("[Sara's Lotus] started a worker: send the invoice", again)                                     # what it began, by its own name for him
            for t in ("He's gone.", "It's the corner desk.", "We launch on Tuesday.", "that's answer"): self.assertNotIn(t, again)    # not what he missed, what it had had, or its words from before
            view = [e["text"].replace("Sara 1", "Sara") for e in presence.view(ana.team.notebook, "ben")]
            self.assertEqual({t for t in got if not any(t in x for x in view)}, {"Lotus, send the invoice.", "Lotus, to Globex."})   # only the requests are beyond his view
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_a_lotus_isnt_told_of_a_request_its_person_missed_and_nobody_hears_a_number(self):
        self.people(("Ana", "ana"), ("Sara", "ben"), ("Sara", "cy"))
        async def f(rooms, say, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]; at, asks = self.day(self.ears(ana), sent, played); self.judged(ana, after=0.5)
            async def hang(t): ben.session.sent_log.append(("Ben", t))
            ben.session.ask = hang                                                             # his Lotus is on it all along
            for t, p in ((0, "ben"), (1, "cy")): await at(t, p, "Morning.")
            await self.linked(ana, "Ben"); await self.linked(ana, "Cy")
            head = lambda: self.turns(sent, "Cy")[-1].splitlines()[0]
            async def turn(secs, text): n = len(self.turns(sent, "Cy")); await at(secs, "cy", text); await until(lambda: len(self.turns(sent, "Cy")) > n)
            await at(2, "cy", "Bye, I'm off."); await at(3, "ben", "Lotus, what did she cost us?"); await turn(100, "Lotus, I'm back.")
            self.assertNotIn("asked something", head()); self.assertNotIn("cost us", "".join(self.turns(sent, "Cy")))
            await at(110, "ben", "Lotus, and the hall?"); await turn(120, "Lotus, what's next?"); self.assertIn("Sara 2 asked something, and their own Lotus is on it.", head())
            for i in range(3): await at(200 + i, "ana", f"Point {i}.")
            with mock.patch.object(visits, "JUDGE_SAY_S", 0.1): await turn(900, "Lotus, what do you think?"); await until(lambda: any("One moment" in p for p in played["Ana"]))
            self.assertIn("One moment, Sara.", played["Ana"]); self.assertNotRegex(" ".join(played["Ana"]), r"Sara \d")
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    # Older machines -----------------------------------------------------------------------------------------------------

    def test_an_older_visitor_gets_the_view_and_an_older_room_is_still_answered(self):
        self.people(("Ana", "ana"), ("Ana", "ben"), ("Cy", "cy"))
        async def f(rooms, say, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]; at, asks = self.day(self.ears(ana), sent, played); self.judged(ana, ("left",)); wire = []
            send = ana.team.wire.send
            def old(m):   # what a machine from before names crossed a link reads of it
                if m.get("type") == "link": m = {**m, "body": {k: x for k, x in m["body"].items() if k not in ("names", "head")}}; wire.append(m["body"])
                send(m)
            ana.team.wire.send = old
            await at(0, "ana", "Before he came."); await at(1, "ben", "Morning."); await self.linked(ana, "Ben"); await at(2, "ana", "Here."); await at(3, "ben", "Bye, I'm off.")
            for i in range(3): await at(10 + i, "cy", f"Secret {i}.")
            got, _ = await asks(200, "ben", "Lotus, what's on?")
            text = next(b["text"] for b in wire if b["t"] == "turn")
            self.assertEqual(self.names(text), {"Morning.": "Ana 2", "Here.": "Ana", "Bye, I'm off.": "Ana 2", "Lotus, what's on?": "Ana 2"}); self.assertEqual(got, self.names(text))
            self.assertIn("your owner, Ana 2 in these lines", text); self.assertIn("Ana 2 was out", text)                   # and who a note is about, by the same names
            await until(lambda: played["Ana"]); away = next(iter(ben.team.aways.values())); n = len(self.turns(sent, "Ben"))   # now an older room: text and ask alone
            await ben.team.away_body(away, {"t": "turn", "text": "[automated] In Ana's room, Ana 2 is talking to you.\n10:00:00 Ana: Hello.\n10:00:01 Ana 2: Lotus, hello?",
                                            "ask": {"text": "Lotus, hello?", "top": 0.7, "at": time.time() + 60}})
            await until(lambda: len(self.turns(sent, "Ben")) > n); self.assertIn("You answer your owner, Ana, whatever these lines call them", self.turns(sent, "Ben")[-1])
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))


class NewDay(unittest.TestCase):
    def test_a_request_that_may_be_sent_again_goes_into_the_new_day_and_nothing_else_does(self):
        room = types.SimpleNamespace(conv="c1", wake=False, event=lambda *a, **k: None, logs=tempfile.mkdtemp())
        team = visits.Team(room, "ana", "Ana", 0, "k"); team.open_day("one")
        v = team.links["ben"] = visits.Visit(team, "Ben", "ben")
        with mock.patch.object(listener, "people", lambda path=None: [("Ana", "ana"), ("Ben", "ben")]), mock.patch.object(listener, "guest_ids", lambda path=None: set()):
            team.note("23:59:00 Ben: Morning.", who="Ben", whose="ben"); ask = team.note("23:59:01 Unknown: Lotus, send it.")
            self.assertEqual(team.carry(v, [ask], False), ["23:59:00 Ben: Morning.", "23:59:01 Unknown: Lotus, send it."]); v.out = 1
            team.open_day("two"); self.assertEqual(team.notebook.unsent("ben")[0], [])            # it has had it...
            team.note("04:00:05 Ana: He's out."); v.out = 0
            self.assertEqual(team.carry(v, [], True), ["23:59:01 Unknown: Lotus, send it."])                            # ...until the link drops


class Names(unittest.TestCase):
    def test_a_name_is_no_goodbye_and_no_call_to_lotus(self):
        line = lambda who, text: {"kind": presence.LINE, "text": f"10:00:00 {who}: {text}"}
        self.assertFalse(presence.goodbye(line("Bye Lin", "We launch on Tuesday."))); self.assertTrue(presence.goodbye(line("Lin", "Bye, all.")))
        self.assertFalse(presence.request(line("Lotus Chen", "What's the time?"))); self.assertTrue(presence.request(line("Chen", "Lotus, what's the time?")))

    def test_the_judge_is_asked_as_before_when_nobody_shares_a_name(self):
        a = judge.question("Theo", [(1, "10:00:00 Maya: hi")], [], []); self.assertEqual(a, judge.question("Theo", [(1, "10:00:00 Maya: hi")], [], [], []))
        self.assertTrue(a.startswith("The person: Theo\n\nJust before the stretch:")); self.assertNotIn("Not the same person", a)
        b = judge.question("Sara 2", [(1, "10:00:00 Maya: hi")], [], [], ["Sara 1"]); self.assertEqual(b.splitlines()[1].split(".")[0], "Not the same person: Sara 1")


if __name__ == "__main__":
    unittest.main()
