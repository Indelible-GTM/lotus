"""A reply is "said" only if the room could hear it. On a phone on Dec 3, 15 replies were cut off and 10 of them were
recorded as said within a second or so of starting, though they needed 5-23 s: the pieces a talk-over skips have no audio
in them, and Voice.play looked at `stop` only with audio in hand. A socket lost mid-reply came back "said" too. Through
the real Voice, Room.speak and board.Wifi, with a made-up voice model. No model, board or network:

    .venv/bin/python -m unittest tests.test_unheard
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, concurrent.futures, json, os, shutil, subprocess, sys, tempfile, threading, time, types, unittest
from unittest import mock

import aiohttp
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import board, listener, visits
from test_board_pcm import board_stop, free_port
from test_owed import Session, until
from test_speed import FakeSession, room

SR, CHUNK = 24000, 0.08
PIECES = "The first piece of it. And here is the second piece. And this one is the third piece."
FAST = dict(OWED_PAUSE_S=0.1, PAUSE_S=0.05)


def voice(wifi, secs=0.4, wait=0.0):
    """listener.Voice on `wifi` with a model that makes `secs` of sound a piece, `wait` s before each chunk."""
    v = object.__new__(listener.Voice)
    v.board, v.sr, v.state, v.hosted, v.dev, v.loud, v.sd = wifi, SR, None, None, None, None, None
    v.made, v.stop, v.gen, v.t_audio, v.t_first = concurrent.futures.ThreadPoolExecutor(1), threading.Event(), 0, None, None
    def stream(state, piece, stop=None):
        for _ in range(round(secs / CHUNK)):
            time.sleep(wait); yield types.SimpleNamespace(numpy=lambda: np.full(int(SR * CHUNK), 0.1, np.float32))
    v.model = types.SimpleNamespace(generate_audio_stream=stream)
    return v


class Page:
    """A room page's socket to board.Wifi: the frames of Lotus's voice it got, and the notes. With `plays`, it says how
    much of that voice its speaker has played, as room.js does, or (plays=False) that it has played none of it. `lag`: its
    counts take this many seconds to arrive."""
    def __init__(self, port, name="My phone", plays=None, lag=0.0):
        self.port, self.name, self.plays, self.lag, self.frames, self.texts = port, name, plays, lag, 0, []

    async def __aenter__(self):
        self.http = aiohttp.ClientSession()
        self.ws = await self.http.ws_connect(f"http://127.0.0.1:{self.port}/board",
                                             params={"key": "k", "device": self.name, "kind": "phone"})
        await self.ws.send_str("codec:pcm")
        if self.plays is not None: await self.ws.send_str("played:0")
        self.reader = asyncio.ensure_future(self.read())
        await asyncio.sleep(0.1)
        return self

    async def read(self):
        async for m in self.ws:
            if m.type == aiohttp.WSMsgType.TEXT: self.texts.append(m.data); continue
            self.frames += 1
            if self.plays and self.lag: asyncio.get_running_loop().call_later(self.lag, self.late, self.frames * 20)
            elif self.plays: await self.ws.send_str(f"played:{self.frames * 20}")

    def late(self, ms):
        if not self.ws.closed: asyncio.ensure_future(self.ws.send_str(f"played:{ms}"))

    async def __aexit__(self, *a):
        self.reader.cancel(); await self.ws.close(); await self.http.close()


class Wifi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        patches = [mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "k"}), mock.patch.object(board, "status", lambda *a: None),
                   mock.patch.object(board, "led_inputs", lambda now=None: {"mute": None, "work": False, "trouble": False}),
                   mock.patch("builtins.print"), mock.patch.multiple(listener, **FAST)]
        for p in patches: p.start(); cls.addClassCleanup(p.stop)
        cls.wifi = board.Wifi(cls.port)
        cls.addClassCleanup(board_stop, cls.wifi)

    def room(self, **kw):
        r = room(); r.mouth, r.session, r.team = voice(self.wifi, **kw), FakeSession(), None
        r.session.t = {}; r.loop = types.SimpleNamespace(call_soon_threadsafe=lambda f, *a: f(*a))
        r.owed, r.owing = (), None
        return r


class Speak(Wifi):
    def test_cut_off_before_its_first_audio_is_stopped(self):
        """Dec 3, 16:52:10: someone was talking as it began, nothing had been made yet, and it was recorded as said."""
        r = self.room(wait=0.15)
        async def go():
            async with Page(self.port) as p:
                t = asyncio.ensure_future(r.speak(r.whole(PIECES)))
                await until(lambda: r.speaking); r.talked_over(look=True)
                return await t, p.frames
        self.assertEqual(asyncio.run(go()), ("stopped", 0))

    def test_cut_off_between_its_pieces_is_stopped(self):
        """The first piece is all sent (up to 1.2 s ahead of the speaker) and the rest is still being made."""
        r = self.room(wait=0.0); make = r.mouth.model.generate_audio_stream; ready = threading.Event()
        def slow(state, piece, stop=None):
            if "second" in piece: ready.wait(5)
            yield from make(state, piece)
        r.mouth.model.generate_audio_stream = slow
        async def go():
            async with Page(self.port) as p:
                t = asyncio.ensure_future(r.speak(r.whole(PIECES)))
                await until(lambda: p.frames >= 18); r.talked_over(); ready.set()
                heard = await t; await asyncio.sleep(0.1)
                return heard, "flush" in p.texts
        self.assertEqual(asyncio.run(go()), ("stopped", True))

    def test_cutting_one_reply_off_leaves_the_next_whole(self):
        """Two replies in a turn: the first is talked over (a cough) or held, the second was waiting behind it."""
        r = self.room(wait=0.02)
        async def go():
            async with Page(self.port) as p:
                first = asyncio.ensure_future(r.speak(r.whole(PIECES)))
                await until(lambda: r.speaking)
                second = asyncio.ensure_future(r.speak(r.whole("The second reply.")))
                r.talked_over()
                one, before = await first, p.frames
                two = await second; await asyncio.sleep(0.1)
                return one, two, p.frames - before
        one, two, frames = asyncio.run(go())
        self.assertEqual((one, two), ("stopped", "said")); self.assertGreaterEqual(frames, 18)

    def test_no_sound_made_is_not_said(self):
        r = self.room(); r.mouth.model.generate_audio_stream = lambda state, piece, stop=None: iter(())
        async def go():
            async with Page(self.port): return await r.speak(r.whole("Hello there."))
        self.assertEqual(asyncio.run(go()), "unheard")

    def test_the_page_going_mid_reply_is_unheard_and_the_rest_isnt_played_to_the_next(self):
        """A phone that locks closes its socket (room.js, visibilitychange)."""
        r = self.room(secs=3)
        async def go():
            async with Page(self.port) as p:
                t = asyncio.ensure_future(r.speak(r.whole("A long answer, all in one piece.")))
                await until(lambda: p.frames > 5)
            heard = await asyncio.wait_for(t, 2)      # and at once, not once the rest has been made and thrown away
            async with Page(self.port) as p:
                await asyncio.sleep(0.4); return heard, p.frames
        self.assertEqual(asyncio.run(go()), ("unheard", 0))

    def test_another_device_taking_over_mid_reply_is_unheard(self):
        r = self.room(secs=3)
        async def go():
            async with Page(self.port) as p:
                t = asyncio.ensure_future(r.speak(r.whole("A long answer, all in one piece.")))
                await until(lambda: p.frames > 5)
                async with Page(self.port, "My Mac") as q:
                    heard = await asyncio.wait_for(t, 2); await asyncio.sleep(0.3)
                    return heard, q.frames
        self.assertEqual(asyncio.run(go()), ("unheard", 0))     # not the second half of a sentence: it's owed, whole
        self.assertEqual(r.spoke_on, "My phone"); self.assertTrue(r.parts.cut)

    def test_played_to_the_end_is_said(self):
        r = self.room()
        async def go():
            async with Page(self.port) as p: return await r.speak(r.whole(PIECES)), p.frames
        heard, frames = asyncio.run(go())
        self.assertEqual(heard, "said"); self.assertGreaterEqual(frames, 55)


class Played(Wifi):
    """A page says how much of Lotus's voice its speaker has played ("played:<ms>")."""
    def say(self, plays, then=None, secs=1.0):
        r = self.room(secs=secs)
        async def go():
            async with Page(self.port, plays=plays) as p:
                t, t0 = asyncio.ensure_future(r.speak(r.whole("An answer in one piece."))), time.time()
                if then: await then(r, p)
                heard = await t; took = time.time() - t0
                await asyncio.sleep(0.1)
                return heard, took, "flush" in p.texts
        return asyncio.run(go())

    def test_a_page_that_plays_it_has_heard_it_with_no_added_wait(self):
        heard, took, flushed = self.say(True)
        self.assertEqual((heard, flushed), ("said", False)); self.assertLess(took, 2.4)   # PLAYED_S is 2.5: it didn't wait it out

    def test_a_page_that_gets_it_and_plays_nothing_hasnt(self):
        """Its output was suspended, or its decoder failed: every frame arrives, the socket is fine, and nobody hears it."""
        with mock.patch.object(board, "PLAYED_S", 0.3): self.assertEqual(self.say(False)[::2], ("unheard", True))

    def test_a_long_reply_to_a_silent_page_stops_early(self):
        with mock.patch.multiple(board, SILENT_S=0.5):
            heard, took, flushed = self.say(False, secs=6.0)
        self.assertEqual((heard, flushed), ("unheard", True)); self.assertLess(took, 4)

    def counts(self, secs, pace, then=None, **limits):
        """A reply to a page that plays it all, its counts sent as pace(p) says: the outcome, and whether it was flushed."""
        async def paced(r, p):
            p.task = asyncio.ensure_future(pace(p))
            if then: await then(r, p)
        with mock.patch.multiple(board, **limits): heard, _, flushed = self.say(False, paced, secs=secs)
        return heard, flushed

    def test_counts_that_start_late_dont_cut_off_a_reply_thats_playing(self):
        """The phone's uplink froze as a long reply began, and recovered."""
        async def pace(p):
            await asyncio.sleep(1.2)
            while True: await p.ws.send_str(f"played:{p.frames * 20}"); await asyncio.sleep(0.1)
        self.assertEqual(self.counts(2.4, pace, PLAYED_S=0.3, LEAD=0.2), ("said", False))

    def test_a_page_still_playing_after_a_stutter_is_waited_for(self):
        """The downlink froze mid-reply and caught up: the page is behind Lotus's clock, its counts still climbing."""
        async def pace(p):
            for ms in range(0, 3100, 100): await p.ws.send_str(f"played:{ms}"); await asyncio.sleep(0.2)   # half speed
        self.assertEqual(self.counts(3.04, pace, PLAYED_S=0.5), ("said", False))

    def test_someone_speaking_over_the_end_of_a_short_reply_doesnt_get_it_again(self):
        """"Done.": the page played it all, its count was still on its way."""
        async def pace(p):
            await until(lambda: p.frames >= 30); await asyncio.sleep(0.85); await p.ws.send_str("played:640")
        async def over(r, p): await until(lambda: p.frames >= 30); await asyncio.sleep(0.4); r.talked_over()
        self.assertEqual(self.counts(0.64, pace, over, PLAYED_S=2.5), ("said", False))

    def test_late_counts_arent_taken_for_sound_coming_back(self):
        """They'd skip the wait before an answer is tried again, so one that was heard was said every few seconds."""
        w = types.SimpleNamespace(played=0, raw=0, sound_at=0.0)
        says = lambda t: board.Wifi.page_says(w, t)
        says("played:250"); says("played:500"); self.assertEqual((w.played, w.sound_at), (500, 0.0))
        says("played:500"); self.assertGreater(w.sound_at, 0)      # room.js's sound(): the same count again

    def test_hello_said_to_a_silent_page_isnt_taken_for_having_heard(self):
        async def hello(r, p):
            await until(lambda: p.frames >= 45); await asyncio.sleep(1.5); r.talked_over()
        self.assertEqual(self.say(False, hello)[0], "stopped")

    def test_a_page_from_before_this_is_timed_as_a_board_is(self):
        self.assertEqual(self.say(None)[0], "said")

    def test_a_page_that_was_silent_hears_it_once_its_sound_is_back(self):
        r = self.room(secs=0.6)
        async def go():
            r.session.announce = types.MethodType(listener.Session.announce, r.session)
            async with Page(self.port, plays=False) as p:
                r.owe("Maya", "the leads", "Seventeen.")
                await until(lambda: r.owed and r.owed[0].tries == 1, 5)
                tries, shown = r.owed[0].tries, any('"owed"' in x and "Seventeen" in x for x in p.texts)
                await asyncio.sleep(1.1); self.assertTrue(r.owed)           # still silent: not tried again for a minute
                p.plays, p.frames = True, 0; await p.ws.send_str("played:0")   # they tapped the page: room.js's sound()
                await until(lambda: not r.owed, 5)
                return tries, shown, r.owed
        with mock.patch.object(board, "PLAYED_S", 0.2), mock.patch.object(listener, "UNHEARD_AGAIN_S", (60, 300)):
            self.assertEqual(asyncio.run(go()), (1, True, ()))


    def test_a_page_whose_count_jumps_about_is_given_up_on(self):
        """It kept Lotus "speaking" for as long as it went on: any change restarted the wait."""
        async def pace(p):
            while True:
                for ms in (0, 1): await p.ws.send_str(f"played:{ms}"); await asyncio.sleep(0.1)
        async def soon(r, p):
            await until(lambda: p.frames >= 25); await until(lambda: not r.speaking, 4); self.assertFalse(r.speaking)
        self.assertEqual(self.counts(0.8, pace, soon, PLAYED_S=0.5, END_S=0.8), ("unheard", True))

    def test_a_page_whose_first_count_comes_as_lotus_speaks_is_still_checked(self):
        """Back mid-try, Lotus tries again before the page has said "played:0": it had nothing to compare with, and said it was heard."""
        r = self.room(secs=1.0)
        async def go():
            async with Page(self.port) as p:
                t = asyncio.ensure_future(r.speak(r.whole("An answer in one piece.")))
                await until(lambda: p.frames > 5); await p.ws.send_str("played:700")     # its count so far: it plays none of this
                return await t
        with mock.patch.object(board, "PLAYED_S", 0.3): self.assertEqual(asyncio.run(go()), "unheard")

    def speaker(self, dev, sent_ms):
        s = board.Speaker(dev, SR, threading.Event()); s.sent, s.whole, s.heard = sent_ms * board.SR // 1000, True, False
        return s

    def test_late_counts_must_cover_all_of_it(self):
        """It was given up on and the rest dropped from the page: its count can't be a second short, as one still playing can."""
        dev = types.SimpleNamespace(ws=object(), played=0, last=None); s = self.speaker(dev, 2000)
        dev.played = 1260; self.assertFalse(s.late())
        dev.played = 1980; self.assertTrue(s.late())

    def test_an_earlier_replys_counts_dont_pay_for_the_next(self):
        dev = types.SimpleNamespace(ws=object(), played=0, last=None)
        self.speaker(dev, 2400); b = self.speaker(dev, 1000)          # the first one's counts are still on their way
        dev.played = 2400; self.assertFalse(b.late())
        dev.played = 3400; self.assertTrue(b.late())

    def test_tries_that_werent_played_dont_put_off_one_that_was(self):
        """Tapped after several silent tries: each had raised what the next one's count had to reach, so it was said again and again."""
        dev = types.SimpleNamespace(ws=object(), played=0, last=None)
        for _ in range(4): self.speaker(dev, 2400)                    # none of them played
        self.speaker(dev, 2400); dev.played = 2400                    # then one was, its counts late
        last = self.speaker(dev, 2400); dev.played = 4800
        self.assertTrue(last.late())

    def test_a_talked_over_replys_counts_dont_pay_for_the_next(self):
        dev = types.SimpleNamespace(ws=object(), played=0, last=None)
        a = self.speaker(dev, 1000); a.whole, a.heard = False, True   # stopped 1 s in: Speaker.heard is only about the page
        b = self.speaker(dev, 640)
        dev.played = 1000; self.assertFalse(b.late())

    def test_a_device_replaced_as_late_counts_are_looked_at_doesnt_pay(self):
        class Dev:   # Wifi's thread swaps the socket between two looks at the count
            ws, last, looks = 1, None, 0
            @property
            def played(self):
                self.looks += 1
                if self.looks > 2: self.ws = 2; return None
                return 1000 if self.looks == 2 else 0   # half of it played
        self.assertFalse(self.speaker(Dev(), 2000).late())

    def test_a_count_that_goes_down_starts_again_from_there(self):
        """A device that takes over: the last one's count can still land on its socket, then its own from 0."""
        w = types.SimpleNamespace(played=None, raw=None, sound_at=0.0, last=None)
        says = lambda n: (board.Wifi.page_says(w, f"played:{n}"), w.played)[1]
        self.assertEqual([says(n) for n in (50000, 0, 250, 1000, 1000)], [50000, 50000, 50250, 51000, 51000])
        self.assertGreater(w.sound_at, 0)


