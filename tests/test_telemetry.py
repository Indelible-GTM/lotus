"""Telemetry (telemetry.py): what may leave a hosted Lotus, the spool and its daily caps, and the missed-request watch.
No network: the shipper's take() is tested, not its POST.

    .venv/bin/python -m unittest tests.test_telemetry
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import datetime, json, os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import telemetry, voicelevels

DEC5 = datetime.datetime(2026, 12, 5, 10, 0).timestamp()
DEC6 = datetime.datetime(2026, 12, 6, 0, 0, 30).timestamp()


class Spool(unittest.TestCase):
    """A temporary logs/ for the spool and the day's state, and LOTUS_TELEMETRY as the test sets it."""
    ON = {"LOTUS_TELEMETRY": "1"}

    def setUp(self):
        d = tempfile.mkdtemp(); self.logs = os.path.join(d, "logs")
        for p in (mock.patch.object(telemetry, "LOGS", self.logs), mock.patch.object(telemetry, "SPOOL", os.path.join(self.logs, "telemetry.jsonl")),
                  mock.patch.object(telemetry, "STATE", os.path.join(self.logs, "telemetry-day.json")),
                  mock.patch.dict(os.environ, self.ON)):
            p.start(); self.addCleanup(p.stop)
        if not self.ON: os.environ.pop("LOTUS_TELEMETRY", None)

    def spool(self):
        try:
            with open(telemetry.SPOOL) as f: return [json.loads(l) for l in f]
        except FileNotFoundError: return []

    def write(self, *records):
        os.makedirs(self.logs, exist_ok=True)
        with open(telemetry.SPOOL, "a") as f:
            for r in records: f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")


class Clean(unittest.TestCase):
    def test_a_turn_as_listener_times_it(self):
        p = {"outcome": "said", "audio": 1834.4, "sent": -12, "turn_ms": 5200, "room": "phone", "brain": "claude", "api_ms": None}
        self.assertEqual(telemetry.clean("turn", p), {"outcome": "said", "audio": 1834, "sent": -12, "turn_ms": 5200, "room": "phone", "brain": "claude"})
        self.assertEqual(telemetry.clean("gate", {"addressed": 0.12345, "woke": False}), {"addressed": 0.123, "woke": False})

    def test_anything_not_in_the_table_drops_the_whole_event(self):
        bad = [("turn", {"outcome": "Maya asked about the Globex deal"}),     # a string outside its list
               ("turn", {"room": "Maya's iPhone"}),
               ("turn", {"audio": "1834"}),                                    # a string where a number is due
               ("turn", {"audio": 900, "text": "hi"}),                         # a key not listed
               ("turn", {"audio": {"ms": 900}}), ("turn", {"audio": [900]}),   # nested
               ("turn", {"outcome": ["said"]}), ("turn", {"outcome": {"said": 1}}),
               ("gate", {"woke": 1}), ("gate", {"addressed": True}),          # bools and numbers aren't each other
               ("turn", {"audio": float("nan")}), ("turn", {"audio": float("inf")}), ("turn", {"audio": float("-inf")}),
               ("gate", {"addressed": float("inf")}), ("gate", {"addressed": 10 ** 400}),   # past a float: refused, not raised
               ("turn", {"audio": 3_600_001}), ("gate", {"addressed": 1.2}), ("missed_request", {"gap_s": -1}),
               ("speech", {}), (None, {}), (["turn"], {}), ("turn", None), ("turn", "audio=900"),
               ("room_opened", {"room": "phone"}),                             # LOCAL: never accepted to send
               ("turn", {"build": "maya"}), ("turn", {"build": "maya-at-acme"}), ("turn", {"build": "cloud-2fc4713 maya"}),
               ("turn", {"build": 2}), ("self_echo", {"match": 1.5}), ("talkover_ignored", {"lockout_left_s": 601})]
        for event, props in bad:
            with self.subTest(event=event, props=props): self.assertIsNone(telemetry.clean(event, props))
        self.assertEqual(telemetry.clean("room_opened", {"room": "phone"}, local=True), {"room": "phone"})
        self.assertEqual(telemetry.clean("self_echo", {"build": "cloud-2fc4713", "words": 4, "match": 0.75}),
                         {"build": "cloud-2fc4713", "words": 4, "match": 0.75})

    def test_every_event_carries_the_machines_build(self):
        with mock.patch.dict(os.environ, {"FLY_IMAGE_REF": "registry.fly.io/lotus-cloud-img:cloud-2fc4713"}):
            self.assertEqual(telemetry.build(), "cloud-2fc4713")
        with mock.patch.dict(os.environ, {"FLY_IMAGE_REF": "registry.fly.io/x:Maya"}): self.assertIsNone(telemetry.build())
        with mock.patch.dict(os.environ, {}, clear=True): self.assertIsNone(telemetry.build())

    def test_every_kind_is_a_number_bool_or_fixed_list(self):
        for event, spec in telemetry.SCHEMA.items():
            for k, s in spec.items():
                with self.subTest(event=event, key=k):
                    self.assertTrue(s in ((bool,),) or s[0] in (int, float) and len(s) == 3 or all(isinstance(x, str) for x in s))
        self.assertIs(telemetry.BUILD[0].fullmatch("cloud-2fc4713") is not None, True)

    def test_kinds_from_devices_and_models(self):
        self.assertEqual([telemetry.room_kind(k) for k in ("phone", "Board", None, "Maya's phone")], ["phone", "board", "other", "other"])
        self.assertEqual([telemetry.model_kind(m) for m in ("opus", "claude-sonnet-4", "gpt-5.5", "medium", None)],
                         ["opus", "sonnet", "gpt", "other", "other"])
        self.assertEqual((telemetry.within(9_000_000, telemetry.MS), telemetry.within(-5, telemetry.SECS)), (3_600_000, 0))


