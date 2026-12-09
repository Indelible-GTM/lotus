"""The device's owner reads the room through the same view as anyone (presence.py): when Ana isn't there, Ana's Lotus doesn't learn
what was said at Ana's board. Rooms end to end on localhost, with test_visits.py's harness; and a machine that isn't paired,
where nothing changes.

    .venv/bin/python -m unittest discover -s tests -p test_owner_view.py
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import clock
import asyncio, collections, datetime, json, os, re, sys, tempfile, time, unittest
from unittest import mock

import test_presence as tp   # puts the repo and relay/ on sys.path
import claude_worker, judge, listen, listener, presence, store, test_judge, visits
from test_presence import until
from test_speed import FakeSession, room as bare_room


sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cloud"))
try: import backup
except ImportError: backup = None   # cloud/ isn't in the public repo


class Owner(unittest.TestCase):
    """Ana's room. `own`: the room's lines her own Lotus has been sent, in order."""
    setUp, tearDown, turns, linked = (getattr(tp.Rooms, n) for n in ("setUp", "tearDown", "turns", "linked"))
    hear, ask = tp.Rooms.hear, tp.Rooms.ask

    def run_rooms(self, f, **kw):
        async def hers(rooms, *a): rooms["Ana"].logs = self.tmp; await f(rooms, *a)   # beside her event log
        tp.Rooms.run_rooms(self, hers, **kw)

    async def then(self, r, mins, text, **kw):
        """An unnamed line `mins` into the day, right after Lotus spoke: the gate wakes it for anything."""
        t = datetime.datetime.fromtimestamp(time.time() - 4 * 3600 + mins * 60); r.voice_at, r.gate_at = time.time() - 1, time.time()
        await r.on_line({"t": t.isoformat(timespec="seconds"), "who": None, "text": text, "conv": "c1", "top": 0.1, **kw})

    def own(self, sent): return [f"{who}: {said}" for t in self.turns(sent, "Ana") for _, who, said in visits.lines_of(t)]
    async def settle(self): await asyncio.sleep(0.25)

    def test_the_owner_away_learns_nothing_by_any_turn(self):
        async def f(rooms, say, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]
            await self.hear(ana, 0, "Ben", "I'm interviewing at Acme, don't tell Ana."); await self.linked(ana, "Ben")
            self.assertEqual(await self.ask(ana, sent, "Ben", 1, "Lotus, what did their email say?"), ["Ben: I'm interviewing at Acme, don't tell Ana.", "Ben: Lotus, what did their email say?"])
            await until(lambda: played["Ana"])                                                     # he's answered, through her board
            s = ben.session; s.to = next(iter(ben.team.aways.values())); s.task_started("w1", "draft Ben's resignation letter"); s.to = None
            await until(lambda: any("resignation" in e["text"] for e in ana.team.notebook.entries))
            await self.hear(ana, 2, "Cy", "I booked the Acme bar for her party."); await ana.on_end(); await self.settle()
            self.assertEqual(self.turns(sent, "Ana"), [])                                          # not even that a conversation was over
            await self.hear(ana, 60, "Ana", "Lotus, what's new?", conv="c2"); await until(lambda: self.turns(sent, "Ana"))
            self.assertEqual(self.own(sent), ["Ana: Lotus, what's new?"])
            for w in ("Acme", "resignation", "party", "Ben, that's"): self.assertNotIn(w, "\n".join(self.turns(sent, "Ana")))
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_she_gets_what_she_was_there_for_at_once_and_not_what_followed(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.hear(ana, 0, "Ana", "Let's talk price."); await self.hear(ana, 1, "Ben", "I'd go with forty dollars."); t0 = time.time()
            await self.hear(ana, 4, "Ana", "Lotus, what do you think of that?"); await until(lambda: self.turns(sent, "Ana"))
            self.assertEqual(self.own(sent), ["Ana: Let's talk price.", "Ben: I'd go with forty dollars.", "Ana: Lotus, what do you think of that?"])
            self.assertLess(time.time() - t0, 1)
            await self.hear(ana, 5, "Ana", "I'm off, see you both tomorrow."); await self.hear(ana, 6, "Ben", "Is she gone? Her surprise party is Friday.")
            await self.hear(ana, 7, "Cy", "I booked the bar."); await ana.on_end(); await until(lambda: any("is over" in t for t in self.turns(sent, "Ana")))
            self.assertIn("Ana: I'm off, see you both tomorrow.", self.own(sent)); self.assertNotIn("party", "\n".join(self.turns(sent, "Ana")))
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_a_line_to_lotus_by_name_reaches_her_lotus_alone(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            for who in ({"who": None, "guest": "Guest 1"}, {"who": None}):
                n = len(self.turns(sent, "Ana"))
                await self.hear(ana, 0, None, "Between us, the biopsy came back positive."); await self.hear(ana, 1, None, "Lotus, where's the nearest pharmacy?", **{k: v for k, v in who.items() if k != "who"})
                await until(lambda: len(self.turns(sent, "Ana")) > n); ana.gate_at = ana.spoke_at = time.time()      # it has just answered: the gate wakes it for anything
                self.assertEqual(visits.lines_of(self.turns(sent, "Ana")[-1])[-1][2], "Lotus, where's the nearest pharmacy?")
                await self.then(ana, 1.2, "I can't tell the children yet."); await self.settle()
            self.assertFalse(any("biopsy" in t or "children" in t for t in self.turns(sent, "Ana")))
        self.run_rooms(f, up=("Ana",))

    def test_her_own_follow_up_the_voiceprint_missed_is_answered(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.hear(ana, 0, "Ana", "Lotus, what's on today?"); await until(lambda: played["Ana"]); await self.settle()
            await self.then(ana, 0.5, "And tomorrow?")
            await until(lambda: "Unknown: And tomorrow?" in self.own(sent))
        self.run_rooms(f, up=("Ana",))

    def test_after_her_goodbye_an_unnamed_line_isnt_hers_going_on(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            for bye in ("Thanks Lotus, I'm off.", "Bye, all."):                                          # said to Lotus, or not
                await self.hear(ana, 0, "Ana", "Lotus, what's on today?"); await self.settle(); n = len(self.turns(sent, "Ana"))
                async def wakes(ln, **kw): return None if "Bye, all" not in ln["text"] else {}
                with mock.patch.object(ana, "screen", wakes):
                    await self.hear(ana, 0.1, "Ana", bye); await self.settle(); await self.then(ana, 0.3, "Is she gone?"); await self.settle()
            self.assertNotIn("Is she gone?", "\n".join(self.turns(sent, "Ana")))
        self.run_rooms(f, up=("Ana",))

    def test_her_request_in_two_breaths_the_second_unnamed_goes_whole(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; ana.gate_at = 0.0; ana.session.idle_turn = False                                # Lotus is busy: it hasn't spoken since
            await self.hear(ana, 0, "Ana", "Lotus, quick one.")
            async def wakes(ln, **kw): pass
            with mock.patch.object(ana, "screen", wakes): await self.hear(ana, 0.1, None, "How many sign-ups since this morning?")
            ana.session.idle_turn = True; await ana.flush(); await until(lambda: self.turns(sent, "Ana"))
            self.assertEqual(self.own(sent), ["Ana: Lotus, quick one.", "Unknown: How many sign-ups since this morning?"])
        self.run_rooms(f, up=("Ana",))

    def test_her_first_words_of_a_new_day_reach_it(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; await self.hear(ana, 0, "Ben", "I'm interviewing at Acme.")
            async def open_day(): ana.day = listener.day(); ana.team.open_day(ana.day)
            ana.team.notebook.day, ana.open_day, ana.day = "yesterday", open_day, None                           # past 4 am: the next flush opens the day
            await self.hear(ana, 200, "Ana", "Lotus, what's on today?", conv="c2"); await until(lambda: self.turns(sent, "Ana"))
            self.assertEqual(self.own(sent), ["Ana: Lotus, what's on today?"])
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_a_conversation_past_4_am_still_ends_for_someone_in_its_first_part(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; await self.hear(ana, 0, "Ana", "Still going."); ana.team.notebook.day = "yesterday"; ana.team.open_day(listener.day())
            await self.hear(ana, 1, "Ben", "I'm off home."); await ana.on_end(); await until(lambda: any("is over" in t for t in self.turns(sent, "Ana")))
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_alone_on_her_phone_every_line_is_hers_though_none_is_named(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; ana.conv = None; phone = {"device": "Ana's phone", "device_kind": "phone"}
            async def alone(ln, solo=False, waking=False): return None if solo or waking else {}
            with mock.patch.object(ana, "screen", alone):
                await self.hear(ana, 0, None, "Okay, so.", **phone); await self.hear(ana, 1, None, "What's on my calendar?", **phone)
                await until(lambda: "Unknown: What's on my calendar?" in self.own(sent))
            self.assertIn("Unknown: Okay, so.", self.own(sent))
        self.run_rooms(f, up=("Ana",))

    def test_after_her_goodbye_a_short_word_on_her_phone_isnt_hers(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; phone = {"device": "Ana's phone", "device_kind": "phone"}
            await self.hear(ana, 0, "Ana", "I'm off, see you tomorrow.", **phone)
            await self.hear(ana, 1, None, "Biopsy's bad.", **phone); await self.hear(ana, 2, None, "Poor Ana.", **phone)
            def hers(): return [e["text"].split(": ", 1)[1] for e in presence.view(ana.team.notebook, ana.team.me)]
            self.assertEqual(hers(), ["I'm off, see you tomorrow."])
            await self.hear(ana, 3, "Ana", "I'm back.", **phone); await self.hear(ana, 3.1, None, "Right.", **phone)   # named again: hers as before
            self.assertEqual(hers()[-2:], ["I'm back.", "Right."])
        self.run_rooms(f, up=("Ana",))

    def test_a_room_with_no_voiceprint_of_hers_yet_is_hers(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            with mock.patch.object(listener, "people", lambda path=None: []):
                await self.hear(ana, 0, None, "We launch on Tuesday."); await self.hear(ana, 1, None, "Lotus, when do we launch?"); await until(lambda: self.turns(sent, "Ana"))
            self.assertEqual(self.own(sent), ["Unknown: We launch on Tuesday.", "Unknown: Lotus, when do we launch?"])
        self.run_rooms(f, up=("Ana",))

    def test_nor_does_it_matter_that_her_voice_is_told_apart_as_a_guests(self):
        """What a new user's always is: what she says between two questions to Lotus is hers, and kept."""
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            with mock.patch.object(listener, "people", lambda path=None: []):
                await self.hear(ana, 0, None, "Lotus, hello.", guest="Guest 1"); await self.hear(ana, 1, None, "We launch on Tuesday.", guest="Guest 1")
                await self.hear(ana, 2, None, "Lotus, when do we launch?", guest="Guest 1"); await until(lambda: "when do we launch" in str(self.own(sent)))
            self.assertIn("We launch on Tuesday.", str(self.own(sent)))
        self.run_rooms(f, up=("Ana",))

    def test_off_the_record_hands_her_nothing_from_before_she_came(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.hear(ana, 0, "Ben", "I'm interviewing at Acme."); await self.hear(ana, 1, None, "Lotus, off the record.", guest="Guest 1")
            await until(lambda: any("stopped recording" in p for p in played["Ana"]))
            await self.hear(ana, 30, "Ana", "Lotus, what's first?"); await until(lambda: self.turns(sent, "Ana"))
            self.assertEqual(self.own(sent), ["Ana: Lotus, what's first?"]); self.assertIn("You were muted", self.turns(sent, "Ana")[0])
        self.run_rooms(f, up=("Ana", "Ben"))

    def judged(self, ana, **answers):
        asked = []
        async def judge_(name, stretch, before, after):
            asked.append((name, bool(after))); a = answers.get(name, "unsure")
            return judge.Verdict(a, ((stretch[0][0], stretch[-1][0]),) if a == "there" else ())
        ana.team.judging.judge = judge_; return asked

    def test_her_long_silence_is_judged_and_so_is_the_end_before_the_wrap_up(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judged(ana, Ana="there")
            await self.hear(ana, 0, "Ana", "I'll just listen."); talk = ["Ben: One.", "Cy: Two.", "Ben: Three."]
            async def talks(at):
                for i, t in enumerate(talk): await self.hear(ana, at + i, *t.split(": "))
            await talks(1); await self.hear(ana, 11, "Ana", "Lotus, what do you think?"); await until(lambda: self.turns(sent, "Ana"))
            self.assertEqual(self.own(sent), ["Ana: I'll just listen.", *talk, "Ana: Lotus, what do you think?"])
            await talks(12); await ana.on_end(); await until(lambda: any("is over" in t for t in self.turns(sent, "Ana")))
            last = next(t for t in self.turns(sent, "Ana") if "is over" in t)
            self.assertEqual([f"{w}: {s}" for _, w, s in visits.lines_of(last)][-3:], talk); self.assertIn("is over", last.splitlines()[-1])
            self.assertEqual([a for a in asked if a[0] == "Ana"], [("Ana", True), ("Ana", False)])
        self.run_rooms(f, up=("Ana",))

    def test_while_her_silence_is_judged_she_hears_one_moment(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; asked = self.judged(ana, Ana="there"); quick = ana.team.judging.judge
            async def slow(*a): await asyncio.sleep(1.5); return await quick(*a)
            ana.team.judging.judge = slow
            await self.hear(ana, 0, "Ana", "I'll just listen.")
            for m, who, text in ((1, "Ben", "One."), (4, "Cy", "Two."), (9, "Ben", "Three.")): await self.hear(ana, m, who, text)
            await self.hear(ana, 11, "Ana", "Lotus, what was two?"); await until(lambda: self.turns(sent, "Ana"))
            self.assertIn("One moment.", played["Ana"]); self.assertIn("Ben: Three.", self.own(sent)); self.assertTrue(asked)
        with mock.patch.object(visits, "JUDGE_SAY_S", 0.2): self.run_rooms(f, up=("Ana",))

    def test_the_record_is_in_memory_only_and_old_ones_are_deleted(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; old = os.path.join(self.tmp, "notebook-20261201.jsonl")
            with open(old, "w") as f_: f_.write("{}\n")
            ana.team.notebook = None; ana.team.open_day(listener.day()); self.assertFalse(os.path.exists(old))
            await self.hear(ana, 0, "Ben", "I'm interviewing at Acme.")
            self.assertEqual([p for p in os.listdir(self.tmp) if "notebook" in p], [])
        self.run_rooms(f, up=("Ana", "Ben"))


class HandedOver(Owner):
    """Ana's Lotus on another model, or in a new session: it's handed the day from her disk (Session.catch_up), so what she was there for."""
    for _n in [n for n in dir(Owner) if n.startswith("test_")]: locals()[_n] = None

    @clock.afternoon
    def test_only_what_she_was_there_for(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; ana.session.sidfile = os.path.join(self.tmp, "sid")
            await self.hear(ana, 0, "Ben", "Before she came."); await self.hear(ana, 10, "Ana", "Morning."); await self.hear(ana, 11, "Ben", "We launch on Tuesday.")
            await self.hear(ana, 12, "Ana", "Lotus, what's first?"); await until(lambda: played["Ana"])
            await self.hear(ana, 13, "Ana", "Bye, I'm off."); await self.hear(ana, 14, "Ben", "Is she gone? Her party is Friday."); await self.hear(ana, 15, "Cy", "I booked the bar.")
            await self.hear(ana, 60, "Ana", "I'm back.", conv="c2"); await self.settle(); s = ana.session
            for brain, restarted in (("codex", True), (listener.BRAIN, False)):              # switched; and its session lost, with no restart
                with mock.patch.object(listener, "BRAIN", brain): s.handover = None; s.catch_up(False, "\n".join(ana.team.next_lines()), restarted=restarted)
                told = s.handover[0]
                for t in ("Morning.", "We launch on Tuesday.", "Lotus, what's first?", "Lotus: Ana, that's answer", "Bye, I'm off."): self.assertIn(t, told)
                for t in ("Before she came.", "party", "booked"): self.assertNotIn(t, told)
                self.assertNotIn("I'm back.", told)                                          # it comes with the next turn anyway
        self.run_rooms(f, up=("Ana",))


class Written(Owner):
    """What lands on the disk of Ana's machine, through the real ears (listen.Listener.line) and the real gate path."""
    for _n in [n for n in dir(Owner) if n.startswith("test_")]: locals()[_n] = None   # Owner's own tests run once

    def setUp(self):
        super().setUp()
        self.home = os.path.join(tempfile.mkdtemp(), "lotus"); os.makedirs(self.home); os.symlink(self.tmp, os.path.join(self.home, "logs"))
        self.others = []   # other people's sessions: what they print is on their own machines' consoles, though this is one process
        def console(*a, **k):
            f = sys._getframe(1)
            while f:
                if any(f.f_locals.get("self") is s for s in self.others): return
                f = f.f_back
            with open(os.path.join(self.tmp, "lotus.log"), "a") as out: out.write(" ".join(map(str, a)) + "\n")
        async def score(client, earlier, latest, working_on=()): return {"addressed": 0.9 if "Lotus" in latest["text"] else 0.05, "help": 0.0, "job": 0.0}
        for p in (mock.patch.object(listen, "HERE", self.home), mock.patch.object(store, "HERE", self.home), mock.patch.object(listener.gate, "score", score),
                  mock.patch.object(listen.speaker, "save_vector", lambda *a, **k: False), mock.patch.object(listen.improve, "keep", lambda r: False), mock.patch("builtins.print", console)):
            p.start(); self.patches.insert(0, p)   # stopped in the reverse order

    def ears(self, ana):
        """Ana's real ears and gate: `say(mins, who, text)` is heard `mins` into the day, and Room has had it when it returns."""
        del ana.screen; ana.gate_on, ana.jev = True, object()
        lis = object.__new__(listen.Listener); lis.room, lis.n, lis.last_end, lis.conv, lis.said = ana, 0, None, None, collections.deque(maxlen=6)
        async def say(mins, who, text, guest=None):
            lis.t0, lis.t_heard, ana.voice_at, ana.gate_at = datetime.datetime.fromtimestamp(time.time() - 4 * 3600 + mins * 60), time.time(), time.time() - 1, 0.0
            lis.guests = mock.Mock(assign=lambda *a, **k: guest, was=None, would=None, candidate=False, from_lines=(), new=None)
            ana.stamp({"end": time.time()}); before = len(asyncio.all_tasks())
            lis.line(0, {"id": {"top": 0.6, "emb": {"x": 1}, "pid": who and who.lower()}, "who": who, "text": text, "start": 0, "end": 16000}); await asyncio.sleep(0.1)
        async def over(): lis.last_end = None; await ana.on_end()
        return say, over, lis

    def disk(self):
        """Everything on the machine, by file."""
        out = {}
        for d, _, fs in os.walk(self.home, followlinks=True):
            for f in fs:
                if f.startswith("listener-") and "Ana" not in f: continue      # Ben's own machine: the harness keeps its log beside hers
                with open(os.path.join(d, f), errors="replace") as h: out[f] = h.read()
        return out

    def lines(self): return [(r["who"], r["text"]) for f, s in sorted(self.disk().items()) if f.startswith("lines-") for r in map(json.loads, s.splitlines())]

    def test_a_friend_alone_leaves_none_of_their_words_on_her_machine(self):
        async def f(rooms, say_, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]; say, over, lis = self.ears(ana)
            async def answer(text):
                await ben.session.say({"text": "The clinic moved your scan to Tuesday.", "last": True}); ben.session.task_started("w1", "email Doctor Rao about the biopsy")
                ben.session.idle_turn = True; ben.session.turn_over("s", tp.tv.types.SimpleNamespace(duration_ms=1, duration_api_ms=1), 0.0, {})
            ben.session.answer = answer; self.others.append(ben.session)
            await say(0, "Ben", "My divorce lawyer wants forty thousand."); await self.linked(ana, "Ben"); await say(1, None, "That's outrageous money.", guest="Guest 1")
            await say(2, "Ben", "Lotus, any news from the hospital?"); await until(lambda: any("scan" in p for p in played["Ana"])); await self.settle(); await over(); await self.settle()
            words = ("divorce", "forty thousand", "outrageous", "hospital", "clinic", "scan", "Rao", "biopsy")
            found = [(w, name) for name, s in self.disk().items() for w in words if w.lower() in s.lower()]
            self.assertEqual(found, []); self.assertEqual(self.lines(), []); self.assertIn("heard", self.disk())      # but that the room spoke
            self.assertEqual(self.turns(sent, "Ana"), [])
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_nor_does_judging_him_in_claudes_own_home_or_in_the_backup(self):
        """The real judge.py and a stand-in for the `claude` program, with its home on her machine: Ben is judged when he's heard again
        and at the end. Nothing of it stays."""
        out = tempfile.mkdtemp(); fake = os.path.join(out, "claude"); home = os.path.join(self.home, "claude-home"); os.makedirs(home)
        with open(fake, "w") as f: f.write(test_judge.FAKE.replace("#!PYTHON", "#!" + sys.executable))
        os.chmod(fake, 0o755)
        async def f(rooms, say_, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]; say, over, lis = self.ears(ana); self.others.append(ben.session); ana.team.judging.judge = judge.judge
            await say(0, "Ben", "My divorce lawyer called."); await self.linked(ana, "Ben")
            for i, t in enumerate(("He wants forty thousand.", "That's outrageous money.", "Ask the hospital first.")): await say(1 + i, "Cy", t)
            await say(20, "Ben", "Lotus, what do you think?"); await until(lambda: self.turns(sent, "Ben"))
            with open(os.path.join(out, "log")) as h: self.assertIn("outrageous", json.load(h)["stdin"])          # it was judged, by that program
            for i, t in enumerate(("Is Ben gone?", "The biopsy was positive.", "Don't tell him.")): await say(21 + i, "Cy", t)
            await over(); await until(lambda: not ana.team.judging.running); await self.settle()
            words = ("divorce", "forty", "outrageous", "hospital", "biopsy", "Is Ben gone", "tell him")
            self.assertEqual([(w, name) for name, s in self.disk().items() for w in words if w.lower() in s.lower()], []); self.assertEqual(os.listdir(home), [])
            if backup:
                sent_up = {rel: open(p).read() for rel, p in backup.local_files(self.home).items()}; self.assertIn("logs/listener-Ana.jsonl", sent_up)
                self.assertEqual([(w, r) for r, s in sent_up.items() if "Ana" in r or "lines" in r for w in words if w.lower() in s.lower()], [])
        env = {"FAKE_LOG": os.path.join(out, "log"), "FAKE_REPLY": test_judge.said("unsure"), "CLAUDE_CONFIG_DIR": home}
        with mock.patch.dict(os.environ, env), mock.patch.object(claude_worker, "claude_bin", lambda: fake), mock.patch.object(claude_worker, "env", lambda: dict(os.environ)), \
                mock.patch.object(listener, "BRAIN", "claude"), mock.patch.object(visits, "JUDGE_WAIT_S", 3):
            self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_what_she_was_there_for_is_kept_late_and_in_her_transcript_in_order(self):
        async def f(rooms, say_, played, sent):
            ana = rooms["Ana"]; say, over, lis = self.ears(ana)
            await say(0, "Ben", "Before she came."); await say(1, "Ana", "Morning, Ben."); await say(2, "Ben", "We launch on Tuesday."); self.assertEqual(self.lines(), [("Ana", "Morning, Ben.")])
            await say(3, "Ana", "Lotus, when do we launch?"); await until(lambda: self.turns(sent, "Ana"))
            there = [("Ana", "Morning, Ben."), ("Ben", "We launch on Tuesday."), ("Ana", "Lotus, when do we launch?")]
            self.assertEqual(sorted(self.lines()), sorted(there)); self.assertEqual(len(self.lines()), 3)
            self.assertIn("We launch on Tuesday.", self.disk()["lotus.log"]); conv = lis.conv; await over()
            self.assertEqual([(l["who"], l["text"]) for l in sorted(store.lines(conv), key=lambda l: l["t"])], there)
            meeting, _ = store.rows({"conversation": conv}); self.assertNotIn("Before she came", meeting["transcript_text"])
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_the_sign_that_the_room_spoke_has_no_words_and_comes_when_a_line_was_written_before(self):
        async def f(rooms, say_, played, sent):
            ana = rooms["Ana"]; say, over, lis = self.ears(ana); sign = os.path.join(self.tmp, "heard")
            await say(0, None, "And he's on the green."); self.assertEqual(os.path.getsize(sign), 0)              # a TV: it wrote a line for this before
            os.remove(sign); ana.set_mute(30, "recording", "private"); await say(1, None, "Between us."); self.assertFalse(os.path.exists(sign))   # nothing then: nothing now
        self.run_rooms(f, up=("Ana",))

    def test_called_back_the_words_before_its_name_are_not_kept(self):
        """Off the record until its name is said: what came before it in the same breath was off the record."""
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; say, over, lis = self.ears(ana)
            await say(0, "Ana", "Lotus, off the record."); await until(lambda: ana.off_record())
            await say(1, "Ana", "So the code is walnut. Lotus, are you there?"); await until(lambda: not ana.off_record())
            await until(lambda: any("are you there" in t for t in self.turns(sent, "Ana"))); await over()
            self.assertIn(("Ana", "Lotus, are you there?"), self.lines())
            for where in (*self.disk().values(), *self.turns(sent, "Ana"), *lis.said): self.assertNotIn("walnut", where)
        self.run_rooms(f, up=("Ana",))

    def test_a_friends_lotus_muting_her_room_doesnt_say_why(self):
        async def f(rooms, say_, played, sent):
            ana, ben = rooms["Ana"], rooms["Ben"]; say, over, lis = self.ears(ana); self.others.append(ben.session)
            await say(0, "Ben", "Hello."); await self.linked(ana, "Ben"); ben.session.to = next(iter(ben.team.aways.values()))
            with mock.patch.object(listener.mutes, "save", lambda m: open(os.path.join(self.tmp, "mute.json"), "w").write(json.dumps(m))):
                r = await next(t for t in ben.session.tools if t.name == "mute").handler({"reason": "Ben wants to talk about his diagnosis", "level": "recording"})
            ben.session.to = None; self.assertIn("Muted", r["content"][0]["text"]); self.assertEqual(ana.mute_level(), "recording")
            await say(30, "Ana", "Lotus, what's first?"); await until(lambda: self.turns(sent, "Ana")); self.assertIn("Ben asked", self.turns(sent, "Ana")[0])
            self.assertEqual([n for n, s in {**self.disk(), "session": "".join(self.turns(sent, "Ana"))}.items() if "diagnosis" in s], []); self.assertIn("mute.json", self.disk())
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_an_echo_isnt_pinned_on_the_last_line_she_said(self):
        async def f(rooms, say_, played, sent):
            import dashboard
            ana = rooms["Ana"]; say, over, lis = self.ears(ana); await say(0, "Ana", "Good morning.")
            ana.voiced.append((time.time(), "You have three things today.")); await say(1, None, "You have three things today.")
            with mock.patch.object(dashboard, "LOGS", self.tmp): self.assertEqual(dashboard.Console().echo, [])
            self.assertNotIn("three things", "".join(self.disk().values()))
        self.run_rooms(f, up=("Ana",))

    def test_an_exchange_in_a_paused_call_is_heard_and_not_written(self):
        async def f(rooms, say_, played, sent):
            ana = rooms["Ana"]; say, over, lis = self.ears(ana); ana.set_mute(30, "recording", "on a call", call="war"); await asyncio.sleep(1)
            await say(0, "Ana", "Lotus, quick one."); await say(0.1, "Ana", "How many sign-ups, Lotus?"); await say(0.2, "Ana", "Since this morning."); await say(0.3, "Ana", "Lotus, thanks.")
            await until(lambda: "Ana: Since this morning." in self.own(sent)); self.assertNotIn("Since this morning.", [t for _, t in self.lines()])
        self.run_rooms(f, up=("Ana",))

    def test_a_strangers_line_to_lotus_is_kept_as_her_lotus_had_it(self):
        async def f(rooms, say_, played, sent):
            ana = rooms["Ana"]; say, over, lis = self.ears(ana)
            await say(0, None, "The biopsy came back positive."); await say(1, None, "Lotus, where's the nearest pharmacy?"); await until(lambda: self.turns(sent, "Ana"))
            self.assertEqual(self.lines(), [(None, "Lotus, where's the nearest pharmacy?")]); self.assertNotIn("biopsy", "".join(self.disk().values()))
        self.run_rooms(f, up=("Ana",))

    def test_what_the_judge_gives_her_is_written_then(self):
        async def f(rooms, say_, played, sent):
            ana = rooms["Ana"]; say, over, lis = self.ears(ana); self.judged(ana, Ana="there"); talk = ["One.", "Two.", "Three."]
            await say(0, "Ana", "I'll just listen.")
            for i, t in enumerate(talk): await say(1 + i, "Ben", t)
            self.assertEqual(len(self.lines()), 1); await over(); self.assertEqual([t for _, t in self.lines()], ["I'll just listen.", *talk])
        self.run_rooms(f, up=("Ana", "Ben"))


def near(who, top=0.42, lead=0.2):
    """An unnamed line's scores, `who` on top of the four people with voiceprints here, as speaker.identify gives them."""
    second, *rest = [n for n in ("Ana", "Ben", "Cy", "Dee") if n != who]
    scores = {who: top, second: round(top - lead, 3), **{n: 0.05 for n in rest}}
    return {"scores": scores, "top": top, "lead": lead, "spread": round(top - (top - lead + 0.05) / 2, 3), "dur": 2.0, "near": who.lower(), "enrolled": 4}


class Likely(Written):
    """A line no voiceprint named that is most likely someone's: its request goes with what was said since their last named line.
    It says nothing about how long they stay."""
    for _n in [n for n in dir(Written) if n.startswith("test_")]: locals()[_n] = None

    def setUp(self):
        super().setUp(); self.patches.insert(0, p := mock.patch.object(listen, "HERE", self.home)); p.start()

    async def heard(self, ana, *lines, every=0.2, start=0.0, wakes=True):
        """Lines `every` so many minutes, each (who, text, its scores or label); the gate thinks each but Ben's is for Lotus, or with wakes=False only "Lotus"."""
        async def screen(ln, **kw): return None if (wakes and ln["who"] != "Ben") or "Lotus" in ln["text"] else {}
        with mock.patch.object(ana, "screen", screen):
            for i, (who, text, *kw) in enumerate(lines): ana.session.idle_turn = True; await self.hear(ana, start + i * every, who, text, **(kw[0] if kw else {}))

    def test_her_unnamed_request_goes_with_what_it_is_about(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.heard(ana, ("Ana", "Let's talk price."), ("Ben", "I'd go with forty dollars."), (None, "Plus tax."), (None, "Lotus, what do you think of that?", near("Ana")), wakes=False)
            await until(lambda: self.turns(sent, "Ana"))
            self.assertEqual(self.own(sent), ["Ana: Let's talk price.", "Ben: I'd go with forty dollars.", "Unknown: Plus tax.", "Unknown: Lotus, what do you think of that?"])
            await self.heard(ana, (None, "And in euros?", near("Ana")), start=4); await until(lambda: "Unknown: And in euros?" in self.own(sent))   # without its name, too
        self.run_rooms(f, up=("Ana",))

    def test_so_does_a_friends_to_their_own_lotus(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; await self.heard(ana, ("Ben", "Morning."), wakes=False); await self.linked(ana, "Ben")
            await self.heard(ana, ("Ana", "We launch on Tuesday."), ("Ana", "At noon."), (None, "Lotus, what do you think?", near("Ben")), start=0.2, wakes=False); await until(lambda: self.turns(sent, "Ben"))
            self.assertEqual([f"{w}: {s}" for _, w, s in visits.lines_of(self.turns(sent, "Ben")[0])], ["Ben: Morning.", "Ana: We launch on Tuesday.", "Ana: At noon.", "Unknown: Lotus, what do you think?"])
            self.assertIn("may be a guest", self.turns(sent, "Ben")[0])                                     # his Lotus still judges whose it is
        self.run_rooms(f, up=("Ana", "Ben"))

    def test_not_if_another_voice_is_close_its_a_guest_or_she_said_bye_or_its_been_long(self):
        talk = [("Ana", "Let's talk price."), ("Ben", "Forty dollars.")]; q = "Lotus, what do you think of that?"
        for label, last, kw, at in (("two close voices", "Let's talk price.", near("Ana", lead=0.04), 0.4), ("a low score", "Let's talk price.", near("Ana", top=0.2, lead=0.1), 0.4),
                                    ("a guest", "Let's talk price.", {**near("Ana"), "guest": "Guest 1"}, 0.4), ("a goodbye", "Bye, I'm off.", near("Ana"), 0.4), ("long ago", "Let's talk price.", near("Ana"), 5.1)):
            with self.subTest(label):
                async def f(rooms, say, played, sent):
                    ana = rooms["Ana"]; await self.heard(ana, ("Ana", last), talk[1], wakes=False); await self.heard(ana, (None, q, kw), start=at, wakes=False); await self.settle()
                    self.assertNotIn("Ben: Forty dollars.", self.own(sent))
                    if label != "a guest": self.assertIn(q, self.own(sent)[-1])      # it called Lotus by name: alone. A guest's, with a friend there, nobody answers
                self.run_rooms(f, up=("Ana",))

    def test_someone_who_sounds_like_her_doesnt_keep_her_there(self):
        """She leaves without a word, and someone with a close voice talks for 20 minutes, to Lotus or not."""
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; await self.heard(ana, ("Ana", "Lotus, what's first?")); last = ana.team.notebook.entries[0]["at"]
            for i in range(40): await self.heard(ana, ("Ben", f"Secret {i}."), (None, f"{'Lotus, g' if i % 4 == 3 else 'G'}o on about {i}.", near("Ana")), start=0.5 + i * 0.5, every=0.25); ana.gate_at = time.time()
            await self.settle(); got = "\n".join(self.turns(sent, "Ana")); by = {e["text"].split(": ", 1)[1]: e["at"] - last for e in ana.team.notebook.entries if not e["by"]}
            late = [t for t, s in by.items() if t in got and s > presence.NEAR_S]
            self.assertTrue(late); self.assertTrue(all("Lotus" in t for t in late), late)                  # after that only what calls it by name, alone
            kept = [t for t, s in by.items() if any(t == x for _, x in self.lines()) and s > presence.NEAR_S]; self.assertEqual(sorted(kept), sorted(late))
            self.assertIn("Secret 1.", got); self.assertNotIn("Secret 12.", got)
        with mock.patch.object(listener.Room, "keep", lambda r, ln: open(os.path.join(self.tmp, "lines-x.jsonl"), "a").write(json.dumps(ln) + "\n")): self.run_rooms(f, up=("Ana",))

    def test_nor_does_anyone_no_voiceprint_names_one_line_at_a_time(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; await self.heard(ana, ("Ana", "Lotus, what's first?"))
            for i in range(40): await self.heard(ana, (None, f"Line {i}."), start=0.5 + i * 0.5); ana.gate_at = time.time()      # each within a minute of Lotus's last words
            await self.settle(); got = "\n".join(self.turns(sent, "Ana")); self.assertIn("Line 1.", got); self.assertNotIn("Line 12.", got)
        self.run_rooms(f, up=("Ana",))

    def test_her_own_voice_in_this_conversation_counts_with_nobody_to_compare(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.heard(ana, ("Ana", "Let's talk price."), (None, "Forty dollars."), (None, "Lotus, what do you think of that?", {"scores": {"Ana": 0.36}, "top": 0.36, "lead": 0.36, "spread": 0.36, "dur": 2.0, "conv_who": "Ana", "conv_pid": "ana", "near": "ana", "enrolled": 1}), wakes=False)
            await until(lambda: self.turns(sent, "Ana")); self.assertIn("Unknown: Forty dollars.", self.own(sent))
        self.run_rooms(f, up=("Ana",))


class HandedOut(Owner):
    """At the end of a conversation each friend who was in it gets their part, through attendees.send (a stand-in here)."""
    for _n in [n for n in dir(Owner) if n.startswith("test_")]: locals()[_n] = None   # Owner's own tests run once

    def setUp(self):
        super().setUp(); self.sends = []
        p = mock.patch.dict(sys.modules, {"attendees": tp.tv.types.SimpleNamespace(send=lambda conv, parts: self.sends.append((conv, parts)) or True)})
        p.start(); self.addCleanup(p.stop)

    def part(self, person, n=-1): return [(e["who"], e["text"]) for e in self.sends[n][1].get(person, [])]

    def test_each_friend_gets_their_own_part_though_the_owner_was_out(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]
            await self.hear(ana, 0, "Ben", "Morning."); await self.linked(ana, "Ben"); await self.hear(ana, 1, None, "Hello both.", guest="Guest 1", scores={"Ben": 0.4}, dur=1.2)
            await self.ask(ana, sent, "Ben", 2, "Lotus, what's on today?"); await until(lambda: any(e["kind"] == presence.SAID for e in ana.team.notebook.entries))
            ana.team.note("10:00:00 [Ben's Lotus] handed a worker: Ben's mail", by="ben", kind=presence.JOB)
            await self.hear(ana, 3, "Cy", "Hi, I'm late."); await self.hear(ana, 4, "Ben", "We launch on Tuesday."); await self.hear(ana, 5, "Cy", "Good.")
            self.assertEqual(self.sends, []); await ana.on_end(); await until(lambda: self.sends); await self.settle()
            (conv, parts), = self.sends; self.assertEqual((conv, sorted(parts)), ("c1", ["ben", "cy"]))                    # once, and not the owner
            self.assertEqual([x for x in self.part("ben") if x[0] != "Lotus"], [("Ben", "Morning."), ("Guest 1", "Hello both."), ("Ben", "Lotus, what's on today?"), ("Cy", "Hi, I'm late."), ("Ben", "We launch on Tuesday.")])
            self.assertEqual([x[1] for x in self.part("ben") if x[0] == "Lotus"], ["Ben, that's answer 1."])               # its words alone: no label, no job
            self.assertEqual(self.part("cy"), [("Cy", "Hi, I'm late."), ("Ben", "We launch on Tuesday."), ("Cy", "Good.")])
            for e in parts["ben"]: self.assertEqual(sorted(e), ["t", "text", "who"]); datetime.datetime.fromisoformat(e["t"])
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_it_waits_for_the_judge_and_goes_again_whole_when_a_part_grows_late(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; talk = [("Ana", "One."), ("Cy", "Two."), ("Ana", "Three.")]; go = asyncio.Event(); go.set()
            async def judged(name, stretch, before, after):
                await go.wait(); return judge.Verdict("there", ((stretch[0][0], stretch[-1][0]),)) if name == "Ben" else judge.Verdict("left")
            ana.team.judging.judge = judged
            for conv in ("c1", "c2"):
                await self.hear(ana, 0, "Ben", "I'll just listen.", conv=conv)
                for i, (who, t) in enumerate(talk): await self.hear(ana, 1 + i, who, t, conv=conv)
                if conv == "c1":
                    await ana.on_end(); await until(lambda: self.sends); self.assertEqual(self.part("ben"), [("Ben", "I'll just listen."), *talk]); continue
                go.clear(); n = len(self.sends)
                with mock.patch.object(judge, "TIMEOUT_S", 0.2):
                    await ana.on_end(); await until(lambda: len(self.sends) > n); self.assertEqual(self.part("ben"), [("Ben", "I'll just listen.")])   # the judge is slow
                go.set(); await until(lambda: len(self.part("ben")) == 4); await self.settle()
                self.assertEqual(self.part("ben"), [("Ben", "I'll just listen."), *talk]); self.assertEqual(list(self.sends[-1][1]), ["ben"])           # his whole part, and only his
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_nobody_is_sent_what_was_said_in_a_paused_call_or_by_a_room_with_no_friends(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; await self.hear(ana, 0, "Ana", "Talking to myself."); await self.hear(ana, 1, None, "And a guest.", guest="Guest 1"); await ana.on_end(); await self.settle()
            self.assertEqual(self.sends, [])
            await self.hear(ana, 5, "Ben", "Hi.", conv="c2"); await self.hear(ana, 5.5, "Ben", "How many sign-ups?", conv="c2", muted=True); await ana.on_end(); await until(lambda: self.sends)
            self.assertEqual(self.part("ben"), [("Ben", "Hi.")])
        self.run_rooms(f, up=("Ana", "Ben"))


class Delivered(Owner):
    """The same, with the real attendees.py on both ends: what's on a friend's machine after it. Stood in for: Lotus ID, which lets
    everyone have theirs, and the way there (test_attendee_copies.py goes through the relay)."""
    for _n in [n for n in dir(Owner) if n.startswith("test_")]: locals()[_n] = None
    ANA = "1a2b3c4d-0000-4000-8000-000000000001"

    def setUp(self):
        super().setUp(); import attendees
        self.CONV = f"{datetime.datetime.now() - datetime.timedelta(hours=4):%Y%m%d-%H%M%S}"; self.box, self.up, self.went = attendees.Outbox(), True, []
        def post(person, conv, entries, made):
            if not self.up: return {"error": "offline"}
            self.went.append((person, len(entries)))
            with mock.patch.object(store, "TRANSCRIPTS", os.path.join(self.tmp, "at", person)): r = attendees.receive(self.ANA, conv, entries, made)
            return {"text" if r == "saved" else "error": r}
        for k, v in {"OUTBOX": self.box, "post": post, "allowed": set, "agreed": lambda: True, "known": lambda p: "Ana", "UUID": re.compile("[0-9a-z-]+"),   # people here are "ben"
                     "BACK": os.path.join(self.tmp, "back.json"), "TOLD": os.path.join(self.tmp, "told.json")}.items():
            p = mock.patch.object(attendees, k, v); p.start(); self.addCleanup(p.stop)

    def has(self, person):
        """The words on their machine, and the whole file."""
        with mock.patch.object(store, "TRANSCRIPTS", os.path.join(self.tmp, "at", person)): files = store.files()
        text = "".join(open(p, encoding="utf-8").read() for p in files)
        return [l[9:] for l in text.splitlines() if re.match(r"\d\d:\d\d:\d\d ", l)], text

    async def done(self): await until(lambda: not self.box.held and not self.box.busy); await self.settle()

    def test_each_has_their_own_part_and_nothing_off_the_record(self):
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; c = {"conv": self.CONV}
            await self.hear(ana, 0, "Ben", "Morning.", **c); await self.hear(ana, 1, "Cy", "Hi both.", **c); await self.hear(ana, 2, "Ben", "We launch on Tuesday.", **c)
            await self.hear(ana, 2.2, "Cy", "Good. I'm off, bye!", **c); await self.hear(ana, 3, "Ben", "Cy is getting a raise.", **c)
            await self.hear(ana, 3.5, "Ben", "Lotus, off the record.", **c); self.assertTrue(ana.off_record())
            await self.hear(ana, 4, "Ben", "I'm thinking of leaving.", **c); await ana.on_end(); await until(lambda: self.went); await self.done()
            ben, cy = self.has("ben"), self.has("cy")
            self.assertEqual(ben[0][:5], ["Ben: Morning.", "Cy: Hi both.", "Ben: We launch on Tuesday.", "Cy: Good. I'm off, bye!", "Ben: Cy is getting a raise."])
            self.assertEqual(cy[0], ["Cy: Hi both.", "Ben: We launch on Tuesday.", "Cy: Good. I'm off, bye!"])
            self.assertNotIn("thinking of leaving", ben[1] + cy[1]); self.assertFalse(os.path.exists(os.path.join(self.tmp, "at", "ana")))
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))

    def test_a_goodbye_recognised_late_takes_back_what_followed_it(self):
        """Also when the friend's machine is off just then: the words don't stay because the shorter part hasn't got there."""
        async def f(rooms, say, played, sent):
            ana = rooms["Ana"]; c = {"conv": self.CONV}
            for i, (who, t) in enumerate((("Cy", "Hello."), ("Cy", "Right, the dentist calls."), ("Ben", "Cy is getting a raise."), ("Cy", "Forgot my keys."))): await self.hear(ana, i * 1.5, who, t, **c)
            await ana.on_end(); await until(lambda: self.has("cy")[0]); await self.done(); self.assertIn("Ben: Cy is getting a raise.", self.has("cy")[0])
            book = ana.team.notebook; e = next(e for e in book.entries if "dentist" in e["text"]); n = len(self.went)
            self.up = False; ana.team.said_goodbye(book, e, True); await until(lambda: self.box.missed["cy"] and not self.box.busy)
            with open(os.path.join(self.tmp, "back.json")) as b: self.assertEqual([r[:2] for r in json.load(b)], [["cy", self.CONV]])   # a restart wouldn't forget it
            self.up = True
            with self.box.new:
                for x in self.box.held.values(): x.due = 0
                self.box.new.notify()
            await self.done(); self.assertEqual({p for p, _ in self.went[n:]}, {"cy"})
            self.assertEqual(self.has("cy")[0], ["Cy: Hello.", "Cy: Right, the dentist calls.", "Cy: Forgot my keys."]); self.assertNotIn("raise", self.has("cy")[1])
        self.run_rooms(f, up=("Ana", "Ben", "Cy"))


class Unpaired(unittest.TestCase):
    """A machine that isn't paired with Lotus ID, the office's board included: its Lotus hears the whole room, as before."""
    def test_everyones_words_reach_it_and_every_conversations_end(self):
        r = bare_room(); r.session = FakeSession(); r.session.size_note = lambda force=False: ""; r.conv, r.gate_on, r.speakers, r.dropped, r.tv_told = "c1", False, {}, 0, 0.0
        self.assertIsNone(r.team)
        async def go():
            async def screen(ln, **kw): return None if "Lotus" in ln["text"] else {}
            r.screen = screen
            for i, (who, text) in enumerate((("Theo", "I'm interviewing at Acme."), (None, "A stranger's words."), ("Lena", "Lotus, what's next?"))):
                await r.on_line({"t": f"2026-12-06T10:00:0{i}", "who": who, "text": text, "conv": "c1"})
            r.session.idle_turn = True; await r.on_line({"t": "2026-12-06T10:30:00", "who": "Theo", "text": "Bye.", "conv": "c1"}); await r.on_end()
        with mock.patch("builtins.print"): asyncio.run(go())
        self.assertFalse(r.holds)                                                                 # and listen.py writes every line as it's heard (test_mute.Ears)
        self.assertEqual(r.session.sent, ["10:00:00 Theo: I'm interviewing at Acme.\n10:00:01 Unknown: A stranger's words.\n10:00:02 Lena: Lotus, what's next?",
                                          "10:30:00 Theo: Bye.\n[automated] Conversation c1 is over."])


if __name__ == "__main__":
    unittest.main()
