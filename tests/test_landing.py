"""Replies that must land, the name on its own, a stuck turn, and the watchdog's open-turn check (the Nov 13 audit of the
R2 audio: logs/eval/ux-audit-20261113). Needs the Lotus venv; no model, board or network:

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, collections, concurrent.futures, json, os, signal, sys, tempfile, time, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "launchd"))
import listen, listener
from test_speed import room, FakeSession


def line(text, who="Maya", conv="c1"):
    return {"t": "2026-11-12T17:25:42", "who": who, "text": text, "conv": conv}


class MustLand(unittest.TestCase):
    def test_waits_past_the_usual_two_seconds_for_a_pause(self):
        r = room(); r.voice_at = time.time()
        async def go():
            async def talk():                                     # the room talks for 0.5 s, then stops
                t0 = time.time()
                while time.time() - t0 < 0.5: r.voice_at = time.time(); await asyncio.sleep(0.02)
            asyncio.create_task(talk())
            with mock.patch.object(listener, "WAIT_S", 0.2), mock.patch.object(listener, "MUST_PAUSE_S", 0.2):
                return await r.clear(), await r.clear("Maya")
        usual, must = asyncio.run(go())
        self.assertFalse(usual); self.assertTrue(must)
        self.assertGreaterEqual(r.t_clear, 400)                   # the retry's wait is added to the first

    def test_other_people_talking_meanwhile_dont_stop_it(self):
        r = room(); r.voice_at = time.time() - 5
        r.pending = [("Theo", "17:20:10 Theo: And the plants by the window need more water.")]
        self.assertFalse(asyncio.run(r.clear()))                  # the usual rule: a partner said more
        self.assertTrue(asyncio.run(r.clear("Maya")))

    def test_the_asker_saying_more_or_anyone_saying_its_name_does(self):
        r = room(); r.voice_at = time.time() - 5
        r.pending = [("Lena", "11:16:02 Lena: And then add a picture of the blue chair.")]
        self.assertFalse(asyncio.run(r.clear("lena")))           # still giving the task: one acknowledgement, at its end
        r.pending = [(None, "17:25:55 Unknown: Never mind, Lotus.")]
        self.assertFalse(asyncio.run(r.clear("Maya")))            # Opus hears that first
        r.pending = [(None, "[automated] Conversation c1 is over.")]
        self.assertTrue(asyncio.run(r.clear("Maya")))

    def test_an_asker_no_voiceprint_named_is_any_unnamed_voice(self):
        r = room(); r.voice_at = time.time() - 5
        r.pending = [(None, "11:16:02 Unknown: And then add a picture of the blue chair.")]
        self.assertFalse(asyncio.run(r.clear("Unknown")))         # as the model passes it when the line was Unknown's
        self.assertTrue(asyncio.run(r.clear("Maya")))

    def test_after_a_cut_off_it_waits_for_what_was_said_to_be_transcribed(self):
        r = room(); r.voice_at = time.time() - 0.8                # an utterance has just ended; short of the 1 s after a cut
        t0 = time.time(); self.assertTrue(asyncio.run(r.clear("Maya", cut=True)))
        self.assertGreaterEqual(time.time() - t0, 0.15)

    def test_after_a_cut_off_any_partners_words_go_to_opus_first(self):
        r = room(); r.voice_at = time.time() - 5
        r.pending = [("Lena", "09:10:30 Lena: Not now, we're in the middle of this.")]
        self.assertTrue(asyncio.run(r.clear("Maya")))             # held, then a pause: Lena's talk doesn't stop Maya's answer
        self.assertFalse(asyncio.run(r.clear("Maya", cut=True)))  # but said over Lotus, it's for Opus to judge
        r.pending = [(None, "18:40:20 Unknown: Tonight we look at the tallest bridge ever built.")]
        self.assertTrue(asyncio.run(r.clear("Maya", cut=True)))   # a video cut it off: it starts over

    def land(self, first, results, cut_after=0.0):
        r = room(); r.cut_after = cut_after; calls = []
        self.pieces, again = listener.Parts(), listener.Parts(); names = {id(self.pieces): "pieces"}
        def whole(text): names[id(again)] = ("whole", text); return again
        async def speak(parts, to=None, cut=False): calls.append((names[id(parts)], to, cut)); parts.miss = f"try {len(calls)}"; return results.pop(0)
        r.speak, r.whole = speak, whole
        with mock.patch("builtins.print"): return asyncio.run(r.land(first, self.pieces, "I'm here, Maya.", "Maya")), calls

    def test_a_held_reply_waits_for_the_next_pause_with_the_same_pieces(self):
        self.assertEqual(self.land("held", ["said"]), ("said", [("pieces", "Maya", False)]))
        self.assertEqual(self.land("held", ["held"])[0], "held")  # the room never paused: back to Opus

    def test_cut_off_as_it_began_it_starts_over(self):
        self.assertEqual(self.land("stopped", ["said"], cut_after=0.5), ("said", [(("whole", "I'm here, Maya."), "Maya", True)]))
        self.land("held", ["stopped", "unheard"], cut_after=0.5)
        self.assertEqual(self.pieces.miss, "try 2")                   # say looks at the last try, whichever pieces it was

    def test_cut_off_later_it_stays_stopped(self):
        self.assertEqual(self.land("stopped", [], cut_after=6.0), ("stopped", []))   # they heard it and interrupted

    def test_said_or_muted_is_left_alone(self):
        for heard in ("said", "muted", "on_call"): self.assertEqual(self.land(heard, []), (heard, []))


class NameAlone(unittest.TestCase):
    def go(self, r, lines, wait=0.0):
        async def run():
            with mock.patch("builtins.print"), mock.patch.object(listener, "NAME_S", 0.15):   # 3 s live
                for ln in lines: await r.on_line(ln)
                await asyncio.sleep(wait)
        asyncio.run(run())

    def room(self):
        r = room(); r.session = FakeSession(); r.gate_on = False; r.conv = "c1"; r.voice_at = time.time() - 5
        return r

    def test_the_name_waits_for_the_request(self):
        r = self.room(); r.voice_at = time.time()                 # they're still talking
        self.go(r, [line("Hey, Lotus.")])
        self.assertEqual(r.session.sent, []); self.assertGreater(r.name_hold, time.time())

    def test_the_request_goes_with_it(self):
        r = self.room(); r.voice_at = time.time()
        self.go(r, [line("Hey, Lotus."), line("Can you give me a quick rundown of the PRs that just shipped?")])
        self.assertEqual(len(r.session.sent), 1)
        self.assertIn("Hey, Lotus.", r.session.sent[0]); self.assertIn("quick rundown", r.session.sent[0])
        self.assertEqual(r.name_hold, 0.0)

    def test_another_partners_line_doesnt_end_the_wait(self):
        r = self.room(); r.voice_at = time.time()
        self.go(r, [line("Hey, Lotus.", who="Maya"), line("I kind of like the darkness.", who="Theo")])
        self.assertEqual(r.session.sent, [])                      # Maya's request is still to come
        self.go(r, [line("Put up a PR.", who="Maya")])
        self.assertEqual(len(r.session.sent), 1); self.assertIn("Put up a PR.", r.session.sent[0])

    def test_another_partner_talking_to_lotus_does_end_it(self):
        r = self.room(); r.voice_at = time.time()
        self.go(r, [line("Hey, Lotus.", who="Maya"), line("Lotus, is Northwind a YC company?", who="Theo")])
        self.assertEqual(len(r.session.sent), 1); self.assertIn("Northwind", r.session.sent[0])

    def test_nothing_follows_and_it_goes_alone_once_the_room_is_quiet(self):
        r = self.room()                                           # quiet for 5 s already
        self.go(r, [line("Lotus?")], wait=0.3)
        self.assertEqual(len(r.session.sent), 1); self.assertIn("Lotus?", r.session.sent[0])

    def test_only_the_name_counts(self):
        for text, bare in (("Hey, Lotus.", True), ("Okay Lotus", True), ("Lotus, can you see?", False), ("Thanks, Lotus.", False)):
            self.assertEqual(bool(listener.BARE.fullmatch(text)), bare, text)


class StuckTurn(unittest.TestCase):
    def stuck(self, r, s, opened):
        async def open_day(): opened.append(1); r.session = FakeSession()
        r.open_day = open_day
        async def run():
            with mock.patch("builtins.print"), mock.patch.object(listener, "save_workers"): await r.unstick(s)
        asyncio.run(run())

    def session(self):
        s = FakeSession(tasks={"t1": "Draft the Globex reply (started 11:16)"})
        s.idle_turn, s.alive, s.closing, s.sent_text = False, time.time() - 300, False, "11:20:40 Lena: Hey Lotus, how far along is the paint order?"
        return s

    def test_the_day_resumes_with_the_lines_and_the_lost_workers(self):
        r = room(); r.session = s = self.session(); opened = []
        r.pending = [("Lena", "11:39:28 Lena: Hey Lotus, are you there?")]
        self.stuck(r, s, opened)
        self.assertTrue(s.dead); self.assertEqual(opened, [1])
        sent = r.session.sent[0]
        self.assertIn("got nothing back from the model for 5 minutes", sent); self.assertIn("Draft the Globex reply", sent)
        self.assertLess(sent.index("how far along is the paint order"), sent.index("are you there?"))   # in the order said
        self.assertEqual(s.events[0][0], "stuck")

    def test_workers_that_are_programs_of_their_own_run_on(self):
        class Programs(listener.FollowUps, FakeSession): pass
        s = self.session(); s.__class__ = Programs
        r = room(); r.session = s
        with mock.patch.dict(listener.RUNNING, s.tasks, clear=True):
            self.stuck(r, s, [])
            self.assertEqual(list(listener.RUNNING), ["t1"])   # still holds off a restart, and a hosted machine's sleep
        self.assertIn("These are still running and will report here: Draft the Globex reply", r.session.sent[0])
        self.assertNotIn("start again", r.session.sent[0])     # or the work would be done twice

    def test_the_waiting_time_is_kept_across_a_restart_so_the_watchdog_pages(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(listener, "TURN", os.path.join(d, "turn.json")):
            s = object.__new__(listener.Session)
            s.speak, s.client, s.sidfile = room(), types.SimpleNamespace(query=mock.AsyncMock()), os.path.join(d, "sid")
            asyncio.run(s.send("first"))
            with open(listener.TURN) as f: first = json.load(f)["sent"]
            time.sleep(0.02); asyncio.run(s.send("again, after a restart"))
            with open(listener.TURN) as f: self.assertEqual(json.load(f)["sent"], first)

    def test_the_watch_only_fires_on_an_open_silent_turn(self):
        r = room(); hit = []
        async def unstick(s): hit.append(s); raise asyncio.CancelledError
        r.unstick = unstick
        async def watch(s):
            r.session = s
            with mock.patch.object(listener.asyncio, "sleep", mock.AsyncMock(side_effect=[None, asyncio.CancelledError])):
                try: await r.watch_turn()
                except asyncio.CancelledError: pass
        idle, busy, stuck, working = FakeSession(), FakeSession(), FakeSession(), FakeSession(tasks={"t1": "Research (started 12:00)"})
        busy.alive, busy.idle_turn = time.time(), False
        stuck.alive, stuck.idle_turn = time.time() - listener.STUCK_S - 1, False
        working.alive, working.idle_turn = stuck.alive, False     # a worker is running: three times as long before it's killed
        idle.alive = time.time() - 9999                           # long idle isn't stuck: no turn is open
        for s in (idle, busy, stuck, working): asyncio.run(watch(s))
        self.assertEqual(hit, [stuck])
        working.alive = time.time() - listener.STUCK_S * listener.STUCK_WORKERS - 1
        asyncio.run(watch(working)); self.assertEqual(hit, [stuck, working])

    def test_a_lock_that_never_frees_stops_lotus_for_launchd(self):
        r = room(); r.session = s = self.session()
        async def flush(): raise asyncio.TimeoutError             # what wait_for raises when flush can't get the lock
        r.flush = flush
        async def run():
            with mock.patch("builtins.print"), mock.patch.object(listener, "save_workers"), mock.patch.object(listener.os, "kill") as kill:
                await r.unstick(s); return kill
        kill = asyncio.run(run())
        kill.assert_called_once_with(os.getpid(), signal.SIGINT)
        self.assertIn("how far along is the paint order", r.pending[1][1])   # the lines are queued before anything can hang

    def test_unstick_doesnt_wait_for_the_lock_to_close_the_session(self):
        r = room(); r.session = s = self.session(); closed = []
        async def disconnect(): closed.append(r.lock.locked())
        s.client, s.pump = types.SimpleNamespace(disconnect=disconnect), types.SimpleNamespace(cancel=lambda: None)
        async def run():
            await r.lock.acquire()                                # a flush hung inside send holds it
            async def free(): await asyncio.sleep(0.05); r.session = FakeSession(); r.lock.release()   # closing the session frees it
            asyncio.create_task(free())
            with mock.patch("builtins.print"), mock.patch.object(listener, "save_workers"): await r.unstick(s)
        asyncio.run(run())
        self.assertEqual(closed, [True])                          # closed while the lock was still held
        self.assertIn("got nothing back from the model", r.session.sent[0])

    def test_a_session_that_dies_mid_turn_doesnt_leave_the_watchdog_a_turn(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(listener, "TURN", os.path.join(d, "turn.json")):
            s = object.__new__(listener.Session); s.closing, s.dead = False, False
            async def messages(): raise RuntimeError("the CLI went away")
            s.messages = messages
            open(listener.TURN, "w").close()
            with mock.patch("builtins.print"): asyncio.run(s.read())
            self.assertTrue(s.dead); self.assertFalse(os.path.exists(listener.TURN))


class Stalled(FakeSession):
    """A turn sent, and nothing back from the model yet."""
    def __init__(self, room):
        super().__init__(); self.room, self.restarts = room, 0
        self.t, self.ours, self.acted, self.idle_turn = {"sent": time.time()}, True, False, False
        self.sent_text = "21:25:54 Maya: Lotus, respond to me right now."
    def give_back(self, text): self.room.pending.insert(0, (None, text))
    async def restart(self): self.restarts += 1; self.acted = True


class StalledTurn(unittest.TestCase):
    def watch(self, s):
        async def go():
            with mock.patch.object(listener, "FIRST_S", 0.02), mock.patch("builtins.print"):
                s.room.watch_first(s); await asyncio.sleep(0.1)
        asyncio.run(go())

    def test_a_turn_with_nothing_back_is_stopped_and_sent_again_once(self):
        r = room(); r.session = s = Stalled(r)
        self.watch(s)
        self.assertEqual(s.restarts, 1); self.assertTrue(r.wake)
        self.assertEqual(r.pending, [(None, f"{listener.STALLED}\n21:25:54 Maya: Lotus, respond to me right now.")])
        self.assertEqual(s.events[0][0], "stalled")
        again = Stalled(r); r.session = again; again.sent_text = r.pending[0][1]   # the resend stalls too: left to watch_turn
        self.watch(again)
        self.assertEqual(again.restarts, 0)

    def test_a_turn_that_has_begun_or_been_replaced_is_left_alone(self):
        for change in ({"first_token": time.time()}, {"sent": time.time() + 1}):
            r = room(); r.session = s = Stalled(r)
            async def go():
                with mock.patch.object(listener, "FIRST_S", 0.05), mock.patch("builtins.print"):
                    r.watch_first(s); s.t.update(change); await asyncio.sleep(0.15)
            asyncio.run(go())
            self.assertEqual((s.restarts, r.pending), (0, []))


class WatchdogAnswering(unittest.TestCase):
    def test_an_open_turn_pages_after_five_minutes(self):
        import watchdog
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "turn.json")
            with mock.patch.object(watchdog, "TURN", path):
                self.assertTrue(watchdog.answering(1000)[0])      # no turn open
                with open(path, "w") as f: json.dump({"sent": 1000}, f)
                self.assertTrue(watchdog.answering(1100)[0])
                ok, why, grace = watchdog.answering(1000 + 6 * 60)
        self.assertFalse(ok); self.assertEqual(grace, 0); self.assertIn("no answer from Opus for 6 min", why)


class Ghosts(unittest.TestCase):
    def lines(self, texts, name=None):
        lis = object.__new__(listen.Listener)
        lis.transcribe = lambda w: {"segments": [{"text": t, "start": 0.0, "end": 1.0} for t in texts]}
        lis.spk = types.SimpleNamespace(identify=lambda v: {"name": name})
        import numpy as np
        return [ln["text"] for ln in lis.lines(np.zeros(16000, np.int16), np.zeros(16000, np.int16))]

    def test_a_lone_thank_you_from_no_known_voice_is_dropped(self):
        self.assertEqual(self.lines([" Thank you."]), [])
        self.assertEqual(self.lines([" Thanks for watching!"]), [])

    def test_nothing_kept_doesnt_stamp_the_timing_log(self):
        lis = object.__new__(listen.Listener); stamps, got = [], []
        lis.room = types.SimpleNamespace(stamp=stamps.append); lis.line = lambda start, ln, device=None, over=None, alone=True: got.append(ln)
        lis.t_heard = 100.0
        done = lambda lines: (f := concurrent.futures.Future(), f.set_result(lines))[0]
        lis.queued = collections.deque([(0, 200.0, done([]), None, {}), (0, 300.0, done([{"text": "Lotus?"}]), None, {})])
        lis.hand_over()
        self.assertEqual(len(stamps), 1); self.assertEqual(stamps[0]["pause"], 300.0); self.assertEqual(len(got), 1)

    def test_real_thanks_are_kept(self):
        self.assertEqual(self.lines([" Thank you."], name="Lena"), ["Thank you."])               # a partner said it
        self.assertEqual(self.lines([" Thank you, Lotus."]), ["Thank you, Lotus."])
        self.assertEqual(len(self.lines([" Okay, that works.", " Thank you."])), 2)               # part of something said


if __name__ == "__main__":
    unittest.main()