class Note(Spool):
    def test_the_build_rides_along(self):
        with mock.patch.dict(os.environ, {"FLY_IMAGE_REF": "registry.fly.io/lotus-cloud-img:cloud-2fc4713"}):
            telemetry.note("self_echo", room="phone", words=3, match=0.8)
        self.assertEqual(self.spool()[-1]["p"], {"build": "cloud-2fc4713", "room": "phone", "words": 3, "match": 0.8})

    def test_one_line_per_event_only_when_allowed(self):
        self.assertTrue(telemetry.note("turn", outcome="said", audio=900))
        with mock.patch("sys.stderr"): self.assertFalse(telemetry.note("turn", outcome="said", words="Maya"))
        self.assertEqual([(r["e"], r["p"]) for r in self.spool()], [("turn", {"outcome": "said", "audio": 900})])

    def test_a_full_spool_takes_no_more(self):
        self.write("x" * (telemetry.SPOOL_MAX + 1))
        self.assertFalse(telemetry.note("self_echo", room="phone"))

    def test_a_broken_hook_never_reaches_lotus(self):
        def broken(): raise AttributeError("no kind")
        with mock.patch("sys.stderr"): self.assertIsNone(telemetry.quietly(broken))
        self.assertEqual(telemetry.quietly(lambda x: x + 1, 1), 2)


class Off(Spool):
    ON = {}

    def test_nothing_is_written_without_lotus_telemetry(self):
        self.assertFalse(telemetry.note("turn", outcome="said", audio=900))
        self.assertIsNone(telemetry.quietly(lambda: 1))   # a hook isn't even run
        self.assertFalse(os.path.exists(self.logs))