class RoomPage(unittest.TestCase):
    """room/ in node: what the page's speaker says it played, and what it does when the browser stops its sound."""
    def node(self, code):
        r = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr); return json.loads(r.stdout)

    def read(self, name):
        with open(os.path.join(ROOT, "room", name)) as f: return f.read()

    def worklet(self, code):
        """`code` in node with play-worklet.js running as P, and what it tells the page in `told`."""
        return self.node("""
            const sampleRate = 48000; let P; const told = [];
            class AudioWorkletProcessor { constructor() { this.port = {postMessage: (m) => told.push(m)}; } }
            const registerProcessor = (n, c) => { P = new c(); };
            """ + self.read("play-worklet.js") + code)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_speaker_counts_only_what_it_played(self):
        out = self.worklet("""
            const give = (s) => P.port.onmessage({data: {samples: new Float32Array(16000 * s).fill(0.1).buffer, rate: 16000}});
            const run = (s) => { for (let i = 0; i < s * sampleRate / 128; i++) P.process(null, [[new Float32Array(128), new Float32Array(128)]]); };
            const last = () => Math.max(0, ...told.filter((m) => "played" in m).map((m) => m.played));
            const out = []; give(1); out.push(last());           // queued, the output suspended: nothing played
            run(0.6); out.push(last()); run(1); out.push(last());
            out.push(told.every((m) => typeof m.playing === "boolean"), told.slice(1, 4).map((m) => m.playing));   // what an older room.js reads
            give(1); run(0.3); P.port.onmessage({data: {flush: true}}); run(1); out.push(last());   // talked over 0.3 s in
            console.log(JSON.stringify(out));""")
        self.assertEqual(out[0], 0); self.assertAlmostEqual(out[1], 500, delta=30)
        self.assertAlmostEqual(out[2], 1000, delta=10); self.assertEqual(out[3:5], [True, [True] * 3])
        self.assertAlmostEqual(out[5], 1300, delta=10)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_speaker_holds_all_thats_sent_before_lotus_gives_up(self):
        """Its sound back just before SILENT_S: the opening must still be there, or the rest counts as the whole."""
        out = self.worklet("""
            for (let i = 1; i <= SENT * 50; i++) P.port.onmessage({data: {samples: new Float32Array(960).fill(i).buffer, rate: 48000}});
            const out = new Float32Array(1280); P.process(null, [[out]]);
            console.log(JSON.stringify([out[1000], P.queued / sampleRate]));"""
            .replace("SENT", str(board.SILENT_S + board.LEAD + 0.5)))
        self.assertLess(out[0], 3)      # the 2nd frame sent, not one from a second on

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_sound_the_browser_stopped_is_asked_for_back_and_the_page_says_so(self):
        js = self.read("room.js")
        code = js[js.index("const silent = "):js.index("function setupCodec()")] + js[js.index("function status() {"):js.index("function connect(")]
        out = self.node("""
            const asked = [], ctx = (n, state) => ({state, resume() { asked.push(n); return Promise.resolve(); }});
            const S = {want: true, ready: true, led: "idle", micCtx: ctx("mic", "running"), playCtx: ctx("play", "interrupted")}, LED_WORDS = {idle: "Listening"}, MUTED = "";
            let shown; const show = (s) => { shown = s; }, say = show, sent = [], send = (m) => sent.push(m); S.played = 700;
            CODE
            const out = []; sound(); out.push(shown, [...asked]);
            S.playCtx.state = "running"; sound(); out.push(shown, asked.length);
            out.push(sent);
            S.playCtx = null; S.ready = false; S.said = ["Session ended"]; sound(); out.push(shown, sent.length);   // closed
            console.log(JSON.stringify(out));""".replace("CODE", code))
        self.assertEqual(out, ["Tap to hear Lotus", ["play"], "Listening", 1, ["played:700"], "Session ended", 1])
        self.assertIn("S.playCtx.onstatechange = sound;", js)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_with_an_older_worklet_from_the_cache_the_page_says_nothing_of_what_it_played(self):
        js = self.read("room.js")
        hears = js[js.index("    S.played = null;\n"):js.index("    S.playCtx.onstatechange = sound;")]
        out = self.node("""
            const S = {want: true, ready: true, playCtx: {state: "running"}, play: {port: {}}}, sent = [], send = (m) => sent.push(m), status = () => {}, onPlaying = () => {};
            HEARS
            CODE
            const out = [], ready = () => { READY }; ready();
            for (const playing of [true, false]) S.play.port.onmessage({data: {playing}});   // all an older one says
            sound(); out.push([...sent]);
            S.play.port.onmessage({data: {played: 0}}); ready(); S.play.port.onmessage({data: {played: 250}}); out.push(sent);
            console.log(JSON.stringify(out));""".replace("HEARS", hears)
            .replace("CODE", js[js.index("const silent = "):js.index("function setupCodec()")])
            .replace("READY", "tellPlayed();"))
        self.assertEqual(out, [[], ["played:0", "played:0", "played:250"]])
        self.assertIn('"aec:0"); tellPlayed();', js); self.assertNotIn("played: 0", js)


