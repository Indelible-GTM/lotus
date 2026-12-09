"""A hosted voice (LOTUS_TTS, tts.py) says Lotus's pieces, and Pocket TTS says any piece it can't: an error, no audio
within FIRST_S, a stream that breaks off mid-piece (said again whole), and for COOL_S after any of those. A talk-over
still stops it within a chunk. Needs the Lotus venv; no model, voice or network:

    .venv/bin/python -m unittest tests.test_tts
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import builtins, concurrent.futures, contextlib, io, os, sys, threading, time, types, unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import tts, voicepick

SR = 24000
CH = int(SR * tts.CHUNK_S)


class Fake(tts.Provider):
    """A provider whose stream follows a script: numbers are chunks, ("sleep", s) waits, an Exception is raised."""
    name, key, DEFAULT_VOICE = "fake", "FAKE_KEY", "v"
    def __init__(self, script): self.script, self.asked = script, []
    def stream(self, text, sr, stop=None):
        self.asked.append(text)
        for s in self.script:
            if stop is not None and stop.is_set(): return
            if isinstance(s, tuple): time.sleep(s[1])
            elif isinstance(s, Exception): raise s
            else: yield np.full(CH, s, np.float32)


def hosted(script, **kw):
    logs = []
    return tts.Hosted(Fake(script), log=logs.append, **{"first_s": 0.15, "cold_s": 0.15, "stall_s": 0.15, "cool_s": 30, **kw}), logs


class Fallback(unittest.TestCase):
    def say(self, h, cut=lambda: False):
        out = []
        return h.say("Hello there.", SR, out.append, cut), out

    def test_streams_every_chunk(self):
        h, logs = hosted([0.1, 0.2, 0.3])
        ok, out = self.say(h)
        self.assertTrue(ok); self.assertEqual([round(float(c[0]), 1) for c in out], [0.1, 0.2, 0.3])
        self.assertTrue(h.up()); self.assertEqual(len(logs), 1); self.assertIn("first audio in", logs[0])   # how long, after how long quiet

    def test_one_slow_start_costs_that_reply_and_no_more(self):
        h, logs = hosted([("sleep", 0.4), 0.1])
        ok, out = self.say(h)
        self.assertFalse(ok); self.assertEqual(out, [])   # nothing of it played: Pocket says all of it
        self.assertTrue(h.up()); self.assertIn("no audio", logs[0]); self.assertIn("not for this reply", logs[0])

    def test_three_in_a_row_is_left_alone_for_a_while(self):
        for script in ([("sleep", 0.4)], [ConnectionError("reset")], [tts.Refused("fish", 429)], [tts.Refused("fish", 500)], [], [0.1, ConnectionError("broke off")]):
            why = []; h, logs = hosted(script, note=why.append)
            for _ in range(2): self.assertFalse(self.say(h)[0]); self.assertTrue(h.up(), script); self.assertEqual(why, [])   # nothing on the page yet
            self.say(h); self.assertFalse(h.up(), script); self.assertEqual(len(why), 1); self.assertIn("left alone for 30 s", logs[-1])
            h.until = 0; self.say(h); self.assertFalse(h.up())                         # tried again after it: still down, one is enough
            h.until, h.p.script = 0, [0.1]; self.assertTrue(self.say(h)[0]); self.assertIsNone(why[-1])
            h.p.script = script; self.say(h); self.assertTrue(h.up())                  # it worked in between: counted afresh

    def test_a_refused_key_or_no_credit_is_left_alone_at_once(self):
        for status in (401, 403, 402):
            h, logs = hosted([tts.Refused("fish", status)])
            ok, out = self.say(h)
            self.assertFalse(ok); self.assertEqual(out, []); self.assertIn(str(status), logs[0]); self.assertFalse(h.up())

    def test_lotus_ids_answers_are_its_own(self):
        """402 from Lotus ID is the person's month, not a Cartesia credit of theirs; a refusal is nothing they can fix."""
        for status, why, up in ((402, "month", False), (503, "off", False), (401, "off", False), (403, "off", False), (429, "busy", True), (502, "down", True)):
            told = []
            h = tts.Hosted(tts.Lotus("https://id.example/", "made-up-token", session=object()), log=lambda *a: None, note=told.append)
            def stream(*a, status=status): raise tts.Refused("lotus", status)
            h.p.stream = stream
            self.assertEqual(self.say(h), (False, [])); self.assertEqual((h.up(), told), (up, [] if up else [why]), status)
            self.assertEqual(h.p.why(status), why); self.assertIn(why, voicepick.WHY)

    def test_the_first_it_ever_says_may_take_longer(self):
        h, _ = hosted([("sleep", 0.3), 0.1], cold_s=0.8)
        self.assertTrue(self.say(h)[0]); self.assertFalse(self.say(h)[0])                # a just-started machine's first; then as ever

    def test_a_talk_over_is_seen_while_it_waits(self):
        """A hung request never holds the next reply back once this one is cut off, and isn't counted against the provider."""
        h, logs = hosted([("sleep", 1.5), 0.1], first_s=1.2, cold_s=1.2); t = time.time()
        ok = h.say("x", SR, self.fail, cut=lambda: time.time() - t > 0.2)
        self.assertTrue(ok); self.assertLess(time.time() - t, 0.6); self.assertEqual((h.missed, logs), (0, []))

    def test_an_old_failure_is_forgotten(self):
        h, _ = hosted([ConnectionError("reset")])
        for _ in range(2): self.say(h)
        h.at -= tts.FORGET_S; self.say(h); self.assertTrue(h.up()); self.assertEqual(h.missed, 1)

    def test_break_mid_piece_is_said_again_by_pocket(self):
        h, logs = hosted([0.1, ConnectionError("reset")])
        ok, out = self.say(h)
        self.assertFalse(ok); self.assertEqual(len(out), 1)

    def test_stall_mid_piece(self):
        h, logs = hosted([0.1, ("sleep", 0.4), 0.2])
        ok, out = self.say(h)
        self.assertFalse(ok); self.assertIn("mid-piece", logs[-1])

    def test_no_audio_at_all(self):
        h, logs = hosted([])
        self.assertFalse(self.say(h)[0])

    def test_talked_over_stops_within_a_chunk(self):
        h, logs = hosted([0.1, 0.2, 0.3, 0.4])
        n = []
        ok = h.say("x", SR, n.append, cut=lambda: len(n) >= 2)
        self.assertTrue(ok); self.assertEqual(len(n), 2); self.assertTrue(h.up())   # a talk-over isn't the provider's fault

    def test_cooling_off_ends(self):
        h, _ = hosted([tts.Refused("fish", 401)], cool_s=0.05)
        self.say(h); self.assertFalse(h.up()); time.sleep(0.08); self.assertTrue(h.up())


