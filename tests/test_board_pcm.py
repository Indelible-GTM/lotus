"""board.Wifi over a real socket on localhost: a board's Opus path is unchanged, and a room page's "codec:pcm" switches
that socket (and only that one) to 16-bit mono PCM both ways. A page's "aec:" and "echo:" reports are read per socket.
No board or network:

    .venv/bin/python -m unittest tests.test_board_pcm
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import asyncio, os, socket, sys, time, unittest
from unittest import mock

import aiohttp, av, numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import board

SR, FRAME = board.SR, board.FRAME


def board_stop(w):
    """Ends a test's board.Wifi event loop: its keep_status loop would otherwise go on calling board.status, which a later
    test points at its own status file (the relay tests flaked on GitHub's runners that way)."""
    w.loop.call_soon_threadsafe(w.loop.stop)


def tone(n, hz=440.0, amp=8000):
    t = np.arange(n) / SR
    return (amp * np.sin(2 * np.pi * hz * t)).astype(np.int16)


def opus_packets(x, channels=1):
    """x (int16, interleaved if stereo) as a board sends it: 20 ms Opus packets at 16 kHz."""
    layout = "stereo" if channels == 2 else "mono"
    enc = av.CodecContext.create("libopus", "w"); enc.sample_rate, enc.layout, enc.format, enc.bit_rate = SR, layout, "s16", 32000 * channels
    out, pts = [], 0
    for i in range(0, len(x), FRAME * channels):
        f = av.AudioFrame.from_ndarray(x[i:i + FRAME * channels][None], format="s16", layout=layout); f.sample_rate, f.pts = SR, pts; pts += FRAME
        out += [bytes(p) for p in enc.encode(f)]
    return out


def decoded(packets):
    """What board.Wifi.board puts on the mic for these packets, done here the same way (the reference)."""
    dec = av.CodecContext.create("libopus", "r"); dec.sample_rate, dec.layout = SR, "stereo"
    down = av.AudioResampler(format="s16", layout="stereo", rate=SR)
    return [g.to_ndarray().reshape(-1, 2)[:, ::-1].copy() for p in packets for f in dec.decode(av.Packet(p)) for g in down.resample(f)]


def free_port():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


class WifiSocket(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        patches = [mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "k"}), mock.patch.object(board, "status", lambda *a: None),
                   mock.patch.object(board, "led_inputs", lambda now=None: {"mute": None, "work": False, "trouble": False})]
        for p in patches: p.start(); cls.addClassCleanup(p.stop)
        with mock.patch("builtins.print"): cls.wifi = board.Wifi(cls.port)
        cls.addClassCleanup(board_stop, cls.wifi)

    def setUp(self):
        while not self.wifi.mic.empty(): self.wifi.mic.get()
        with self.wifi.lock: self.wifi.buf = np.zeros(0, np.int16)
        self.wifi.done = 0.0

    def session(self, up, voice, first=None, frames=0, page=False):
        """Connects as a board (or a page with a browser's Opus): sends `first` (text) then the binary messages in `up`, puts `voice` in the
        speaker buffer, and returns the binary messages that came down until `frames` of them arrived."""
        async def go():
            async with aiohttp.ClientSession() as s:
                async with s.ws_connect(f"http://127.0.0.1:{self.port}/board?key=k" + ("&device=My+phone&kind=phone" if page else "")) as ws:
                    if first: await ws.send_str(first)
                    for m in up: await ws.send_bytes(m)
                    await asyncio.sleep(0.2)   # let the server read them all before Lotus speaks
                    with self.wifi.lock: self.wifi.buf = np.concatenate([self.wifi.buf, voice])
                    got, end = [], time.time() + 5
                    while len(got) < frames and time.time() < end:
                        m = await ws.receive(timeout=5)
                        if m.type == aiohttp.WSMsgType.BINARY: got.append(m.data)
                    return got
        with mock.patch("builtins.print"): got = asyncio.run(go())
        time.sleep(0.1)
        mic = []
        while not self.wifi.mic.empty(): mic.append(self.wifi.mic.get())
        return got, mic

    def says(self, *texts, page=True):
        """Connects as a room page (a board with page=False) and sends `texts`: board.Wifi.canceller while that socket is
        still open, and what was printed."""
        async def go():
            q = {"key": "k", **({"device": "My phone", "kind": "phone"} if page else {})}
            async with aiohttp.ClientSession() as s:
                async with s.ws_connect(f"http://127.0.0.1:{self.port}/board", params=q) as ws:
                    for t in texts: await ws.send_str(t)
                    await asyncio.sleep(0.2)
                    return self.wifi.canceller
        with mock.patch("builtins.print") as p: canceller = asyncio.run(go())
        return canceller, [" ".join(map(str, c.args)) for c in p.call_args_list]

    def test_page_says_whether_its_browser_cancels_echo(self):
        self.assertIs(self.says("aec:1")[0], True)
        self.assertIs(self.says("aec:0")[0], False)
        self.assertIsNone(self.says()[0])                      # each socket starts with nothing said
        self.wifi.canceller = True
        self.assertIsNone(self.says(page=False)[0])            # a board never says

    def test_echo_levels_are_logged(self):
        _, out = self.says("echo:-48:-62")
        self.assertIn("         (echo level: reply -48 dBFS, room -62 dBFS)", out)

    def test_malformed_reports_are_ignored_and_the_socket_stays_up(self):
        bad = ("aec:2", "aec:", "aec", "aec:1 ", "AEC:0", "echo:-48", "echo:x:-62", "echo:-48:-62:1", "echo:-inf:-62", "echo:")
        canceller, out = self.says("aec:1", *bad)
        self.assertIs(canceller, True)
        self.assertFalse([o for o in out if "echo level" in o])
        canceller, out = self.says(*bad, "aec:0", "echo:-50:-60")   # read after them: the socket is still being read
        self.assertIs(canceller, False); self.assertIn("         (echo level: reply -50 dBFS, room -60 dBFS)", out)

    def test_opus_unchanged(self):
        x, voice = tone(SR // 2), tone(SR // 2, 300)
        packets = opus_packets(x)
        down, mic = self.session(packets, voice, frames=len(voice) // FRAME, page=True)
        ref = decoded(packets)
        self.assertEqual(len(mic), len(ref))
        for a, b in zip(mic, ref): np.testing.assert_array_equal(a, b)
        self.assertEqual(down, opus_packets(voice))   # Lotus's voice to a page: the same Opus packets, byte for byte

    def test_a_board_gets_only_packets_it_can_decode(self):
        """CELT crashes the board's firmware (board.encoder). Each sound is the first one after it connects, which is when
        libopus picks CELT; a packet's first five bits say which it is."""
        silk = lambda p: p[0] >> 3 < 12
        t = np.arange(SR) / SR
        music = sum(4000 * np.sin(2 * np.pi * f * t) for f in (220, 277, 330, 440, 880)).astype(np.int16)
        for name, voice in (("music", music), ("silence", np.zeros(SR, np.int16)), ("tone", tone(SR, 300))):
            with self.subTest(name):
                down, _ = self.session([], voice, frames=SR // FRAME)
                self.assertEqual(len(down), SR // FRAME); self.assertTrue(all(map(silk, down)))
                back = decoded(down); self.assertGreater(sum(map(len, back)), SR * 0.9)
        self.assertFalse(all(map(silk, opus_packets(music))))   # as it was: what this is for

    def test_stereo_board_unchanged(self):
        packets = opus_packets(np.stack([tone(SR // 4), tone(SR // 4, 700)], 1).reshape(-1), channels=2)
        _, mic = self.session(packets, np.zeros(0, np.int16))
        ref = decoded(packets)
        self.assertEqual(len(mic), len(ref))
        for a, b in zip(mic, ref): np.testing.assert_array_equal(a, b)

    def test_pcm_both_ways(self):
        x, voice = tone(SR // 2), tone(SR // 2 + 100, 300)   # not a whole number of frames: the last one is padded
        frames = [x[i:i + FRAME].astype("<i2").tobytes() for i in range(0, len(x), FRAME)]
        self.assertEqual(len(frames[0]), 640)
        n = -(-len(voice) // FRAME)
        down, mic = self.session(frames, voice, first="codec:pcm", frames=n)
        got = np.concatenate(mic)
        self.assertEqual(got.shape, (len(x), 2))
        np.testing.assert_array_equal(got[:, 0], x); np.testing.assert_array_equal(got[:, 1], x)
        self.assertTrue(all(len(m) == 640 for m in down))
        played = np.frombuffer(b"".join(down), "<i2")
        np.testing.assert_array_equal(played[:len(voice)], voice)
        self.assertFalse(played[len(voice):].any())

    def test_bad_packet_is_skipped(self):
        """PCM frames on a socket still in Opus (they beat its "codec:pcm") are dropped; the socket stays up and the
        Opus that follows decodes as before."""
        packets, bad = opus_packets(tone(SR // 4)), bytes([1]) + bytes(639)   # an odd first byte: Opus can't read it
        with self.assertRaises(av.error.FFmpegError): decoded([bad])
        down, mic = self.session([bad] * 3 + packets, tone(SR // 10, 300), frames=SR // 10 // FRAME)
        self.assertEqual(len(mic), len(decoded(packets)))
        self.assertEqual(len(down), SR // 10 // FRAME)   # still connected: Lotus's voice came down

    def test_pcm_is_per_socket(self):
        """A page that asked for PCM, then a board on the next socket: the board gets Opus again."""
        self.session([], np.zeros(0, np.int16), first="codec:pcm")
        x = tone(SR // 4)
        packets = opus_packets(x)
        _, mic = self.session(packets, np.zeros(0, np.int16))
        self.assertEqual(len(mic), len(decoded(packets)))


class Status(unittest.TestCase):
    def test_says_not_connected_at_start_and_keeps_saying_connected(self):
        """board-wifi.json: "not connected" the moment listen.py's board.Wifi starts (a Lotus that froze mid-room left
        "connected", and the bridge refused rooms as a board's), then rewritten every STATUS_EVERY_S while a socket is on."""
        calls = []
        patches = [mock.patch.dict(os.environ, {"LOTUS_BOARD_KEY": "k"}), mock.patch.object(board, "STATUS_EVERY_S", 0.05),
                   mock.patch.object(board, "status", lambda *a: calls.append(a))]
        for p in patches: p.start(); self.addCleanup(p.stop)
        with mock.patch("builtins.print"): wifi = board.Wifi(free_port())
        self.addCleanup(board_stop, wifi)
        self.assertEqual(calls[0], (False,))
        time.sleep(0.2)                                                  # nothing on it: still "not connected", freshly
        self.assertGreater(len(calls), 2); self.assertTrue(all(c[0] is False for c in calls), calls)
        n, wifi.since, wifi.ws = len(calls), 123.0, object()
        time.sleep(0.2)
        self.assertIn((True, 123.0, False), calls[n:])                  # the same "since", a fresh "at"; not the bridge's
        wifi.ws = None


if __name__ == "__main__":
    unittest.main()
