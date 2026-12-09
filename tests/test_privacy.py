"""Privacy defaults (Dec 3): no audio kept, refresh.py from saved vectors of named lines only, and the opt-in "help
improve Lotus" store. No network, no models:

    .venv/bin/python -m unittest tests.test_privacy
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import base64, datetime, glob, importlib, json, os, sys, tempfile, time, unittest
from unittest import mock
import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import archive, improve, listen, refresh, speaker

DIM = {"resnet34": 256, "campp": 512}


class Temp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup)


class NoAudio(Temp):
    def test_listen_keeps_no_audio_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LOTUS_KEEP_AUDIO", None)
            self.assertFalse(importlib.reload(listen).KEEP_AUDIO)
        with mock.patch.dict(os.environ, {"LOTUS_KEEP_AUDIO": "1"}):
            self.assertTrue(importlib.reload(listen).KEEP_AUDIO)
        importlib.reload(listen)

    def test_archive_deletes_leftover_recordings_without_r2(self):
        rec = os.path.join(self.d.name, "recordings"); os.makedirs(rec)
        for n in ("listen-20261201-100000.wav", "listen-20261203-090000.wav", "keep-me.txt"): open(os.path.join(rec, n), "w").close()
        with mock.patch.object(archive, "RECORDINGS", rec):
            self.assertEqual(len(archive.no_audio(dry=True)), 2); self.assertEqual(len(os.listdir(rec)), 3)
            self.assertEqual(len(archive.no_audio()), 2)
        self.assertEqual(os.listdir(rec), ["keep-me.txt"])   # only listen.py's own names are touched

    def test_a_box_that_archived_before_deletes_nothing_when_its_keys_go(self):
        open(os.path.join(self.d.name, "archive.json"), "w").close()
        env = {k: "" for k in archive.R2_VARS}; env["LOTUS_KEEP_AUDIO"] = ""
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["archive.py"]), \
             mock.patch.object(archive, "STATE", os.path.join(self.d.name, "archive.json")), mock.patch.object(archive, "no_audio") as gone:
            import runpy
            with self.assertRaises(SystemExit):
                g = vars(archive).copy(); g["__name__"] = "__main__"
                exec(compile(open(archive.__file__).read().split('if __name__ == "__main__":')[1].replace("\n    ", "\n"), "main", "exec"), g)
            gone.assert_not_called()


def emb(seed):
    r = np.random.default_rng(seed)
    return {m: (lambda x: x / np.linalg.norm(x))(r.standard_normal(d)).astype(np.float32) for m, d in DIM.items()}


class Vectors(Temp):
    def setUp(self):
        super().setUp()
        self.spk = os.path.join(self.d.name, "spk"); self.folder = os.path.join(self.spk, "line-vectors"); os.makedirs(self.spk)
        self.t = datetime.datetime(2026, 12, 3, 14, 0, 5)

    def test_only_named_long_lines_and_only_with_a_v1(self):
        e = emb(1)
        self.assertFalse(speaker.save_vector(self.t, "Maya", 3.0, e, self.folder))   # no v1: refresh has no use for it
        open(os.path.join(self.spk, "voiceprints-v1.npz"), "w").close()
        self.assertFalse(speaker.save_vector(self.t, None, 3.0, e, self.folder))     # unnamed (a guest): never
        self.assertFalse(speaker.save_vector(self.t, "Maya", 1.5, e, self.folder))   # too short for the pool
        self.assertTrue(speaker.save_vector(self.t, "Maya", 3.0, e, self.folder))
        [r] = speaker.read_vectors(os.path.join(self.folder, "20261203.jsonl"))
        self.assertEqual(r["who"], "Maya"); np.testing.assert_allclose(r["emb"]["campp"], e["campp"])

    def test_refresh_pools_confident_vectors_and_deletes_what_it_read(self):
        people = {n: emb(i) for i, n in enumerate(["Maya", "Theo", "Lena"])}
        live = os.path.join(self.spk, "voiceprints.npz")
        rows = {m: np.stack([people[n][m] for n in people]) for m in DIM}
        np.savez(live, names=np.array(list(people)), who=np.arange(3), **{"emb_" + m: rows[m] for m in DIM})
        open(os.path.join(self.spk, "voiceprints-v1.npz"), "w").close()
        old = self.t - datetime.timedelta(days=1)
        speaker.save_vector(old, "Maya", 3.0, people["Maya"], self.folder)
        speaker.save_vector(self.t, "Maya", 3.0, people["Maya"], self.folder)
        speaker.save_vector(self.t, "Theo", 3.0, people["Maya"], self.folder)   # listen named Theo, the vector says Maya: out
        pool = os.path.join(self.spk, "pool.npz")
        with mock.patch.multiple(refresh, LIVE=live, POOL=pool, VECTORS=self.folder):
            st = {"collected_through": (old - datetime.timedelta(hours=1)).isoformat()}
            self.assertEqual(refresh.collect(st, now=self.t + datetime.timedelta(minutes=5)), 2)
            self.assertEqual(sorted(os.listdir(self.folder)), ["20261203.jsonl"])   # yesterday's read and gone
            self.assertEqual(refresh.load(pool)["name"].tolist(), ["Maya", "Maya"])
            self.assertEqual(refresh.purge(["Theo", "Lena"]), 2)                     # Maya's voiceprint deleted: her rows go
            self.assertEqual(len(refresh.load(pool)["name"]), 0)

    def test_vectors_past_their_time_go_even_unread(self):
        os.makedirs(self.folder)
        for d in ("20261128", "20261203"): open(os.path.join(self.folder, d + ".jsonl"), "w").close()
        with mock.patch.object(refresh, "VECTORS", self.folder):
            refresh.prune_vectors(refresh.vector_files(), None, self.t)
        self.assertEqual(os.listdir(self.folder), ["20261203.jsonl"])


KEY = base64.b64encode(bytes(range(32))).decode()


def line(**kw):
    return {"t": "2026-12-03T14:00:05", "conv": "20261203-140000", "who": "Maya", "text": "Ship it Friday.", "dur": 2.5,
            "top": 0.8, "spread": 0.5, "lead": 0.5, "scores": {"Maya": 0.8, "Theo": 0.2, "Lena": 0.1}, **kw}


class Improve(Temp):
    def setUp(self):
        super().setUp()
        p = mock.patch.multiple(improve, STORE=os.path.join(self.d.name, "improve"), CONSENT=os.path.join(self.d.name, "data", "improve.json"))
        p.start(); self.addCleanup(p.stop)
        e = mock.patch.dict(os.environ, {"LOTUS_IMPROVE_KEY": KEY}); e.start(); self.addCleanup(e.stop)
        improve._pruned[0] = time.time()

    def files(self): return glob.glob(os.path.join(improve.STORE, "*.enc"))

    def test_off_by_default_and_fails_closed(self):
        self.assertFalse(improve.keep(line()))                                  # no consent file
        improve.set_consent("Maya", True, now=time.time() - improve.STALE_S - 1)
        self.assertFalse(improve.keep(line()))                                  # a consent nobody re-read lately
        improve.set_consent("Maya", True)
        with mock.patch.dict(os.environ, {"LOTUS_IMPROVE_KEY": ""}): self.assertFalse(improve.keep(line()))   # no key
        self.assertEqual(self.files(), [])

    def test_only_the_opted_in_persons_own_confident_lines(self):
        improve.set_consent("Maya", True)
        self.assertFalse(improve.keep(line(who="Theo")))                         # a teammate
        self.assertFalse(improve.keep(line(who=None, guest="Guest 1")))          # a guest
        self.assertFalse(improve.keep(line(muted=True)))
        self.assertFalse(improve.keep(line(top=0.5, spread=0.1)))                # named, but not beyond doubt
        self.assertTrue(improve.keep(line()))
        [f] = self.files()
        with open(f) as i: raw = i.read()
        self.assertNotIn("Ship it", raw)                                         # sealed
        self.assertEqual(improve.read(f), [{"t": "2026-12-03T14:00:05", "conv": "20261203-140000", "who": "Maya",
                                            "text": "Ship it Friday.", "dur": 2.5}])
        with mock.patch.dict(os.environ, {"LOTUS_IMPROVE_KEY": base64.b64encode(bytes(32)).decode()}):
            self.assertEqual(improve.read(f), [])                                # another key opens nothing

    def test_withdrawing_deletes_everything_given(self):
        improve.set_consent("Maya", True); improve.keep(line()); improve.keep(line(t="2026-12-02T10:00:00"))
        self.assertEqual(len(self.files()), 2)
        improve.set_consent("Maya", False)
        self.assertEqual(self.files(), [])

    def test_ninety_days_and_one_conversation(self):
        improve.set_consent("Maya", True)
        improve.keep(line(t="2026-08-01T10:00:00")); improve.keep(line()); improve.keep(line(conv="other"))
        improve.prune(now=datetime.datetime(2026, 12, 3, 15).timestamp())
        self.assertEqual([os.path.basename(f) for f in self.files()], ["20261203.enc"])
        self.assertEqual(improve.forget("20261203-140000"), 1)
        self.assertEqual([r["conv"] for r in improve.read(self.files()[0])], ["other"])

    def test_service_sync_reads_the_opt_in_from_lotus_id(self):
        import service
        improve.set_consent("Maya", True); improve.keep(line())
        answers = {"on": (200, json.dumps({"person": {"name": "Maya", "improve": True}}).encode()),
                   "off": (200, json.dumps({"person": {"name": "Maya", "improve": False}}).encode()),
                   "gone": (401, b"")}
        with mock.patch.object(service, "lotus_id", return_value=answers["on"]):
            service.sync_improve("tok"); self.assertEqual(improve.consent()["person"], "Maya")
        with mock.patch.object(service, "lotus_id", return_value=answers["off"]):
            service.sync_improve("tok"); self.assertIsNone(improve.consent()); self.assertEqual(self.files(), [])
        improve.set_consent("Maya", True)
        with mock.patch.object(service, "lotus_id", return_value=answers["gone"]):
            service.sync_improve("tok"); self.assertIsNone(improve.consent())


if __name__ == "__main__":
    unittest.main()