class Take(Spool):
    def turns(self, n, at, event="turn", **p):
        return [{"e": event, "at": at + i * 0.001, "p": p or {"outcome": "said"}} for i in range(n)]

    def test_the_days_caps_and_gate_scores_last(self):
        now = DEC5 + 3600
        self.write(*self.turns(300, now - 60, "gate", woke=False), *self.turns(450, now - 30))
        got = telemetry.take(now)
        self.assertEqual([sum(e["event"] == k for e in got) for k in ("turn", "gate")], [450, 150])   # DAY_MAX, turns first
        self.assertEqual(got[0]["event"], "turn")
        self.write(*self.turns(5, now))
        self.assertEqual(telemetry.take(now + 60), [])                                                   # the day's 600 are gone
        self.assertFalse(os.path.exists(telemetry.SPOOL))                                               # taken either way

    def test_gate_scores_stop_at_their_own_cap(self):
        now = DEC5 + 3600
        self.write(*self.turns(300, now - 60, "gate", woke=True), *self.turns(100, now - 30))
        got = telemetry.take(now)
        self.assertEqual([sum(e["event"] == k for e in got) for k in ("turn", "gate")], [100, telemetry.LOW_MAX])

    def test_daily_use_when_the_day_rolls(self):
        self.write({"e": "room_opened", "at": DEC5, "p": {"room": "phone"}}, *self.turns(2, DEC5 + 60),
                   {"e": "room_opened", "at": DEC5 + 3600, "p": {"room": "board"}})
        self.assertEqual([e["event"] for e in telemetry.take(DEC5 + 7200)], ["turn", "turn"])   # room_opened never goes itself
        self.write({"e": "room_opened", "at": DEC6 - 60, "p": {"room": "phone"}}, {"e": "self_echo", "at": DEC6, "p": {"room": "phone"}})
        got = telemetry.take(DEC6 + 30)
        self.assertEqual([e["event"] for e in got], ["daily_use", "self_echo"])
        self.assertEqual(got[0]["props"], {"rooms": 3, "turns": 2, "phone": 2, "board": 1})
        self.assertEqual(datetime.datetime.fromtimestamp(got[0]["at"]).strftime("%Y-%m-%d %H:%M"), "2026-12-05 23:59")
        self.assertEqual(telemetry.take(DEC6 + 90), [])                                          # once

    def test_transcription_audio_by_provider_in_the_days_use(self):
        """Each utterance transcribed (a LOCAL stt line from listen.py) adds its audio to its provider's day: whole
        seconds and requests on daily_use, what transcription costs per person; never sent one by one."""
        self.write({"e": "stt", "at": DEC5, "p": {"provider": "deepgram", "ms": 2400}},
                   {"e": "stt", "at": DEC5 + 5, "p": {"provider": "deepgram", "ms": 1700}},
                   {"e": "stt", "at": DEC5 + 9, "p": {"provider": "groq", "ms": 900}})
        self.assertEqual(telemetry.take(DEC5 + 60), [])
        got = telemetry.take(DEC6 + 30)
        self.assertEqual(got[0]["props"], {"rooms": 0, "turns": 0, "stt_deepgram_s": 4, "stt_deepgram_n": 2, "stt_groq_s": 1, "stt_groq_n": 1})
        self.assertEqual(telemetry.clean("daily_use", got[0]["props"]), got[0]["props"])
        self.assertIsNone(telemetry.clean("stt", {"provider": "deepgram", "ms": 900}))   # LOCAL: never accepted to send
        self.assertEqual([telemetry.stt_kind(p) for p in ("deepgram", "Groq", "assemblyai", None)], ["deepgram", "groq", "other", "other"])
        import stt   # every provider stt.py knows has its own count (Lotus ID stages telemetry.py alone, so it doesn't import stt)
        self.assertEqual(set(telemetry.STT) - {"other"}, {"groq", *stt.PROVIDERS})

    def test_a_line_from_before_the_day_doesnt_roll_it_back(self):
        self.write(*self.turns(1, DEC6))
        telemetry.take(DEC6 + 10)
        self.write({"e": "room_opened", "at": DEC6 - 31, "p": {"room": "phone"}}, *self.turns(1, DEC6 + 20))   # written at 23:59:59
        self.assertEqual([e["event"] for e in telemetry.take(DEC6 + 40)], ["turn"])
        with open(telemetry.STATE) as f: s = json.load(f)
        self.assertEqual((s["day"], s["sent"], s["use"]), ("2026-12-06", 2, {"turns": 2, "rooms": 1, "phone": 1}))

    def test_garbage_lines_and_times_are_skipped_not_the_rest(self):
        now = DEC5 + 3600
        self.write("not json", "[1, 2]", "{\"e\": \"turn\"", json.dumps({"e": "turn", "at": True, "p": {}}),
                   json.dumps({"e": "turn", "at": "today", "p": {}}), '{"e": "turn", "at": 1e400, "p": {}}',
                   '{"e": "turn", "at": NaN, "p": {}}', json.dumps({"e": "turn", "at": now - 48 * 3600, "p": {}}),
                   json.dumps({"e": "turn", "at": now, "p": {"outcome": "Maya"}}), "[" * 100_000,
                   json.dumps({"e": "self_echo", "at": now - 5, "p": {"room": "browser"}}))
        self.assertEqual(telemetry.take(now), [{"event": "self_echo", "at": now - 5, "props": {"room": "browser"}}])

    def test_a_broken_state_file_starts_the_day_again(self):
        os.makedirs(self.logs)
        for broken in ("garbage", json.dumps({"day": "zzz", "sent": 0, "low": 0, "use": {}}),
                       json.dumps({"day": "2026-12-05", "sent": "many", "low": 0, "use": {}}),
                       json.dumps({"day": "2026-12-05", "sent": 0, "low": 0, "use": {"rooms": "two"}})):
            with self.subTest(state=broken):
                with open(telemetry.STATE, "w") as f: f.write(broken)
                self.write(*self.turns(1, DEC5))
                self.assertEqual(len(telemetry.take(DEC5 + 10)), 1)


