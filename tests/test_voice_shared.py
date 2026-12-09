"""One Pocket model for all Voices, with fake audio and no network."""
import _env  # noqa: F401
import concurrent.futures, contextlib, sys, threading, time, types, unittest
from unittest import mock

import listener


class Pocket:
    sample_rate = 24000

    def __init__(self):
        self.lock = threading.Lock()
        self.active, self.overlap, self.scripts, self.entered = set(), [], {}, {}

    @contextlib.contextmanager
    def work(self, name):
        with self.lock:
            if self.active: self.overlap.append((set(self.active), name))
            self.active.add(name)
            if name in self.entered: self.entered[name].set()
        try: yield
        finally:
            with self.lock: self.active.remove(name)

    def get_state_for_audio_prompt(self, name):
        if ("prompt", name) in self.entered: self.entered["prompt", name].set()
        return name   # a named voice is a file: it doesn't run the model

    def generate_audio_stream(self, state, text, stop=None):
        if text in self.scripts:
            yield from self.scripts[text](state, text, stop)
        else:
            with self.work(("piece", text)):
                yield from self.audio(state, text)

    def audio(self, state, text):
        for i in range(3):
            yield types.SimpleNamespace(numpy=lambda i=i: types.SimpleNamespace(reshape=lambda _: (state, text, i)))