class Choosing(unittest.TestCase):
    def test_unknown_or_keyless_is_pocket_only(self):
        self.assertIsNone(tts.provider(None, {}))
        self.assertIsNone(tts.provider("pocket", {}))
        self.assertIsNone(tts.provider("cartesia", {}))   # no key
        p = tts.provider("Cartesia", {"CARTESIA_API_KEY": "k", "LOTUS_TTS_VOICE": "abc"})
        self.assertIsInstance(p, tts.Cartesia); self.assertEqual(p.voice, "abc")
        self.assertEqual(tts.provider("elevenlabs", {"ELEVENLABS_API_KEY": "k"}).voice, tts.ElevenLabs.DEFAULT_VOICE)

    def test_requests_ask_for_pcm_at_our_rate_and_keep_the_key_in_a_header(self):
        for name, cls in tts.PROVIDERS.items():
            p = cls("SECRET-KEY", "voice-1", session=object())
            url, headers, body = p.request("Hi Maya.", SR)
            self.assertNotIn("SECRET-KEY", url + repr(body), name)
            self.assertIn("SECRET-KEY", " ".join(headers.values()), name)
            self.assertIn("24000", url + repr(body), name)
            self.assertIn("Hi Maya.", repr(body), name)
            self.assertIn("voice-1", url + repr(body), name)


class Response:
    def __init__(self, parts, status=200): self.parts, self.status_code, self.text = parts, status, "nope"
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def iter_content(self, chunk_size): yield from self.parts


