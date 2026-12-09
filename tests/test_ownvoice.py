"""A phone whose mic hears Lotus: it must not stop itself, and a person must still stop it as soon as before (Dec 6: two
replies in a row stopped for their own echo). Through the real listen.Listener and ownvoice, and once through a real socket,
with voices made here out of noise and pulses. No model, recording, board or network:

    .venv/bin/python -m unittest tests.test_ownvoice
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, collections, concurrent.futures, datetime, os, sys, tempfile, time, types, unittest
from unittest import mock

import aiohttp
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import board, listen, ownvoice, test_mute
from test_board_pcm import board_stop, free_port
from test_talkover import ears

SR, FRAME = listen.SR, listen.FRAME
LOUD = 0.004   # a frame over this (rms) is speech to the made-up VAD; the room's noise is far under it


def shaped(x, lo, hi):
    """x with only lo-hi Hz left in it."""
    X = np.fft.rfft(x); f = np.fft.rfftfreq(len(x), 1 / SR); X[(f < lo) | (f > hi)] = 0
    return np.fft.irfft(X, len(x))


def voice(seed, secs, pitch=120, pauses=True):
    """Something like speech: pulses of a wandering pitch and some breath, through three resonances that move with each
    syllable. `pauses`: a short silence after every few syllables."""
    r, n = np.random.default_rng(seed), int(secs * SR)
    f0 = pitch * np.exp(np.interp(np.arange(n), np.linspace(0, n, int(secs * 6) + 2), r.normal(0, 0.15, int(secs * 6) + 2)))
    src = np.diff(np.floor(np.cumsum(f0) / SR), prepend=0) * 8 + r.normal(0, 0.3, n)
    out, i, k = np.zeros(n), 0, 0
    while i < n:
        m = int(r.uniform(0.12, 0.28) * SR); s = src[i:i + m]
        X, f = np.fft.rfft(s, 8192), np.fft.rfftfreq(8192, 1 / SR)
        H = sum(1 / (1 + ((f - c) / w) ** 2) for c, w in ((r.uniform(300, 800), 90), (r.uniform(900, 2300), 130), (r.uniform(2400, 3600), 200)))
        y = np.fft.irfft(X * H, 8192)[:len(s)] * np.hanning(len(s) + 2)[1:-1] ** 0.4
        out[i:i + m] += y; i += m; k += 1
        if pauses and k % 6 == 0: i += int(r.uniform(0.2, 0.35) * SR)
    return out / np.abs(out).max() * 0.6


def echo(x, lag, level=0.12, seed=3):
    """x out of a phone's speaker and back through its mic, `lag` s later: thin, a little clipped, with the room in it."""
    r = np.random.default_rng(seed); h = r.normal(size=2400) * np.exp(-np.arange(2400) / 500); h *= 0.4 / np.linalg.norm(h); h[0] = 1
    y = np.convolve(np.tanh(3 * shaped(x, 350, 6000)) / 3, h)[:len(x)]
    return np.concatenate([np.zeros(int(lag * SR)), y / np.abs(y).max() * level])


def mixed(*parts):
    """Sounds on top of each other, each (its start in s, samples), with a quiet room under them."""
    n = max(int(t * SR) + len(x) for t, x in parts) + SR; out = np.random.default_rng(1).normal(0, 3e-4, n)
    for t, x in parts: out[int(t * SR):int(t * SR) + len(x)] += x
    return out


