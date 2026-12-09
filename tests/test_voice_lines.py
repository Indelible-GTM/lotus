"""A hosted Lotus's side of voiceprints that keep improving: only its owner's lines are saved (speaker.save_vector),
only those the live voiceprints name them in with high confidence are sent (refresh.send_lines), and the files go once
used (docs/managed.md, "Voiceprints from a notetaker"). The made-up team's voices are tests/voices.py's.

    .venv/bin/python -m unittest tests.test_voice_lines
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import base64, datetime, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import refresh, service, speaker
from voices import rows, vec


def npz(people, ids=None):
    """[(name, {model: rows})] -> voiceprints.npz bytes as Lotus ID serves them (person_ids included)."""
    b = io.BytesIO()
    np.savez(b, names=np.array([n for n, _ in people]), who=np.concatenate([np.full(len(r["resnet34"]), i) for i, (_, r) in enumerate(people)]),
             person_ids=np.array(ids or [f"id-{n.lower()}" for n, _ in people]),
             **{f"emb_{m}": np.concatenate([r[m] for _, r in people]) for m in ("resnet34", "campp")})
    return b.getvalue()


class Lines(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.spk = os.path.join(self.d, "spk"); os.makedirs(self.spk)
        self.vec = os.path.join(self.spk, "line-vectors")
        self.patches = [mock.patch.object(speaker, "OWNER", os.path.join(self.spk, "owner.json")),
                        mock.patch.object(refresh, "VECTORS", self.vec), mock.patch.object(refresh, "LIVE", os.path.join(self.spk, "voiceprints.npz")),
                        mock.patch.object(service, "SPK", self.spk)]
        for p in self.patches: p.start()
        with open(os.path.join(self.spk, "voiceprints.npz"), "wb") as f:
            f.write(npz([("Maya", rows("maya", 150, 1)), ("Theo", rows("theo", 150, 2))]))

    def tearDown(self):
        for p in self.patches: p.stop()
        shutil.rmtree(self.d)

    def save(self, who, name, n, seed, dur=3.0, day=None):
        rng = np.random.default_rng(seed); t = day or datetime.datetime.now()
        return [speaker.save_vector(t + datetime.timedelta(seconds=i), name, dur, vec(who, rng), self.vec, f"id-{name.lower()}") for i in range(n)]

    def synced(self):
        with open(os.path.join(self.spk, "voiceprints.npz"), "rb") as f: return f.read()

    def files(self): return sorted(os.listdir(self.vec)) if os.path.isdir(self.vec) else []

    def test_only_the_owners_lines_are_saved(self):
        self.assertEqual(self.save("maya", "Maya", 2, 1), [False, False])   # no owner.json, no v1: nothing kept
        service.set_owner({"id": "id-maya", "voice_learn": True}, self.synced())
        with open(os.path.join(self.spk, "owner.json")) as f: self.assertEqual(json.load(f)["name"], "Maya")
        self.assertEqual(self.save("maya", "Maya", 2, 1), [True, True])
        self.assertEqual(self.save("theo", "Theo", 2, 2), [False, False])   # her teammate, in her room: never
        self.assertEqual(self.save("maya", "Maya", 1, 3, dur=1.2), [False])   # too short to use
        # her consent gone (or not her hosted Lotus): owner.json and the waiting lines go
        service.set_owner({"id": "id-maya", "voice_learn": False}, None)
        self.assertFalse(os.path.exists(os.path.join(self.spk, "owner.json"))); self.assertEqual(self.files(), [])
        service.set_owner(None, None)   # Lotus ID away: nothing changes
        service.set_owner({"id": "id-maya", "voice_learn": True}, npz([("Theo", rows("theo", 10, 2))], ["id-theo"]))
        self.assertFalse(os.path.exists(os.path.join(self.spk, "owner.json")))   # she isn't in what was synced

    def test_confident_lines_of_hers_are_sent_and_every_file_goes(self):
        service.set_owner({"id": "id-maya", "voice_learn": True}, self.synced())
        self.save("maya", "Maya", 30, 1)                                   # hers, clearly
        self.save("theo", "Maya", 10, 2)                                   # a wrong name on the machine: Theo's voice
        rng = np.random.default_rng(3); t = datetime.datetime.now()
        for i in range(5):   # a voice halfway between them: named her, but nowhere near STRICT
            v = {m: (lambda x: x / np.linalg.norm(x))(vec("maya", rng)[m] + vec("theo", rng)[m]) for m in ("resnet34", "campp")}
            speaker.save_vector(t, "Maya", 3.0, v, self.vec, "id-maya")
        sent = []
        def post(body): sent.append(body); return 200
        self.assertEqual(refresh.send_lines(post), 30)
        self.assertEqual(len(sent[0]["lines"]), 30); self.assertEqual(set(sent[0]["lines"][0]), {"t", "dur", "emb"})
        e = np.frombuffer(base64.b64decode(sent[0]["lines"][0]["emb"]["campp"]), "<f4"); self.assertEqual(e.shape, (512,))
        self.assertEqual(self.files(), [])
        # Lotus ID away: kept for the next try (renamed aside, so listen.py starts a new file), then sent and gone
        self.save("maya", "Maya", 4, 5)
        self.assertEqual(refresh.send_lines(lambda body: 0), 0)
        self.assertTrue(self.files() and all(f.endswith(".sending") for f in self.files()))
        self.save("maya", "Maya", 2, 6)
        self.assertEqual(refresh.send_lines(post), 6); self.assertEqual(self.files(), [])
        # refused (her consent changed meanwhile): deleted all the same
        self.save("maya", "Maya", 3, 7)
        self.assertEqual(refresh.send_lines(lambda body: 403), 0); self.assertEqual(self.files(), [])

    def test_nothing_goes_without_an_owner(self):
        os.makedirs(self.vec)
        with open(os.path.join(self.vec, "20261205.jsonl"), "w") as f: f.write("{}\n")
        sent = []
        self.assertEqual(refresh.send_lines(lambda b: sent.append(b) or 200), 0)
        self.assertEqual(sent, []); self.assertEqual(self.files(), [])
        self.assertEqual(service.send_lines("tok"), 0)   # the service doesn't even look without owner.json


if __name__ == "__main__":
    unittest.main()