class Streaming(unittest.TestCase):
    def provider(self, resp):
        sent = []
        http = types.SimpleNamespace(post=lambda url, **kw: (sent.append((url, kw)), resp)[1])
        return tts.ElevenLabs("k", "v", session=http), sent

    def test_bytes_become_80ms_chunks_whatever_the_network_splits(self):
        audio = (np.arange(CH * 2 + 100) % 1000).astype(np.int16).tobytes()
        parts = [audio[:3], audio[3:5001], audio[5001:]]   # an odd split mid-sample
        p, sent = self.provider(Response(parts))
        out = list(p.stream("x", SR))
        self.assertEqual([len(c) for c in out], [CH, CH, 100])
        self.assertTrue(np.allclose(np.concatenate(out) * 32768, np.frombuffer(audio, np.int16)))
        self.assertTrue(sent[0][1]["stream"])

    def test_a_connection_quiet_too_long_isnt_used_again(self):
        """A hosted machine that slept wakes to a connection that looks open and isn't: the request on it only hangs."""
        p, _ = self.provider(Response([b"\0" * 4000])); closed = []; p.http.close = lambda: closed.append(1)
        list(p.stream("One.", SR)); list(p.stream("Two.", SR)); self.assertEqual(closed, [])          # in a conversation: kept
        now = time.time()
        with mock.patch.object(tts.time, "time", lambda: now + tts.KEEP_S + 1): list(p.stream("Three.", SR))
        self.assertEqual(closed, [1])
        other = tts.ElevenLabs("k", "another voice", session=p.http)                                  # a new voice on the same connection
        list(other.stream("Four.", SR)); self.assertEqual(closed, [1])

    def test_an_error_answer_raises_without_the_key(self):
        p, _ = self.provider(Response([], status=401))
        with self.assertRaises(RuntimeError) as e: list(p.stream("x", SR))
        self.assertIn("401", str(e.exception)); self.assertNotIn("'k'", str(e.exception))


class InVoice(unittest.TestCase):
    """listener.Voice.make: the hosted voice first, Pocket for what it can't say."""
    def voice(self, script):
        import listener
        v = object.__new__(listener.Voice)
        v.made, v.gen, v.sr = concurrent.futures.ThreadPoolExecutor(1), 0, SR
        v.state, v.pocket, v.lost = None, [], set()
        v.model = types.SimpleNamespace(generate_audio_stream=lambda st, piece, stop=None: (v.pocket.append(piece), [types.SimpleNamespace(numpy=lambda: np.full(CH, 0.9, np.float32))])[1])
        v.hosted = hosted(script)[0] if script is not None else None
        return v

    def drain(self, q):
        out = []
        while (c := q.get(timeout=2)) is not None: out.append(round(float(c[0]), 1))
        return out

    def test_hosted_says_it(self):
        v = self.voice([0.1, 0.2])
        self.assertEqual(self.drain(v.make("Maya, it's done.")), [0.1, 0.2]); self.assertEqual(v.pocket, [])

    def test_pocket_says_what_the_hosted_voice_cant(self):
        v = self.voice([RuntimeError("down")])
        self.assertEqual(self.drain(v.make("Theo, it's done.")), [0.9]); self.assertEqual(v.pocket, ["Tayo, it's done."])
        self.assertEqual(self.drain(v.make("Next.")), [0.9]); self.assertEqual(len(v.hosted.p.asked), 2)   # the next reply tries it again

    def test_one_voice_a_reply(self):
        """The hosted voice fails on a reply's second piece and would work on the third: the rest is Pocket's all the same."""
        import listener
        v, reply = self.voice([0.1]), listener.Parts()
        self.assertEqual(self.drain(v.make("One.", reply)), [0.1]); v.hosted.p.script = [RuntimeError("blip")]
        self.assertEqual(self.drain(v.make("Two.", reply)), [0.9]); v.hosted.p.script = [0.1]
        self.assertEqual(self.drain(v.make("Three.", reply)), [0.9]); self.assertEqual(self.drain(v.make("Next reply.")), [0.1])

    def test_unset_is_pocket(self):
        v = self.voice(None)
        self.assertEqual(self.drain(v.make("Hi.")), [0.9])

    def test_a_cut_off_reply_isnt_made(self):
        v = self.voice([0.1]); gate = threading.Event()
        v.made.submit(gate.wait, 2)       # an earlier piece still being made
        q = v.make("Hi."); v.gen += 1     # talked over before this piece's turn came (Room.talked_over)
        gate.set()
        self.assertEqual(self.drain(q), []); self.assertEqual(v.hosted.p.asked, []); self.assertEqual(v.pocket, [])