class SharedVoice(unittest.TestCase):
    def setUp(self):
        self.pocket, self.voices, self.gates = Pocket(), [], []
        self.choice = listener.VOICE
        self.load = mock.Mock(return_value=self.pocket)
        for patch in (
            mock.patch.object(listener.Voice, "_model", None, create=True),
            mock.patch.object(listener.voicepick, "chosen", lambda: ({"pocket": self.choice}, None, None)),
            mock.patch.object(listener.tts, "provider", return_value=None),
            mock.patch.dict(sys.modules, pocket_tts=types.SimpleNamespace(TTSModel=types.SimpleNamespace(load_model=self.load)),
                            sounddevice=types.SimpleNamespace(query_devices=lambda: [])),
        ):
            patch.start(); self.addCleanup(patch.stop)
        self.addCleanup(self.finish)

    def finish(self):
        for gate in self.gates: gate.set()
        for voice in self.voices:
            voice.made.shutdown()
            voice.loader.shutdown()

    def voice(self):
        v = listener.Voice()
        self.voices.append(v)
        return v

    def drain(self, q):
        out = []
        while (chunk := q.get(timeout=3)) is not None: out.append(chunk)
        return out

    def hear(self, q, text, state=listener.VOICE):
        self.assertEqual(self.drain(q), [(state, text, i) for i in range(3)])

    def watch(self, kind, name):
        event = self.pocket.entered[kind, name] = threading.Event()
        return event

    def hold(self, piece):
        entered, release = self.watch("piece", piece), threading.Event()
        self.gates.append(release)
        def stream(state, text, stop):
            with self.pocket.work(("piece", text)):
                if not release.wait(3): raise RuntimeError("test did not release the piece")
                yield from self.pocket.audio(state, text)
        self.pocket.scripts[piece] = stream
        return entered, release

    def making(self, voice, piece, parts=None):
        picked = threading.Event()
        pick = voice.pick
        def mark(parts):
            choice = pick(parts)
            picked.set()
            return choice
        with mock.patch.object(voice, "pick", mark):
            q = voice.make(piece, parts)
            self.assertTrue(picked.wait(2))
        return q

    def test_two_voices_load_one_model(self):
        a, b = self.voice(), self.voice()
        self.load.assert_called_once_with()
        self.assertIs(a.model, b.model)
        self.assertIsNot(a.stop, b.stop)

    def test_two_voices_built_at_once_load_one_model(self):
        together = threading.Barrier(2)
        def load():
            time.sleep(0.05)
            return self.pocket
        self.load.side_effect = load
        def build():
            together.wait(2)
            return self.voice()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            a, b = pool.submit(build), pool.submit(build)
            self.assertIs(a.result(3).model, b.result(3).model)
        self.load.assert_called_once_with()
        self.assertEqual(self.pocket.overlap, [])

    def test_failed_load_is_retried(self):
        self.load.side_effect = [OSError("load failed"), self.pocket]
        with self.assertRaisesRegex(OSError, "load failed"): self.voice()
        self.assertIs(self.voice().model, self.voice().model)
        self.assertEqual(self.load.call_count, 2)

    def test_two_pieces_take_turns_and_send_every_chunk(self):
        a, b = self.voice(), self.voice()
        entered, release = self.hold("First.")
        second = self.watch("piece", "Second.")
        first_q = a.make("First.")
        self.assertTrue(entered.wait(2))
        second_q = self.making(b, "Second.")
        self.assertFalse(second.wait(0.1))
        release.set()
        self.hear(first_q, "First."); self.hear(second_q, "Second.")
        self.assertEqual(self.pocket.overlap, [])

    def test_cut_stops_and_drains_before_the_next_piece(self):
        a, b = self.voice(), self.voice()
        stopped, ended = threading.Event(), threading.Event()
        advance, finish = threading.Event(), threading.Event()
        self.gates.extend((advance, finish))
        def stream(state, text, stop):
            audio = iter(self.pocket.audio(state, text))
            def work():
                with self.pocket.work(("piece", text)):
                    if stop and stop.wait(2): stopped.set()
                    finish.wait(3)
                ended.set()
            worker = threading.Thread(target=work, daemon=True)
            worker.start()
            yield next(audio)
            advance.wait(3)
            yield from audio   # Pocket can still yield chunks that were already buffered
            worker.join(4)
        self.pocket.scripts["Cut."] = stream
        parts = listener.Parts()
        first_q = a.make("Cut.", parts)
        self.assertEqual(first_q.get(timeout=2), (listener.VOICE, "Cut.", 0))
        parts.cut = True
        advance.set()
        self.assertTrue(stopped.wait(1))
        second = self.watch("piece", "Next.")
        second_q = self.making(b, "Next.")
        self.assertFalse(second.wait(0.1))
        self.assertFalse(ended.is_set())
        finish.set()
        self.assertEqual(self.drain(first_q), [])
        self.assertTrue(ended.is_set())
        self.hear(second_q, "Next.")
        self.assertEqual(self.pocket.overlap, [])

    def test_piece_cut_while_waiting_never_enters_the_model(self):
        a, b = self.voice(), self.voice()
        entered, release = self.hold("First.")
        skipped = self.watch("piece", "Skip.")
        first_q = a.make("First.")
        self.assertTrue(entered.wait(2))
        q = self.making(b, "Skip.")
        self.assertFalse(skipped.wait(0.1))
        b.gen += 1
        release.set()
        self.hear(first_q, "First.")
        self.assertEqual(self.drain(q), [])
        self.assertFalse(skipped.is_set())

    def test_new_free_voice_loads_while_another_speaks(self):
        a, b = self.voice(), self.voice()
        entered, release = self.hold("First.")
        first_q = a.make("First.")
        self.assertTrue(entered.wait(2))
        self.choice = "jane"
        prompt = self.watch("prompt", "jane")
        second_q = self.making(b, "Next.")
        self.assertTrue(prompt.wait(1))
        release.set()
        self.hear(first_q, "First."); self.hear(second_q, "Next.", "jane")
        self.assertEqual(self.pocket.overlap, [])

    def test_chunk_error_drains_the_stream_and_ends_the_queue(self):
        a, b = self.voice(), self.voice()
        drained = threading.Event()
        def broken(): raise RuntimeError("bad chunk")
        def stream(state, text, stop):
            yield types.SimpleNamespace(numpy=broken)
            yield from self.pocket.audio(state, text)
            drained.set()
        self.pocket.scripts["Broken."] = stream
        self.assertEqual(self.drain(a.make("Broken.")), [])
        self.assertTrue(drained.is_set())
        self.hear(b.make("Next."), "Next.")


if __name__ == "__main__":
    unittest.main()
