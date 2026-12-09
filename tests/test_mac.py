"""No board (mac.py, LOTUS_BOARD=mac): headphones or speakers, the half-duplex gate on the mic while Lotus speaks, the
microphone-permission check, and that one mono channel feeds both of listen.py's roles. Needs the Lotus venv; no mic,
model or network:

    .venv/bin/python -m unittest discover -s tests
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import io, os, queue, sys, types, unittest
from unittest import mock
from contextlib import redirect_stdout
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import mac
from test_talkover import ears, begin


class Clock:
    def __init__(self): self.t = 100.0
    def __call__(self): return self.t


class FakeSd:
    """sounddevice as far as mac.Mac uses it."""
    def __init__(self, out="MacBook Pro Speakers", mic="MacBook Pro Microphone"):
        self.names, self.opened = {"input": mic, "output": out}, None
    def query_devices(self, kind): return {"name": self.names[kind]}
    def InputStream(self, **kw): self.opened = kw; return kw


class NoMicYet(unittest.TestCase):
    def test_waits_for_a_microphone_instead_of_exiting(self):
        sd, looks, slept = FakeSd(), [], []
        def query(kind):
            looks.append(kind)
            if len(looks) < 3: raise RuntimeError("Error querying device -1")
            return {"name": "USB Mic"}
        sd.query_devices, sd._terminate, sd._initialize = query, lambda: looks.append("rescan"), lambda: None
        out = io.StringIO()
        with redirect_stdout(out): name = mac.device(sd, "input", sleep=slept.append)
        self.assertEqual((name, slept, looks.count("rescan")), ("USB Mic", [5], 1))
        self.assertIn("no microphone", out.getvalue())
        self.assertEqual(out.getvalue().count("Waiting"), 1)   # said once, not on every look


def block(n=512, v=1000): return np.full(n, v, np.int16)


class Headphones(unittest.TestCase):
    def test_by_the_output_devices_name(self):
        for name in ("AirPods Pro", "External Headphones", "Galaxy Buds2", "WH-1000XM5", "Jabra Evolve2 Headset"):
            self.assertTrue(mac.headphones(name, flag=""), name)
        for name in ("MacBook Pro Speakers", "Studio Display Speakers", "LG UltraFine Display Audio", "Beats Pill",
                     "Bose SoundLink Flex", "Jabra Speak 510", "", None):
            self.assertFalse(mac.headphones(name, flag=""), name)   # anything else is speakers: the safe side

    def test_the_flag_decides_both_ways(self):
        self.assertTrue(mac.headphones("MacBook Pro Speakers", flag="1"))
        self.assertFalse(mac.headphones("AirPods Pro", flag="0"))
        self.assertTrue(mac.headphones("MacBook Pro Speakers", flag="yes"))


class GateTest(unittest.TestCase):
    def test_silence_while_lotus_speaks_and_for_the_tail(self):
        clk = Clock(); g = mac.Gate(tail=0.5, now=clk)
        self.assertTrue(np.array_equal(g(block(), False), block()))     # nobody speaking: as heard
        out = g(block(), True)
        self.assertEqual(out.dtype, np.int16); self.assertEqual(len(out), 512); self.assertFalse(out.any())
        clk.t += 0.3; self.assertFalse(g(block(), False).any())         # the reply ended 0.3 s ago: still the tail
        clk.t += 0.25; self.assertTrue(g(block(), False).any())         # 0.55 s after: open again
        self.assertEqual(g.muted, 1024)

    def test_the_tail_after_a_long_reply(self):
        clk = Clock(); g = mac.Gate(tail=0.5, now=clk)
        for _ in range(10): g(block(), True); clk.t += 0.032
        self.assertFalse(g(block(), False).any())                       # 32 ms after the last speaking block
        clk.t += 0.5; self.assertTrue(g(block(), False).any())


@mock.patch.dict(os.environ, {"LOTUS_HEADPHONES": ""})
class MacTest(unittest.TestCase):
    def test_speakers_gate_the_mic_while_the_room_says_lotus_speaks(self):
        m = mac.Mac(FakeSd(), 16000); m.room = types.SimpleNamespace(speaking=True)
        self.assertFalse(m.duplex)
        self.assertFalse(m.block(block()).any())
        self.assertIn("speakers", m.describe())

    def test_headphones_leave_the_mic_open(self):
        m = mac.Mac(FakeSd(out="AirPods Pro"), 16000); m.room = types.SimpleNamespace(speaking=True)
        self.assertTrue(m.duplex); self.assertIsNone(m.gate)
        self.assertTrue(m.block(block()).any())
        self.assertIn("headphones", m.describe())

    def test_the_stream_is_the_default_mic_mono_and_blocks_reach_the_queue_flat(self):
        sd, q = FakeSd(), queue.Queue()
        m = mac.Mac(sd, 16000); m.stream(q, 512)
        kw = sd.opened
        self.assertEqual((kw["samplerate"], kw["channels"], kw["dtype"], kw["blocksize"]), (16000, 1, "int16", 512))
        self.assertNotIn("device", kw)                                  # the system's default input
        kw["callback"](block()[:, None], 512, None, None)               # PortAudio's (frames, 1)
        x = q.get_nowait()
        self.assertEqual(x.shape, (512,))                               # listen.py stacks a flat block into ch0 and ch1

    def test_says_once_when_macos_gives_only_digital_zero(self):
        m = mac.Mac(FakeSd(), 16000)
        out = io.StringIO()
        with redirect_stdout(out):
            for _ in range(200): m.block(np.zeros(512, np.int16)); m.check()   # 6.4 s of zeros
        self.assertEqual(out.getvalue().count("Microphone"), 1)

    def test_a_quiet_room_is_not_a_missing_permission(self):
        m = mac.Mac(FakeSd(), 16000)
        x = np.zeros(512, np.int16); x[3] = 1                           # one sample of hiss is a working mic
        out = io.StringIO()
        with redirect_stdout(out):
            for _ in range(200): m.block(x); m.check()
        self.assertEqual(out.getvalue(), "")

    def test_the_gates_silence_never_trips_the_permission_check(self):
        m = mac.Mac(FakeSd(), 16000); m.room = types.SimpleNamespace(speaking=True)
        out = io.StringIO()
        with redirect_stdout(out):
            for _ in range(200): m.block(block()); m.check()            # Lotus speaking for 6 s: all gated
        self.assertEqual(out.getvalue(), "")


@mock.patch.dict(os.environ, {"LOTUS_HEADPHONES": ""})
class Pipeline(unittest.TestCase):
    def test_gated_audio_never_reaches_talk_over(self):
        # On speakers, Lotus's own voice is loud in the mic; gated, listen.py's VAD sees silence and never stops it.
        lis = ears(wifi=False); begin(lis, audio_ago=0)
        m = mac.Mac(FakeSd(), 16000); m.room = lis.room
        gated = m.block(np.tile(block(), 20))
        lis.script = [bool(f.any()) for f in gated.reshape(-1, 512)]   # a VAD that hears any sound as speech
        lis.feed(gated, gated)
        self.assertEqual(lis.stops, [])

    def test_with_headphones_talking_over_still_stops_lotus(self):
        lis = ears(wifi=False); begin(lis, audio_ago=0)
        m = mac.Mac(FakeSd(out="External Headphones"), 16000); m.room = lis.room
        x = m.block(np.tile(block(), 10))
        lis.script = [bool(f.any()) for f in x.reshape(-1, 512)]
        lis.feed(x, x)
        self.assertEqual(lis.stops, [False])


if __name__ == "__main__":
    unittest.main()