class Watch(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.w = telemetry.Watch("claude", send=lambda e, **p: self.sent.append((e, p)))

    def missed(self): return [p for e, p in self.sent if e == "missed_request"]

    def test_the_same_request_again(self):
        w = self.w
        w.line("c1", "Maya", "Lotus, what's on my calendar tomorrow?", room="phone", named=True, at=100)
        w.line("c1", "Maya", "what's on my calendar tomorrow", at=118)
        self.assertEqual(self.missed(), [{"how": "repeat", "gap_s": 18, "woke": False, "named": True, "addressed": None,
                                          "room": "phone", "brain": "claude"}])
        w.line("c1", "Maya", "what's on my calendar tomorrow", at=130)   # the same request still: counted once
        self.assertEqual(len(self.missed()), 1)

    def test_a_check_after_an_unanswered_line(self):
        e = self.w.line("c1", "Maya", "Send Theo the Globex deck", at=100)
        self.w.gated(e, True, 0.91)
        self.w.line("c1", "Maya", "Lotus, did you hear me?", named=True, at=140)
        self.assertEqual(self.missed(), [{"how": "check", "gap_s": 40, "woke": True, "named": True, "addressed": 0.91,
                                          "room": "other", "brain": "claude"}])

    def test_answered_lines_other_voices_and_old_lines_dont_count(self):
        w = self.w
        w.line("c1", "Maya", "Lotus, what's on my calendar tomorrow?", at=100); w.spoke(at=105)
        w.line("c1", "Maya", "Lotus, what's on my calendar tomorrow?", at=110)             # answered meanwhile
        w.line("c1", "Theo", "Lotus, what's on my calendar tomorrow?", at=115)             # someone else's
        w.line("c1", "Lena", "book the room for the offsite please", at=120)
        w.line("c1", "Lena", "are you there?", at=200)                                     # over a minute later
        self.assertEqual(self.missed(), [])

    def test_an_unnamed_line_may_be_anyone(self):
        self.w.line("c1", "Maya", "Book a table for four at seven", at=100)
        self.w.line("c1", None, "are you there?", at=110)
        self.assertEqual([p["how"] for p in self.missed()], ["check"])

    def test_gated_by_entry_not_the_newest_line(self):
        a = self.w.line("c1", "Maya", "Lotus, email Lena the notes", at=100)
        b = self.w.line("c1", "Theo", "I think it's raining", at=101)
        self.w.gated(b, False, 0.02); self.w.gated(a, True, 0.88)   # a's score came back last
        self.w.line("c1", "Maya", "Lotus email Lena the notes", at=120)
        self.assertEqual((self.missed()[0]["woke"], self.missed()[0]["addressed"]), (True, 0.88))

    def test_a_conversation_sums_up_when_it_ends_or_another_begins(self):
        w = self.w
        for at, who in ((100, "Maya"), (110, None), (130, "Theo"), (160, "Maya")): w.gated(w.line("c1", who, "hi there", at=at), who == "Theo")
        w.turn(); w.line("c2", "Lena", "morning", at=500)
        w.end(); w.end()
        w.line("c2", "Lena", "still here", at=600)   # after listen.py said it ended: counted afresh, not lost
        convs = [p for e, p in self.sent if e == "conversation"]
        self.assertEqual(convs[0], {"lines": 4, "unknown_lines": 1, "voices": 2, "turns": 1, "woke": 1, "missed": 0, "duration_s": 60,
                                    "room": "other", **voicelevels.Counts().props()})
        self.assertEqual([c["lines"] for c in convs], [4, 1])
        self.assertTrue(all(telemetry.clean(e, p) == p for e, p in self.sent))



# ------------------------------------------------------------------------------------- the hooks, end to end
ALLOWED = ({"e", "at", "p"} | set(telemetry.SCHEMA) | {k for s in telemetry.SCHEMA.values() for k in s}
           | {x for s in telemetry.SCHEMA.values() for kind in s.values() for x in kind if isinstance(x, str)})


def strings(v):
    """Every string in a JSON value, keys included."""
    if isinstance(v, str): yield v
    elif isinstance(v, dict):
        for k, x in v.items(): yield k; yield from strings(x)
    elif isinstance(v, list):
        for x in v: yield from strings(x)


class Hooks(Spool):
    """The made-up team's names, emails and talk go through every place that notes an event, as a hosted machine
    (LOTUS_TELEMETRY=1) runs them; the spool holds numbers and SCHEMA's own words only."""
    def secrets(self):
        import team
        return [*team.EMAILS, *team.EMAILS.values(), team.T["company"], "Globex", "Maya's iPhone", "Umbrella offsite"]

    def assertOnlyNumbers(self, need):
        with open(telemetry.SPOOL) as f: raw = f.read()
        recs = [json.loads(l) for l in raw.splitlines()]
        self.assertLessEqual(need, {r["e"] for r in recs})                     # each hook fired
        for r in recs:
            self.assertEqual(telemetry.clean(r["e"], r["p"], local=True), r["p"])
            self.assertLessEqual(set(strings(r)), ALLOWED, r)
        for s in self.secrets(): self.assertNotIn(s.lower(), raw.lower())
        return recs

    def test_listener(self):
        import asyncio, collections, time, types
        import listener, ownvoice, team
        from test_owed import owing_room, Session, until
        from test_speed import FakeSession
        from claude_agent_sdk import AssistantMessage, ToolUseBlock, TaskStartedMessage, TaskNotificationMessage, TaskUpdatedMessage
        emails = team.EMAILS
        r = owing_room(); r.watch, r.source = telemetry.Watch(listener.BRAIN), ("Maya's iPhone", "phone")
        r.mouth.board.canceller, r.mouth.board.own = True, ownvoice.OwnVoice()   # a phone page whose browser cancels echo ("aec:1")
        r.held, r.dropped, r.tv_told, r.gate_at, r.looked = [], 0, 0.0, 0.0, False
        async def score(client, earlier, ln, working):
            if "raining" in ln["text"]: r.wake = True   # another line woke Lotus while this one was being scored
            return {"addressed": 0.93 if "Lotus" in ln["text"] else 0.04, "help": 0.2, "job": 0.0}
        async def flush(): pass
        r.flush = flush
        d = tempfile.mkdtemp()

        def ln(text, who, conv="20261205-100000"):
            return {"t": datetime.datetime.now().isoformat(timespec="seconds"), "conv": conv, "who": who, "text": text, "dur": 2.1,
                    "device": "Maya's iPhone", "device_kind": "phone"}

        class Brain(listener.FollowUps, Session):
            def choose(self, args): return "worker", "sonnet"
            async def work(self, wid, agent, desc, model, brief, resume=None, live=None):
                await self.reported(wid, agent, desc, "completed", f"Sent {emails['Lena']} the Globex deck for Maya"); return "s1"

        async def go():
            # lines: a request Lotus never answers, said again; another asked and checked on; Lotus's own voice back
            for text, who in ((f"Lotus, email Lena the Globex deck at {emails['Lena']}", "Maya"), ("I think it's raining at Globex", "Theo"),
                              (f"Lotus email Lena the Globex deck at {emails['Lena']}", "Maya"),
                              ("Lotus, book the Umbrella offsite for Friday", "Theo"), ("Lotus, are you there?", "Theo")):
                if "raining" in text: r.wake = False   # Lotus asleep again: the gate decides
                await r.on_line(ln(text, who), end=time.time() - 0.4)
            r.spoke("Booking the Umbrella offsite, Theo.")
            r.voiced.append((time.time(), "Booking the Umbrella offsite, Theo."))
            await r.on_line(ln("booking the umbrella offsite theo", None))                  # self_echo
            r.speaking, r.mouth.stop, r.loop = True, types.SimpleNamespace(set=lambda: None), types.SimpleNamespace(call_soon_threadsafe=lambda f: f())
            r.session, r.echo_until, r.spoke_at = None, time.time() + 12, 1.0                 # while it re-learns its echo:
            for _ in range(3): r.talked_over()                                              # ignored, counted once a reply
            r.echo_until = 0.0; r.talked_over(look=True)
            for _ in range(3): r.heard_itself(23.44)                                          # its own voice, and it kept talking: once a reply
            r.spoke_at = 2.0; r.heard_itself(500.0); r.spoke_at = 1.0
            await r.on_line({**ln("booking umbrella offside", None), "over": "stopped", "match": 8.2})   # it stopped, and it was its own voice
            # a turn's timing, and say cut off each of three ways
            s = Session(os.path.join(d, "l.jsonl"), r, None, os.path.join(d, "sid")); r.session = s
            s.t = {"end": time.time() - 3, "pause": time.time() - 2.2, "asr": time.time() - 2, "sent": time.time() - 1.5, "say": time.time() - 1}
            r.t_spoke, r.t_clear, r.mouth.t_audio = time.time(), 120, time.time() - 0.2
            s.sent_text = f"[automated] Lena is in the room\n10:00:01 Maya: Lotus, email Lena the Globex deck at {emails['Lena']}"
            s.timing(types.SimpleNamespace(duration_ms=2400, duration_api_ms=1900))
            s.sent_text = f"[automated] Worker w1 (Email Lena) completed: sent to\n{emails['Lena']} at 10:00:00 for Maya"   # a report alone:
            s.timing(types.SimpleNamespace(duration_ms=2400, duration_api_ms=1900))                                       # not an exchange
            # a turn answered in a teammate's room (visits): its stamps are this room's last line, long before
            s.to, s.ask = types.SimpleNamespace(), lambda text: asyncio.sleep(0)
            await s.send(f"10:20:00 Lena: Lotus, what's on Maya's calendar? Send it to {emails['Maya']}")
            r.t_spoke = None
            s.timing(types.SimpleNamespace(duration_ms=3100, duration_api_ms=2500)); s.to = None
            await r.on_end()                                                                # conversation
            async def stopped(parts, **kw): return "stopped"
            r.speak = stopped
            say = next(t for t in s.tools if t.name == "say")
            s.answering = "Lena"; await say.handler({"text": f"Lena, I sent it to {emails['Lena']}.", "about": "the Globex deck"})
            r.owing.cancel(); s.answering = None
            r.looked = True; await say.handler({"text": "Maya, your Globex call is at three."})
            r.looked = False; await say.handler({"text": "Theo, the offsite is booked."})
            # replies nobody heard: to a room that's gone; on a phone that plays no sound, owed to who asked, and not again each time
            # it's tried; one first unheard as it's paid; and one that turns out to have been played
            r.owed, results = (), ["gone", "unheard", "unheard", "said"]
            async def unheard(parts, **kw):
                if results[0] == "unheard": parts.miss = types.SimpleNamespace(at=time.time(), late=lambda: False)   # its board.Speaker
                return results.pop(0)
            r.speak, r.session.announce, r.spoke_on = unheard, lambda text, parts=None, **kw: unheard(parts), "Maya's iPhone"
            await say.handler({"text": "Maya, your Globex call is at three."})
            with mock.patch.multiple(listener, OWED_PAUSE_S=0.0, UNHEARD_AGAIN_S=(0.01, 0.01)):
                r.session.idle_turn, r.speaking, r.voice_at = True, False, 0.0; r.pending = []; s.answering = "Lena"
                await say.handler({"text": f"Lena, I sent it to {emails['Lena']}."}); await until(lambda: len(results) < 2)
                r.owing.cancel(); r.owing, r.owed = None, (); results[:] = ["unheard", "unheard", "said"]; s.answering = None
                r.owe("Theo", "the offsite", "It's booked for Friday."); await until(lambda: not r.owed)
            late = listener.Owed("Lena", None, "Lena, it's done."); r.heard_late(late)
            # workers: the claude program's (FollowUps) and the Agent SDK's
            b = Brain(os.path.join(d, "l.jsonl"), r, None, os.path.join(d, "sid")); b.follow_ups(); b.tell = lambda note: asyncio.sleep(0)
            b.delegate({"description": "Email Lena the Globex deck", "brief": f"Send {emails['Lena']} the deck Maya made"})
            await asyncio.gather(*b.workers.values())
            async def stream():
                yield AssistantMessage([ToolUseBlock("tu1", "Agent", {"description": "Find Theo's Umbrella notes", "prompt": emails["Theo"]})], "opus")
                yield TaskStartedMessage("task_started", {}, "t1", "Find Theo's Umbrella notes", "u1", "s1", tool_use_id="tu1")
                yield TaskNotificationMessage("task_notification", {}, "t1", "completed", "/tmp/o", "Found them in Maya's drive", "u2", "s1", tool_use_id="tu1")
                yield TaskUpdatedMessage("task_updated", {}, "t1", {}, "completed")       # said twice: counted once
            s.client = types.SimpleNamespace(receive_messages=stream); s.ours = True
            await s.messages()
            # a turn stuck with a worker running, and one that never began
            f = FakeSession(tasks={"t9": f"Email {emails['Theo']} the notes (started 10:00)"})
            f.alive, f.sent_text, f.speech, f.client, f.pump = time.time() - 200, f"10:00:01 Maya: Lotus, email {emails['Theo']}", [], None, None
            await r.unstick(f)
            g = FakeSession(); g.idle_turn, g.ours, g.acted, g.t, g.sent_text = False, True, False, {"sent": time.time()}, "10:00:02 Theo: Lotus?"
            g.give_back = lambda text: None; r.session = g
            with mock.patch.object(listener, "FIRST_S", 0.01): r.watch_first(g); await asyncio.sleep(0.05)

        with mock.patch.object(listener.gate, "score", score), mock.patch.object(listener, "save_workers", lambda: None), \
                mock.patch.object(listener, "TURN", os.path.join(d, "turn.json")), mock.patch("builtins.print"):
            asyncio.run(go())
        recs = self.assertOnlyNumbers({"gate", "missed_request", "self_echo", "talked_over", "conversation", "turn", "interrupted",
                                       "worker", "freeze", "talkover_ignored", "own_voice", "unheard"})
        by = collections.defaultdict(list)
        for rec in recs: by[rec["e"]].append(rec["p"])
        self.assertEqual(sorted(p["how"] for p in by["missed_request"]), ["check", "repeat"])
        self.assertEqual([(p["room"], 10 <= p["lockout_left_s"] <= 12) for p in by["talkover_ignored"]], [("phone", True)])
        self.assertEqual([(p["words"], p["match"], p["aec"]) for p in by["self_echo"]], [(5, 1.0, True), (3, 0.667, True)])   # leaks
        self.assertEqual([(p["how"], p["match"], p["aec"], p["room"]) for p in by["own_voice"]],
                         [("kept", 23.44, True, "phone"), ("kept", 200.0, True, "phone"), ("stopped", 8.2, True, "phone")])
        self.assertEqual([(p["why"], p["owed"], p["room"]) for p in by["unheard"]],
                         [("gone", False, "phone"), ("unheard", True, "phone"), ("unheard", True, "phone"), ("late", True, "phone")])
        self.assertIs(by["conversation"][0]["aec"], True)
        self.assertEqual([p["how"] for p in by["interrupted"]], ["owed", "as_it_began", "talked_over"])
        self.assertEqual([(p["phase"], p["agent"], p["model"]) for p in by["worker"]],
                         [("started", "claude", "sonnet"), ("done", "claude", "sonnet"), ("started", "sdk", "opus"), ("done", "sdk", "opus")])
        self.assertEqual(sorted(p["what"] for p in by["freeze"]), ["brain_stalled", "brain_stuck"])
        self.assertEqual(by["freeze"][0]["workers"], 1)
        # Maya alone with her own phone: woken with no gate (Room.solo), so no scores. Theo's line ends that, and Jev
        # scores it: not woken by its own scores, though another line woke Lotus while it was scored.
        self.assertEqual([(g["woke"], g["named"], g["solo"], "addressed" in g, g["room"]) for g in by["gate"]],
                         [(True, True, True, False, "phone"), (False, False, False, True, "phone")])
        self.assertNotIn("lag_ms", by["gate"][0])
        self.assertTrue(400 <= by["gate"][1]["lag_ms"] < 5000, by["gate"][1])
        self.assertEqual(len(by["turn"]), 2)
        self.assertEqual({k: v for k, v in by["turn"][1].items() if k != "build"},
                         {"via": "visit", "sent": 0, "turn_ms": 3100, "api_ms": 2500, "brain": listener.BRAIN})   # timed from its send
        self.assertEqual((by["turn"][0]["outcome"], by["turn"][0]["audio"] > 2000, by["turn"][0]["brain"]), ("said", True, listener.BRAIN))
        self.assertEqual((by["conversation"][0]["lines"], by["conversation"][0]["woke"], by["conversation"][0]["turns"]), (5, 4, 1))

    def test_a_pages_echo_level(self):
        """room.js's "echo:<reply>:<room>" after a reply: the two levels in whole dBFS, the canceller, the room kind."""
        import board
        w = board.Wifi.__new__(board.Wifi); w.canceller, w.device = None, {"name": "Maya's iPhone", "kind": "phone"}
        with mock.patch("builtins.print"):
            w.page_says("aec:1"); w.page_says("echo:-38.6:-61.2"); w.page_says("echo:-300:5"); w.page_says("Maya's notes")
        self.assertEqual([(r["e"], r["p"]) for r in self.spool()],
                         [("echo_level", {"reply_db": -39, "room_db": -61, "aec": True, "room": "phone"}),
                          ("echo_level", {"reply_db": -120, "room_db": 0, "aec": True, "room": "phone"})])

    def test_bridge(self):
        """Rooms refused (a board's on, Lotus not answering, busy) and opened, by the device's kind only; a hung listen.py
        restarted, with how long rooms couldn't reach it and how many workers it took down."""
        import asyncio, time, types
        import relay_bridge, team
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "workers.json"), "w") as f:
            json.dump({"pid": 1, "workers": {"w1": f"Email {team.EMAILS['Lena']} the Globex deck (started 10:00)"}}, f)
        br = object.__new__(relay_bridge.Bridge)
        br.room = br.local = br.deaf_since = None; br.board_key, br.board_port = "k", 7860; br.restarted, br.status, br.board_seen, said = 0.0, os.path.join(d, "board-wifi.json"), 0.0, []
        async def noop(*a, **kw): pass
        async def say(m): said.append(m)
        busy, beating, answers = [True, False, False, False], [False, True], [OSError(), OSError(), "ws"]
        async def ws_connect(*a, **kw):
            a = answers.pop(0)
            if isinstance(a, Exception): raise a
            return a
        br.sync = br.close_local = br.to_lotus = br.pump = noop
        br.say, br.board_busy, br.beating = say, lambda: busy.pop(0), lambda: beating.pop(0) if beating else False
        br.http = types.SimpleNamespace(ws_connect=ws_connect)
        async def go():
            for _ in range(4): await br.open("r1", "Maya's iPhone", "phone")
            await asyncio.sleep(0)
        with mock.patch.object(relay_bridge, "log"): asyncio.run(go())
        self.assertEqual([m["type"] for m in said], ["refuse", "refuse", "refuse", "accept"])
        br.deaf_since, br.read_status, br.dump_stacks = time.time() - 90, lambda: {"pid": 4242}, lambda pid: None
        with mock.patch.object(relay_bridge, "is_listen", side_effect=[True, False, False]), mock.patch.object(relay_bridge.os, "kill"), \
                mock.patch.object(relay_bridge, "log"):
            br.restart_lotus()
        recs = self.assertOnlyNumbers({"room_failed", "room_opened", "freeze", "restart"})
        self.assertEqual([(r["e"], r["p"]) for r in recs],
                         [("room_failed", {"reason": "board", "room": "phone"}), ("room_failed", {"reason": "lotus", "room": "phone"}),
                          ("room_failed", {"reason": "busy", "room": "phone"}), ("room_opened", {"room": "phone"}),
                          ("freeze", {"what": "listener_hung", "seconds": 90, "workers": 1}), ("restart", {"why": "hung"})])


if __name__ == "__main__":
    unittest.main()
