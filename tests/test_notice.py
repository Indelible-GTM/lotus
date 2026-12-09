"""Someone new in the room is told, once and by code, that Lotus is listening (notice.py): when it's said, when it isn't, and
that it counts only once it was heard. Synthetic voice vectors and a pretend voice: no model, board or network:

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, glob, json, os, sys, threading, time, types, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import listener, mute, notice, speaker
import test_mute
from test_guests import Voices
from test_mute import line, run

A, B = "20261105-140000", "20261105-150000"


class Told(test_mute.Temp):
    def setUp(self):
        super().setUp()
        self.v, self.r, self.played, self.pages, self.clock = Voices(), test_mute.room(), [], [], 0.0
        r = self.r; r.logs = os.path.join(self.dir.name, "logs"); os.makedirs(r.logs)
        r.seen, r.owed, r.page, r.gate_at = [], (), self.pages.append, 0.0
        self.known("maya", "theo", "lena")
        r.mouth = types.SimpleNamespace(stop=types.SimpleNamespace(clear=lambda: None, is_set=lambda: self.over), t_first=None,
                                        board=types.SimpleNamespace(ws=1, has_page=lambda: True, device=None), make=lambda s, parts=None: s, play=self.play)
        self.over, self.plays = False, True          # talked over; the device plays it
        for k, x in {"PAUSE_S": 0.01, "WAIT_S": 0.02, "CONFIRM_S": 0.05}.items(): p = mock.patch.object(listener, k, x); p.start(); self.addCleanup(p.stop)
        real, now = asyncio.sleep, time.time
        for p in (mock.patch.object(listener.asyncio, "sleep", lambda s: real(min(s, 0.01))), mock.patch("builtins.print"),
                  mock.patch.object(notice.time, "time", lambda: now() + self.clock)): p.start(); self.addCleanup(p.stop)

    def known(self, *people):
        for p in people: self.v(p)
        cent = {m: [self.v.base[p][m] for p in people] for m in speaker.MODELS}
        self.r.spk = types.SimpleNamespace(have=list(range(len(people))), cent=cent)
        self.r.guests = speaker.Guests(partners=list(people))

    def play(self, parts):
        if self.plays and not self.over: self.played.append(self.said(parts))
        return self.plays and not self.over

    def said(self, parts):
        out = []
        while (p := parts.get_nowait()) is not None: out.append(p)
        return " ".join(out)

    def hear(self, *voices, conv=A, dur=3.0, text="We shipped it on Friday."):
        """Lines by these voices ("maya" is known, "ana" isn't), through speaker.Guests as listen.py has it, then Lotus gets on with it."""
        async def go():
            self.r.loop = asyncio.get_running_loop()
            for who in voices:
                known = who.capitalize() if who in self.r.guests.partners else None
                ln = {**line(text, who=known, conv=conv), "dur": dur}
                if g := self.r.guests.assign(conv, self.v(who), dur, who if known else None, None, text): ln["guest"] = g
                await self.r.on_line(ln)
                await asyncio.gather(*self.r.bg)
        run(go())

    def records(self):
        out = []
        for path in glob.glob(os.path.join(self.r.logs, "listener-*.jsonl")):
            with open(path) as f: out += [e for e in map(json.loads, f) if e["kind"] == "notice"]
        return out

    def test_someone_new_is_told_once_in_the_fixed_words(self):
        self.hear("maya", "ana"); self.assertEqual(self.played, [])            # one line isn't surely someone new
        self.hear("ana"); self.assertEqual(self.played, [notice.WORDS])
        self.hear("ana", "maya", "ana", "ben", "ben", "ben"); self.assertEqual(len(self.played), 1)   # another label too
        self.hear("ana", "ana", conv=B); self.assertEqual(len(self.played), 1)   # a lull: the next conversation, the same visit
        self.r.guests.end(); self.hear("ana", "ana", conv="later"); self.assertEqual(len(self.played), 2)   # a new visit

    def test_voices_that_keep_coming_back_after_lulls_are_told_once(self):
        """A call on speaker: unknown voices with 3-8 minute lulls between them. Each lull ends a conversation (2 minutes), not
        the visit (speaker.GUEST_VISIT_S of no unknown voice), so they are told once, not every few minutes."""
        self.hear("ana", "ana", "ben", "ben"); self.assertEqual(self.played, [notice.WORDS])
        for i, minutes in enumerate((3, 8, 5, 7)):
            self.r.guests.heard_at -= minutes * 60   # that long since an unknown voice: listen.py's loop asks expire()
            self.r.guests.expire()
            self.hear("ben", "ana", "ben", conv=f"after lull {i}")
        self.assertEqual(len(self.played), 1)
        self.r.guests.heard_at -= speaker.GUEST_VISIT_S
        self.r.guests.expire()   # half an hour with none: whoever speaks next is told
        self.hear("ana", "ana", conv="next visit"); self.assertEqual(len(self.played), 2)

    def test_not_for_people_it_knows_or_short_lines(self):
        self.hear("maya", "theo", "maya", "lena", "maya"); self.hear("ana", "ana", "ana", dur=1.0)
        self.assertEqual(self.played, [])

    def test_a_known_persons_missed_lines_dont_set_it_off(self):
        """Maya's own voice, too unlike her voiceprint to be named, as a Guest label: still far more like her than a stranger's is."""
        g = self.r.guests; self.v.base["hoarse maya"] = self.v("maya", noise=1.5); self.hear("hoarse maya", "hoarse maya", "hoarse maya")
        self.assertEqual(len(g.labels()), 1); self.assertEqual(self.played, [])

    def test_not_where_nobody_is_known(self):
        self.known(); self.hear("ben", "ben", "ben", conv=B); self.assertEqual(self.played, [])

    def test_never_while_muted_or_off_the_record(self):
        for level in mute.LEVELS:
            async def go(): self.r.loop = asyncio.get_running_loop(); self.r.expire_later = lambda m: None; self.r.set_mute(30, level, "private")
            run(go()); self.hear("ana", "ana", "ana", conv=level); self.assertEqual((self.played, self.records()), ([], []))
            self.r.unmute("its name"); self.hear("ana", conv=level); self.assertEqual(len(self.played), 1); self.played.clear()
            for f in glob.glob(os.path.join(self.r.logs, "listener-*")): os.remove(f)
            self.r.guests.end()   # each level a visit of its own

    def begins(self, what, conv=A):
        """`what` happens while the notice waits for a pause, and then there is one."""
        self.r.voice_at, real = time.time() + 60, asyncio.sleep
        async def sleep(s):
            if self.r.voice_at: what(); self.r.voice_at = 0.0
            await real(0)
        with mock.patch.object(notice.asyncio, "sleep", sleep): self.hear("ana", "ana", conv=conv)

    def test_a_mute_a_call_or_the_next_conversation_while_it_waits_stops_it(self):
        self.r.expire_later = lambda m: None
        self.begins(lambda: self.r.set_mute(30, "recording", "private")); self.r.unmute("its name")
        live = types.SimpleNamespace(live=lambda: [{"link": None}]); idle = self.r.calls
        self.begins(lambda: (setattr(self.r, "calls", live), setattr(self.r, "named_at", time.time())), conv=B); self.r.calls = idle
        self.r.guests.end()   # a new visit, so Ana's voice is new again and the notice waits on her second line, as it did
        self.begins(lambda: self.r.notice.hear(line("Hello.", conv="next")), conv="last")
        self.assertEqual((self.played, self.records()), ([], [])); self.assertFalse(any(p.get("text") for p in self.pages))

    def test_a_mute_while_it_is_said_stops_it(self):
        self.r.expire_later, stop = (lambda m: None), threading.Event()
        def play(parts):
            self.r.loop.call_soon_threadsafe(self.r.set_mute, 30, "recording", "private"); self.assertTrue(stop.wait(3)); return False
        self.r.mouth.stop, self.r.mouth.play = stop, play; self.hear("ana", "ana")
        self.assertTrue(stop.is_set()); self.assertEqual(self.records(), []); self.assertFalse(any(p.get("text") for p in self.pages))

    def test_a_call_takes_it_off_the_page(self):
        self.over = True; self.hear("ana", "ana"); self.assertEqual(self.pages[-1]["text"], notice.WORDS)
        self.r.calls = types.SimpleNamespace(live=lambda: [{"link": None}]); self.r.bot_call = lambda: False
        self.hear("maya"); self.assertEqual(self.pages[-1]["text"], "")

    def test_a_voice_given_a_name_isnt_someone_new(self):
        self.hear("ana", "ana"); self.r.guests.name("Guest 1", "Ana"); self.clock += notice.LATER_S + 1
        self.hear("ana", "ana"); self.assertEqual(len(self.played), 1)

    def test_the_line_goes_on_whatever_goes_wrong(self):
        self.r.conv = A; self.r.spk.have = [7]; self.hear("ana", "ana"); self.assertEqual(len(self.r.screens), 2)      # voiceprints swapped as it looks
        self.known("maya"); self.r.conv = B; self.r.guests.assign(B, self.v("ben"), 3.0)
        t = time.time()
        with self.r.guests.lock: run(self.r.on_line({**line("Hi.", conv=B), "guest": "Guest 1"}))                       # and it never waits for them
        self.assertEqual(self.r.screens[-1], "Hi."); self.assertLess(time.time() - t, 1)

    def test_not_on_a_call_even_once_someone_names_it(self):
        self.r.calls = types.SimpleNamespace(live=lambda: [{"link": None}]); self.r.bot_call = lambda: False; self.r.named_at = time.time()
        self.hear("ana", "ana", "ana"); self.assertEqual(self.played, [])

    def test_talked_over_it_doesnt_count_and_comes_again(self):
        self.over = True; self.hear("ana", "ana"); self.assertEqual(self.played, [])
        self.assertEqual([p["text"] for p in self.pages], [notice.WORDS]); self.assertEqual([e["how"] for e in self.records()], ["shown"])
        self.over = False; self.hear("ana"); self.assertEqual(self.played, [])   # not at once
        self.clock += notice.AGAIN_S + 1; self.hear("ana"); self.assertEqual(self.played, [notice.WORDS])
        self.assertEqual(self.pages[-1]["text"], ""); self.assertEqual([e["how"] for e in self.records()], ["shown", "said"])
        self.clock += notice.AGAIN_S + 1; self.hear("ana"); self.assertEqual(len(self.played), 1)

    def test_not_played_or_never_a_pause_it_is_on_the_page(self):
        self.plays = False; self.hear("ana", "ana"); self.assertEqual(self.pages[-1]["text"], notice.WORDS)
        self.plays, self.r.voice_at = True, time.time() + 60; self.pages.clear()
        self.hear("ana", "ana", conv=B); self.assertEqual(self.played, [])
        self.r.voice_at = 0.0; self.clock += notice.AGAIN_S + 1; self.hear("ana", conv=B); self.assertEqual(self.played, [notice.WORDS])

    def test_with_nothing_connected_the_record_doesnt_say_it_was_shown(self):
        self.r.mouth.board.ws, self.r.mouth.board.has_page = None, lambda: False
        self.hear("ana", "ana"); self.assertEqual([e["how"] for e in self.records()], ["not said"])

    def test_someone_who_comes_much_later_is_told_too(self):
        self.hear("ana", "ana"); self.clock += notice.LATER_S / 2; self.hear("ben", "ben"); self.assertEqual(len(self.played), 1)
        self.clock += notice.LATER_S; self.hear("ana", "ana"); self.assertEqual(len(self.played), 1)          # she was told
        self.hear("cara", "cara"); self.assertEqual(len(self.played), 2)

    def test_the_record_has_the_time_and_nobodys_words(self):
        self.hear("ana", "ana", text="My salary is ninety thousand.")
        (e,) = self.records(); self.assertEqual(set(e), {"conv", "at", "kind", "how"}); self.assertEqual((e["how"], e["conv"]), ("said", A))

    def test_the_model_is_told_it_was_said(self):
        self.hear("ana", "ana"); self.assertIn(notice.WORDS, self.r.seen[-1][1])

    def test_heard_back_in_any_piece_it_neither_goes_off_the_record_nor_calls_lotus(self):
        words = notice.WORDS.split()
        for i in range(len(words)):
            for j in range(i + 1, len(words) + 1):
                back = " ".join(words[i:j]); bare = back.strip(",.").lower() == "off the record"
                with self.subTest(back):
                    if not bare: self.assertIsNone(mute.off_record(back, told=True))
                    if back.strip(".,") != "Lotus": self.assertIsNone(listener.BARE.fullmatch(back))
        for sentence in notice.WORDS.split(". "): self.assertGreaterEqual(len(sentence.split()), listener.AEC_WORDS)
        self.assertIsNone(mute.CALLED.search(notice.WORDS))
        self.hear("ana", "ana"); self.assertIsNone(self.r.asks_off_record(line("Off the record."), ended=self.r.spans[-1][1] + 0.3))

    def test_a_guest_who_answers_it_neednt_say_its_name(self):
        self.hear("ana", "ana"); self.assertTrue(self.r.asks_off_record(line("Off the record, please."), ended=self.r.spans[-1][1] + 3))

    def test_its_own_voice_that_stopped_it_isnt_someone_new(self):
        """A page that lets Lotus's voice through: the line that stopped it goes on to the model (Room.stopped_itself), not to the notice."""
        own = types.SimpleNamespace(leaky=True, knows=True, until=0.0); said = "The demo is on Friday at three in the big room."
        self.r.ownvoice, self.r.stopped_itself = (lambda: own), (lambda ln, aec: None)
        async def go():
            self.r.loop = asyncio.get_running_loop()
            for _ in range(3):
                self.r.voiced.append((time.time(), said)); g = self.r.guests.assign(A, self.v("lotus"), 3.0, None, None, said)
                await self.r.on_line({**line(said, conv=A), "dur": 3.0, "guest": g, "over": "stopped"}); await asyncio.gather(*self.r.bg)
        run(go()); self.assertEqual(self.played, [])

    def test_a_known_person_whose_voice_was_put_right_isnt_someone_new(self):
        for _ in range(2): self.r.guests.assign(A, self.v("ana"), 3.0)
        self.r.guests.name("Guest 1", "theo"); self.hear("ana", "ana"); self.assertEqual(self.played, [])

    def test_the_next_conversation_takes_it_off_the_page(self):
        self.over = True; self.hear("ana", "ana"); self.assertEqual(self.pages[-1]["text"], notice.WORDS)
        self.hear("maya", conv=B); self.assertEqual(self.pages[-1]["text"], "")

    def test_played_after_all_on_a_slow_connection_it_isnt_said_again(self):
        tries = []
        def play(parts): tries.append(1); return False
        self.r.mouth.play = play; self.r.mouth.board.last = types.SimpleNamespace(late=lambda: True)
        self.hear("ana", "ana"); self.assertEqual((len(tries), [e["how"] for e in self.records()]), (1, ["said"]))
        self.clock += notice.AGAIN_S + 1; self.hear("ana"); self.assertEqual(len(tries), 1)

    def test_a_reply_that_takes_the_voice_first_it_waits_for_the_next_pause(self):
        async def reply():
            async with self.r.say_lock: await asyncio.sleep(0); self.r.voice_at = time.time() + 60   # and someone answers it
        def make(s, parts=None):
            if not self.r.voice_at: self.r.later(reply)
            return s
        self.r.mouth.make, self.r.voice_at = make, 0.0; self.hear("ana", "ana"); self.assertEqual(self.played, [])

    def test_it_is_in_the_transcript(self):
        events = []; self.r.event = lambda kind, **kw: events.append((kind, kw))
        self.hear("ana", "ana"); self.assertIn(("say", {"text": notice.WORDS, "by": "code", "conv": A}), events)

    def test_a_guest_who_says_it_over_its_last_words_is_heard(self):
        """Every word of it is one Lotus has just said, but never in that order: not its echo, on a board too."""
        self.hear("ana", "ana")
        for after in (-0.3, 0.3, 0.6): self.assertTrue(self.r.asks_off_record(line("Lotus, off the record."), ended=self.r.spans[-1][1] + after), after)
        self.assertIsNone(self.r.asks_off_record(line("Lotus, then off the record, and I'll stop."), ended=self.r.spans[-1][1] + 0.3))   # its echo, misheard

    def test_a_call_that_begins_as_it_starts_stops_it(self):
        def join(): self.r.calls, self.r.named_at = types.SimpleNamespace(live=lambda: [{"link": None}]), time.time()
        self.r.mouth.make = lambda s, parts=None: (self.r.loop.call_soon(join), s)[1]
        self.hear("ana", "ana"); self.assertEqual((self.played, self.records()), ([], []))


class InATeam(Told):
    """All of it again in a room whose person shares with a team, with the words that say so; and a model that reads along."""
    def setUp(self):
        super().setUp(); self.looks, self.sure = [], False
        p = mock.patch.object(notice, "WORDS", notice.TEAM_WORDS); p.start(); self.addCleanup(p.stop)

    def talk(self, *pids, conv=A):
        """Lines by these people (None is nobody known) as Notice alone has them, each a minute after the last."""
        async def go():
            for pid in pids:
                self.clock += 60; self.n.hear({"conv": conv, "pid": pid, "who": None, "guest": None})
                while self.r.bg: await asyncio.gather(*self.r.bg)
        self.r.loop = None; run(go())

    def setup_team(self):
        async def someone_else(conv): self.looks.append(conv); return self.sure
        self.r.team = types.SimpleNamespace(sharing=lambda: {"p-maya": 1.0, "p-theo": 1.0}, someone_else=someone_else)
        self.n, self.r.spoke = notice.Notice(self.r), lambda *a, **k: None

    def test_members_alone_arent_looked_at(self):
        self.setup_team(); self.talk("p-maya", "p-theo", "p-maya"); self.assertEqual((self.looks, self.played), ([], []))

    def test_its_said_once_when_the_model_is_sure(self):
        self.setup_team(); self.talk("p-maya", None, None); self.assertEqual((len(self.looks), self.played), (2, []))
        self.sure = True; self.talk(None, "p-maya", None, "p-friend")
        self.assertEqual((len(self.looks), self.played), (3, [notice.TEAM_WORDS]))
        self.talk("p-friend", conv=B); self.assertEqual(len(self.played), 2)   # someone Lotus knows who isn't in the team

    def test_its_noted_in_the_conversation_it_was_said_in(self):
        """Who speaks first is a client, and the Room hasn't begun the conversation yet."""
        self.setup_team(); noted = []; self.r.spoke = lambda *a, **k: noted.append((k.get("conv"), k.get("at")))
        self.sure = True; self.talk(None); (conv, at), = noted; self.assertEqual(conv, A); self.assertAlmostEqual(at, notice.time.time(), delta=0.5)   # as of its end: until then they hadn't heard it

    def test_talked_over_its_said_again_at_a_members_line_too(self):
        self.setup_team(); self.sure = self.over = True; self.talk(None); self.assertEqual(self.played, [])
        self.over = False; self.talk("p-maya", "p-maya"); self.assertEqual(self.played, [notice.TEAM_WORDS])


if __name__ == "__main__": unittest.main()