class HostedMachine(unittest.TestCase):
    def setUp(self):
        self.written, self.logs = [], io.StringIO()
        out = mock.MagicMock(heard=True)
        out.write.side_effect = self.written.append
        modules = {"sounddevice": types.SimpleNamespace(query_devices=lambda: [], OutputStream=lambda **kw: out)}
        import_module = builtins.__import__

        def without_pocket(name, *args, **kwargs):
            if name.split(".")[0] in {"pocket_tts", "torch"}:
                self.fail(f"a hosted Lotus imported {name}")
            return import_module(name, *args, **kwargs)

        for patch in (mock.patch.dict(os.environ, LOTUS_TOOLS_HOME="/unused/tools", LOTUS_TTS=""),
                      mock.patch.dict(sys.modules, modules), mock.patch("builtins.__import__", without_pocket),
                      contextlib.redirect_stdout(self.logs)):
            self.enterContext(patch)
        import listener
        self.listener = listener
        self.enterContext(mock.patch.object(voicepick, "account", return_value=None))
        self.enterContext(mock.patch.object(voicepick, "_read", return_value={}))
        self.enterContext(mock.patch.object(listener.Voice, "_model", None))

    def voice(self, provider):
        with mock.patch.object(tts, "provider", return_value=provider):
            voice = self.listener.Voice()
        self.addCleanup(voice.made.shutdown)
        return voice

    def reply(self, voice, *pieces):
        """A reply as Lotus hands it over: each piece made for that reply (Room.speak)."""
        parts = self.listener.Parts()
        for p in pieces: parts.put(voice.make(p, parts))
        parts.put(None)
        return parts

    def test_never_imports_or_loads_pocket(self):
        voice = self.voice(None)
        self.assertIsNone(voice.model)
        self.assertEqual(voice.sr, tts.Lotus.RATE)   # (and without_pocket failed it, had Voice imported pocket_tts or torch)

    def test_provider_audio_reaches_playback_at_lotus_rate(self):
        provider = Fake([0.1, 0.2])
        with mock.patch.object(provider, "stream", wraps=provider.stream) as stream:
            voice = self.voice(provider)
            self.assertTrue(voice.play(self.reply(voice, "Spoken.")))
        self.assertEqual(stream.call_args.args[:2], ("Spoken.", tts.Lotus.RATE))
        self.assertEqual([round(float(c[0]), 1) for c in self.written], [0.1, 0.2])

    def test_a_piece_that_breaks_off_plays_what_came_and_the_reply_is_unheard(self):
        voice = self.voice(Fake([0.1, ConnectionError("broke off")]))
        self.assertFalse(voice.play(self.reply(voice, "Half said.")))   # unheard: the owed-answer path says it again
        self.assertEqual(len(self.written), 1)                           # streamed as it came, not held back
        self.assertIn("no Pocket on a hosted Lotus: the reply wasn", self.logs.getvalue())

    def test_missing_provider_makes_no_audio(self):
        voice = self.voice(None)
        self.assertFalse(voice.play(self.reply(voice, "Unspoken.")))
        self.assertEqual(self.written, [])

    def test_one_failed_piece_ends_the_reply_and_the_provider_isnt_asked_again(self):
        provider = Fake([0.1])
        voice = self.voice(provider)
        with mock.patch.object(provider, "stream", side_effect=ConnectionError("down")) as stream:
            self.assertFalse(voice.play(self.reply(voice, "One.", "Two.", "Three.", "Four.")))
        self.assertEqual(stream.call_count, 1)   # one failed reply isn't TRIES failures, and costs one request
        self.assertTrue(voice.hosted.up())       # so the voice isn't left alone for COOL_S over it

    def test_reply_is_unheard_if_only_its_first_piece_plays(self):
        provider = Fake([0.1])
        voice = self.voice(provider)
        with mock.patch.object(provider, "stream", side_effect=(iter([np.zeros(CH)]), ConnectionError("down"))):
            self.assertFalse(voice.play(self.reply(voice, "First.", "Second.")))
        self.assertEqual(len(self.written), 1)

if __name__ == "__main__":
    unittest.main()