class Room:
    """A listener on a page (own: its OwnVoice; None: as before there was one), and its clock."""
    def __init__(self, own=True):
        self.now, self.own = 1.8e9, ownvoice.OwnVoice() if own else None
        self.lis = lis = ears(); lis.wifi = types.SimpleNamespace(own=self.own, device=None)
        lis.vad = types.SimpleNamespace(is_speech=lambda f: np.sqrt(np.mean((f / 32768) ** 2)) > LOUD)
        self.knew = []; lis.room.heard_itself = lambda score: self.knew.append(score)
        del lis.utterance                  # the real one, up to Whisper: what would be transcribed is kept in lines
        lis.worker = types.SimpleNamespace(submit=self.transcribe); self.lines = []

    def transcribe(self, lines, w, v):
        """(where it begins in s of the mic, its samples, what Room.echo is told of it)"""
        self.lines.append(((self.lis.n - len(w)) / SR, w / 32768, dict(self.lis.over_lotus)))
        return concurrent.futures.Future()

    def play(self, sent, mic, before=0.0):
        """Lotus says `sent` (its first frame should play now) while the mic hears `mic`: when it was stopped, in s, or None.
        `before`: s of the mic heard before it begins."""
        lis, r = self.lis, self.lis.room; lis.stops.clear()
        sent, mic = (np.clip(x * 32767, -32768, 32767).astype(np.int16) for x in (sent, mic))
        t0, k, stop, began = self.now + before, 0, None, False
        with mock.patch.object(listen, "time", types.SimpleNamespace(time=lambda: self.now)):
            for i in range(0, len(mic) // FRAME * FRAME, FRAME):
                self.now += FRAME / SR
                if not began and self.now >= t0: began = r.speaking = True; r.spoke_at = r.mouth.t_first = t0
                while self.own and r.speaking and k < len(sent) and t0 + k / SR <= self.now + board.LEAD:   # board.Wifi.talk
                    self.own.sent(np.pad(sent[k:k + 320], (0, max(0, k + 320 - len(sent)))), t0 + k / SR); k += 320
                lis.feed(mic[i:i + FRAME], mic[i:i + FRAME])
                if lis.stops and stop is None:   # the page drops the rest; what the mic hears next is as given
                    stop, r.speaking = self.now - t0, False
                    if self.own: self.own.cut(self.now)
                if r.speaking and self.now > t0 + len(sent) / SR: r.speaking, r.spoke_at = False, self.now   # Room.speak, spoke: at once
        self.now += 5
        return stop


class OwnVoice(unittest.TestCase):
    def test_its_own_voice_coming_back_doesnt_stop_it(self):
        for seed, lag in ((1, 0.25), (2, 0.6), (3, 1.1)):
            with self.subTest(lag=lag):
                lotus = voice(seed, 6); heard = mixed((0, echo(lotus, lag)))
                self.assertLess(Room(own=False).play(lotus, heard), lag + 1.5)   # the count alone stops it, as on Dec 6
                r = Room()
                self.assertIsNone(r.play(lotus, heard)); self.assertTrue(r.own.leaky)
                self.assertTrue(r.knew)
                self.assertEqual(r.lines, [])                                    # and nobody is heard to have said it
                self.assertIsNone(r.play(voice(seed + 20, 5), mixed((0, echo(voice(seed + 20, 5), lag + 0.04)))))   # the next reply, its lag a little off

    def test_someone_else_stops_a_clean_page_at_the_same_frame_as_before(self):
        for seed in range(6):
            lotus, person = voice(seed, 5), mixed((1.2, voice(50 + seed, 2, pitch=190)))
            then = Room(own=False).play(lotus, person); r = Room()
            self.assertIsNotNone(then); self.assertEqual(r.play(lotus, person), then, seed); self.assertFalse(r.own.leaky)
            self.assertEqual([o["over"] for _, _, o in r.lines], ["stopped"])   # Room.echo: what stopped it

    def test_the_last_look_is_as_fast_as_before_on_a_clean_page(self):
        lotus, person = voice(4, 4), mixed((0, voice(60, 1.5, pitch=200)))
        then = Room(own=False).play(lotus, person)
        self.assertLess(then, listen.LOOK); self.assertEqual(Room().play(lotus, person), then)

    def test_someone_over_the_echo_stops_a_leaky_page(self):
        for seed in range(5):
            with self.subTest(seed=seed):
                lotus = voice(seed, 8); r = Room()
                them = voice(70 + seed, 2.5, pitch=200) * 0.6
                stop = r.play(lotus, mixed((0, echo(lotus, 0.4)), (3, them)))
                self.assertTrue(r.own.leaky); self.assertIsNotNone(stop)
                self.assertTrue(3 < stop < 4, stop)
                start, w, over = r.lines[0]   # their words are in the line, from about where they began
                self.assertEqual((len(r.lines), over["over"]), (1, "stopped")); self.assertTrue(2 < start < 3.5, start)

    def test_a_page_wrongly_taken_for_leaky_hardly_slows_a_person(self):
        for seed in range(5):
            lotus, person = voice(seed, 5), mixed((1.2, voice(50 + seed, 2, pitch=190)))
            r = Room(); r.own.leaky = True
            self.assertLess(r.play(lotus, person) - Room(own=False).play(lotus, person), 0.25, seed)

    def test_nobody_is_shut_out_whatever_the_match_says(self):
        lotus = voice(5, 14)
        for pauses, stops in ((False, True), (True, False)):
            r = Room(); r.own.leaky = True
            with mock.patch.object(ownvoice.OwnVoice, "mine", lambda self, lag: True), mock.patch.object(ownvoice, "match", lambda mic, sent: (99.0, 0)):
                stop = r.play(lotus, mixed((1, voice(80, 12, pitch=190, pauses=pauses))))
            if stops: self.assertTrue(8.5 < stop < 10, stop)   # 8 s of speech with no pause in it
            else: self.assertIsNone(stop)

    def test_while_its_echo_cant_be_known_only_that_bound_stops_it(self):
        lotus = voice(5, 14)
        for pauses in (True, False):
            r = Room(); r.own.leaky, r.own.until = True, r.now + 60
            stop = r.play(lotus, mixed((1, voice(80, 12, pitch=190, pauses=pauses))))
            if pauses: self.assertIsNone(stop)
            else: self.assertTrue(8.5 < stop < 10, stop)

    def test_an_error_in_the_check_leaves_lotus_stopping_as_before(self):
        lotus, person = voice(6, 5), mixed((1.2, voice(90, 2, pitch=190)))
        then = Room(own=False).play(lotus, person)
        for name in ("match", "foreign"):
            for leaky in (False, True):
                with self.subTest(name, leaky=leaky), mock.patch.object(ownvoice, name, side_effect=ValueError("no")), mock.patch("builtins.print") as p:
                    r = Room(); r.own.leaky = leaky
                    if name == "foreign": r.own.begin = lambda: None; r.own.lag = 4000   # so it's asked
                    self.assertLessEqual(r.play(lotus, person), then + 0.15)
                    said = [c.args[0] for c in p.call_args_list]
                    self.assertEqual(len([s for s in said if "the check failed" in s]), 1 if r.own.off else 0)
                    if leaky or name == "match": self.assertTrue(r.own.off)

    def test_what_someone_said_before_lotus_began_is_kept(self):
        """Lotus begins in a breath of theirs, their sentence still open: the echo that follows is taken off its end."""
        lotus = voice(7, 5); them = voice(91, 1.5, pitch=190, pauses=False); r = Room()
        self.assertIsNone(r.play(lotus, mixed((0.2, them), (2.0, echo(lotus, 0.35))), before=2.0))
        self.assertEqual(len(r.lines), 1)
        start, w, over = r.lines[0]
        self.assertEqual(over, {})                                                   # it didn't begin over Lotus
        self.assertGreater(np.abs(w[:int(1.4 * SR)]).max(), 0.3)                     # their words
        tail = w[int((1.7 - start + 0.65) * SR):]                                   # past where the echo came
        self.assertLess(np.sqrt(np.mean(tail ** 2)) if len(tail) else 0, LOUD)

    def test_a_short_piece_of_lotus_after_someone_isnt_in_their_line(self):
        """Their sentence is still open when a piece of Lotus gets through, and the room's quiet ends it, not the echo: their words
        are transcribed, Lotus's aren't."""
        for piece in (0.35, 0.5, 0.65):
            with self.subTest(piece=piece):
                lotus = voice(7, 5); them = voice(91, 1.5, pitch=190, pauses=False); r = Room(); r.own.leaky = True
                r.play(lotus, mixed((0.2, them), (1.8, echo(lotus, 0.1)[:int((0.1 + piece) * SR)]), (4, np.zeros(SR))), before=1.8)
                self.assertEqual(len(r.lines), 1)
                start, w, _ = r.lines[0]; at = int((1.95 - start) * SR)                # where the echo came
                self.assertGreater(np.abs(w[:int((1.6 - start) * SR)]).max(), 0.3)     # their words
                self.assertLess(np.sqrt(np.mean(w[at:] ** 2)), LOUD)

    def test_an_answer_right_after_lotus_is_its_own_line(self):
        """Through a leaky page the mic hears Lotus to its last word, and someone answers before the 0.8 s that ends a line."""
        lotus = voice(8, 4); them = voice(92, 1.2, pitch=190, pauses=False); r = Room()
        self.assertIsNone(r.play(lotus, mixed((0, echo(lotus, 0.3)), (4.75, them))))
        self.assertEqual(len(r.lines), 1)
        self.assertGreater(r.lines[0][0], 3.7)   # it begins about where they do, not with Lotus's words

    def test_the_line_that_stopped_it_gets_to_the_room_as_that(self):
        """An echo the looks didn't know, as on Dec 6: it stops Lotus, and once transcribed the model is told it may be Lotus's own words."""
        said, lotus, r = "The call with Globex moved to Thursday, and Lena has the new invite.", voice(10, 5), Room()
        room = test_mute.room(); room.mouth = types.SimpleNamespace(board=r.lis.wifi); r.lis.wifi.canceller = True
        room.voiced.append((time.time(), said)); got = []
        def transcribed(lines, w, v):
            f = concurrent.futures.Future()
            f.set_result([{"id": {"top": 0.1}, "who": None, "text": "call with Globex move Thursday.", "start": 0, "end": len(w)}]); return f
        r.lis.worker, r.lis.t0, r.lis.said, lr = types.SimpleNamespace(submit=transcribed), datetime.datetime(2026, 12, 6, 17), collections.deque(), r.lis.room
        lr.line, lr.stamp, lr.mute_level = got.append, lambda t: None, lambda: None
        with tempfile.TemporaryDirectory() as d, mock.patch.object(listen, "HERE", d), mock.patch("builtins.print"), \
                mock.patch.object(ownvoice, "match", lambda mic, sent: (8.24, 0)):
            os.makedirs(os.path.join(d, "logs"))
            self.assertIsNotNone(r.play(lotus, mixed((0, echo(lotus, 0.4)[:int(1.5 * SR)]))))
            [ln] = got; self.assertEqual((ln["over"], ln["match"]), ("stopped", 8.2))
            asyncio.run(room.on_line(ln))
        self.assertTrue(any("may be your own voice" in t for _, t in room.pending)); self.assertTrue(r.own.leaky)
        self.assertIsNone(r.play(voice(12, 5), mixed((0, echo(voice(12, 5), 0.4)))))   # and the next reply isn't cut off the same way

    def test_audio_that_comes_in_bursts_is_placed_when_it_was_heard(self):
        own, lotus, now = ownvoice.OwnVoice(), voice(9, 3), 1.8e9
        x = (lotus * 32767).astype(np.int16); y = (mixed((0, echo(lotus, 0.5)))[:len(x)] * 32767).astype(np.int16)
        for k in range(0, len(x), 320): own.sent(x[k:k + 320], now + k / SR)
        for i in range(0, 2 * SR // FRAME):   # 0.4 s of every 0.8 s is held up, then comes at once
            t = (i + 1) * FRAME / SR; late = 0.8 * np.ceil(t / 0.8) if t % 0.8 > 0.4 else t
            own.hear(y[i * FRAME:(i + 1) * FRAME], True, now + late)
        self.assertTrue(own.look(ownvoice.MATCH)); self.assertAlmostEqual(own.lag / SR, 0.5, delta=0.02)


class Socket(unittest.TestCase):
    """Through the real board.Wifi: the page plays what it's sent and its mic hears that back, or someone else."""
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        patches = [mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "k"}), mock.patch.object(board, "status", lambda *a: None),
                   mock.patch.object(board, "led_inputs", lambda now=None: {"mute": None, "work": False, "trouble": False}), mock.patch("builtins.print")]
        for p in patches: p.start(); cls.addClassCleanup(p.stop)
        cls.wifi = board.Wifi(cls.port); cls.addClassCleanup(board_stop, cls.wifi)

    def connect(self, then, kind="phone"):
        async def go():
            q = {"key": "k", **({"device": "My phone", "kind": kind} if kind else {})}
            async with aiohttp.ClientSession() as s, s.ws_connect(f"http://127.0.0.1:{self.port}/board", params=q) as ws:
                await ws.send_str("codec:pcm"); await asyncio.sleep(0.1)
                return await then(ws)
        return asyncio.run(go())

    def test_each_page_socket_has_its_own_and_a_board_has_none(self):
        async def own(ws): return self.wifi.own
        first = self.connect(own); first.leaky = True
        second = self.connect(own)
        self.assertIsNot(second, first); self.assertFalse(second.leaky)
        self.assertIsNone(self.connect(own, kind=None)); self.assertIsNone(self.connect(own, kind="board"))
        self.assertIsNone(object.__new__(listen.Listener).ownvoice())   # USB, or the Mac (mac.py): no Wifi at all

    def through(self, person):
        """Lotus says 2.5 s to a page whose mic hears it 0.15 s after it plays, or (`person`) only someone else: whether it's stopped."""
        lis = ears(); lis.wifi = self.wifi; lis.room.heard_itself = lambda score: None; r = lis.room
        lis.vad = types.SimpleNamespace(is_speech=lambda f: np.sqrt(np.mean((f / 32768) ** 2)) > LOUD)
        x = (voice(11, 2.5) * 32767).astype(np.int16); other = (voice(93, 2.5, pitch=190) * 9000).astype(np.int16)
        async def then(ws):
            got, played = bytearray(), collections.deque([np.zeros(320, np.int16)] * 8)
            async def read():
                async for m in ws:
                    if m.type == aiohttp.WSMsgType.BINARY: got.extend(m.data)
            t = asyncio.ensure_future(read()); begin, at, n = time.time(), 0, 0
            while not self.wifi.mic.empty(): self.wifi.mic.get()
            r.speaking, r.spoke_at, r.mouth.t_first = True, begin, begin
            with self.wifi.lock: self.wifi.buf = x.copy()
            while time.time() - begin < 2.8 and not lis.stops:
                f = np.frombuffer(bytes(got[at:at + 640]), np.int16); at += len(f) * 2
                played.append(np.pad(f, (0, 320 - len(f))) // 5); h = played.popleft()   # its speaker, a little later its mic
                await ws.send_bytes((other[n:n + 320] if person else h).astype("<i2").tobytes()); n += 320
                while not self.wifi.mic.empty(): f = self.wifi.mic.get(); lis.feed(f[:, 0].copy(), f[:, 1].copy())
                await asyncio.sleep(max(0, begin + n / SR - time.time()))
            t.cancel(); r.speaking = False
            return bool(lis.stops), self.wifi.own.leaky
        return self.connect(then)

    def test_a_page_that_hears_lotus_and_a_page_that_hears_someone(self):
        self.assertEqual(self.through(person=False), (False, True))
        self.assertEqual(self.through(person=True), (True, False))

    def test_the_voice_goes_on_if_the_check_breaks(self):
        async def then(ws):
            self.wifi.own.ring = None                  # whatever goes wrong in it
            with self.wifi.lock: self.wifi.buf = np.ones(3200, np.int16)
            got = 0
            while got < 10: got += (await ws.receive(timeout=5)).type == aiohttp.WSMsgType.BINARY
            return self.wifi.own.off
        self.assertTrue(self.connect(then))


if __name__ == "__main__":
    unittest.main()