class Owed(Wifi):
    """Through the say tool: what the room didn't hear is owed, shown on the page and said again."""
    def asked(self, r):
        d = tempfile.mkdtemp(); s = Session(os.path.join(d, "l.jsonl"), r, None, os.path.join(d, "sid"))
        s.answering, s.idle_turn, r.session = "Maya", False, s
        return s, next(t for t in s.tools if t.name == "say").handler

    def kinds(self, s):
        with open(s.out) as f: return [json.loads(l)["kind"] for l in f]

    def test_dec3_cut_as_it_began_then_said_once_nobody_had_said_anything(self):
        r = self.room(wait=0.1)
        async def go():
            s, say = self.asked(r)
            async with Page(self.port) as p:
                t = asyncio.ensure_future(say({"text": PIECES}))
                await until(lambda: r.speaking); r.talked_over(look=True)
                told = (await t)["content"][0]["text"]
                self.assertEqual([o.text for o in r.owed], [PIECES])
                await until(lambda: any('"owed"' in x and "second piece" in x for x in p.texts))
                self.assertTrue(any('"owed"' in x and "second piece" in x for x in p.texts))      # the page shows it
                s.idle_turn = True                                  # a cough: no line came of it, so the model has no turn to hear
                r.mouth.model = voice(self.wifi).model
                with mock.patch.object(listener, "CUT_QUIET_S", 0.3): await until(lambda: not r.owed, 6)
                return told, r.owed, p.frames, self.kinds(s)
        told, owed, frames, kinds = asyncio.run(go())
        self.assertTrue(told.startswith("Stopped:"), told)
        self.assertEqual(owed, ()); self.assertGreaterEqual(frames, 55)
        self.assertEqual([k for k in kinds if k in ("stopped", "say")], ["stopped", "say"])

    def test_a_phone_that_locked_mid_reply_hears_it_when_its_back(self):
        """Back within OWED_MAX_S on the person's own device: said, though the conversation it was asked in has ended."""
        r = self.room(secs=0.8); r.conv = "c1"
        async def go():
            s, say = self.asked(r)
            async with Page(self.port) as p:
                t = asyncio.ensure_future(say({"text": "A long answer, all in one piece."}))
                await until(lambda: p.frames > 5)
            told = (await t)["content"][0]["text"]
            s.idle_turn, r.conv = True, None
            async with Page(self.port) as p:
                await until(lambda: not r.owed, 6)
                return told, r.owed, p.frames, r.pending
        told, owed, frames, pending = asyncio.run(go())
        self.assertTrue(told.startswith("Not said yet:"), told)
        self.assertEqual(owed, ()); self.assertGreaterEqual(frames, 38)
        self.assertIn("At a pause, by itself", pending[-1][1])

    def test_heard_on_a_slow_connection_it_isnt_said_again(self):
        """Its counts land after Lotus has given up on it: it was played, so it's paid, on the page and to the model too."""
        r = self.room(secs=0.64); r.conv = "c1"
        async def go():
            s, say = self.asked(r)
            async with Page(self.port, plays=True, lag=2.0) as p:
                told = (await say({"text": "It's on Friday."}))["content"][0]["text"]
                s.idle_turn = True; self.assertEqual(len(r.owed), 1)
                await until(lambda: not r.owed, 5); await asyncio.sleep(0.5)
                return told, r.owed, p.frames, r.pending, self.kinds(s), [x for x in p.texts if '"owed"' in x][-1]
        with mock.patch.object(board, "PLAYED_S", 0.3): told, owed, frames, pending, kinds, card = asyncio.run(go())
        self.assertTrue(told.startswith("Not said yet:"), told); self.assertEqual(owed, ())
        self.assertLess(frames, 40)                                     # once
        self.assertIn("heard by Maya after all", pending[-1][1]); self.assertIn("It's on Friday.", pending[-1][1])
        self.assertEqual(kinds, ["gone_say", "say"]); self.assertEqual(json.loads(card)["text"], "")

    def test_heard_late_behind_another_owed_answer_its_paid_too(self):
        r = self.room(); r.conv = "c1"
        async def go():
            async with Page(self.port):
                r.voice_at = time.time() + 9                          # they're talking: the first waits for a pause
                r.owe("Maya", None, "It's on Friday.")
                r.owe("Lena", None, "Seventeen.", miss=types.SimpleNamespace(late=lambda: True, at=0.0))
                await until(lambda: len(r.owed) == 1, 2); return [o.text for o in r.owed]
        self.assertEqual(asyncio.run(go()), ["It's on Friday."])

    def test_late_counts_pay_only_for_a_reply_that_was_all_sent_and_is_the_last(self):
        r = self.room(secs=0.64)
        async def go(secs, again):
            r.mouth = voice(self.wifi, secs=secs)
            async with Page(self.port, plays=True, lag=1.5) as p:
                parts = r.whole("An answer in one piece."); heard = await r.speak(parts); miss = parts.miss
                if again: p.lag = 0; r.mouth = voice(self.wifi, secs=0.4); await r.speak(r.whole("Another reply, after it."))
                await until(miss.played); self.assertTrue(miss.played()); await asyncio.sleep(0.3)   # its counts landed
                return heard, miss.late()
        with mock.patch.multiple(board, PLAYED_S=0.3, SILENT_S=0.6):
            self.assertEqual(asyncio.run(go(0.64, False)), ("unheard", True))
            self.assertEqual(asyncio.run(go(6.0, False)), ("unheard", False))   # given up on mid-reply: its end was never sent
            self.assertEqual(asyncio.run(go(0.64, True)), ("unheard", False))   # the counts may be the next reply's

    def test_each_of_two_replies_in_a_turn_keeps_its_own_try(self):
        """The second starts before the first's say call has looked: it cleared what would show the first was heard."""
        r = self.room(secs=0.64); r.conv = "c1"
        async def go():
            s, say = self.asked(r)
            async with Page(self.port, plays=False):
                await asyncio.gather(say({"text": "It's on Friday."}), say({"text": "Seventeen."}))
                return [(o.text, o.tries, o.miss) for o in r.owed]
        with mock.patch.object(board, "PLAYED_S", 0.3): got = asyncio.run(go())
        self.assertEqual([x[:2] for x in got], [("It's on Friday.", 1), ("Seventeen.", 1)])
        self.assertEqual([type(x[2]) for x in got], [board.Speaker] * 2); self.assertIsNot(got[0][2], got[1][2])

    def test_a_phone_back_while_it_was_being_tried_hears_it_at_once(self):
        r = self.room(secs=0.6); r.conv = "c1"
        async def go():
            r.session.announce = types.MethodType(listener.Session.announce, r.session)
            async with Page(self.port, plays=False) as p:
                r.owe("Maya", None, "Seventeen."); r.owed[0].tries = 5     # the next wait would be minutes
                await until(lambda: p.frames > 5)
                async with Page(self.port, plays=True):
                    await until(lambda: not r.owed, 4); return r.owed
        self.assertEqual(asyncio.run(go()), ())

    def test_one_held_back_on_a_phone_still_keeps_to_its_conversation(self):
        """It wasn't lost to the phone: whoever is talking there now may not be who asked."""
        r = self.room(); r.conv = "c1"
        async def go():
            async with Page(self.port) as p:
                r.voice_at = time.time() + 5                       # they kept talking
                r.owe("Maya", None, "It's on Friday."); r.conv, r.voice_at = "c2", 0.0
                await until(lambda: not r.owed); return p.frames, r.pending
        frames, pending = asyncio.run(go())
        self.assertEqual(frames, 0); self.assertIn("hasn't heard what you owe them", pending[-1][1])

    def test_stopped_well_into_it_waits_for_the_model_though_no_words_came(self):
        """A clipped "stop" is too short for a line (listen.MIN_UTT): the whole answer isn't said again over it."""
        r = self.room(); r.session.announce = None
        async def go():
            r.owe("Maya", None, "It's on Friday.", after=time.time() - 9, early=False)
            await asyncio.sleep(0.4); return len(r.owed)
        with mock.patch.object(listener.Room, "connected", lambda self: True): self.assertEqual(asyncio.run(go()), 1)

    def test_on_a_different_device_it_goes_back_to_the_model(self):
        """Whoever is at another device may not be who asked."""
        r = self.room(secs=2); r.conv = "c1"
        async def go():
            s, say = self.asked(r)
            async with Page(self.port) as p:
                t = asyncio.ensure_future(say({"text": "A long answer, all in one piece."}))
                await until(lambda: p.frames > 5)
            await t; s.idle_turn, r.conv = True, None
            async with Page(self.port, "Kitchen phone") as p:
                await until(lambda: not r.owed, 4); return p.frames, r.pending
        frames, pending = asyncio.run(go())
        self.assertEqual(frames, 0); self.assertIn("hasn't heard what you owe them", pending[-1][1])


class InATeammatesRoom(unittest.TestCase):
    def test_unheard_there_is_gone_on_the_wire(self):
        """Their machine may be older: a word it doesn't know would count as said there."""
        sent = []
        r = types.SimpleNamespace(cut_after=0, looked=False, spoke_at=0.0, later=lambda f, *a: asyncio.ensure_future(f(*a)))
        async def say_for(*a): return "unheard"
        async def go():
            v = visits.Visit(types.SimpleNamespace(say_for=say_for, room=r, hand_back=lambda v: None), "Ben", "ben"); v.send, v.id = sent.append, "L"
            v.speak({"s": "s1"}); await asyncio.sleep(0.05); v.speeches.clear()
        asyncio.run(go())
        self.assertEqual([b["heard"] for b in sent if b["t"] == "spoken"], ["gone"])


if __name__ == "__main__":
    unittest.main()
