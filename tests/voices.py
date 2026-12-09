"""Made-up voices for the voiceprint tests: each person (the made-up team's Maya, Theo and Lena, and a guest) is a fixed
direction per model, and a line or window of theirs is that direction plus noise, so speaker.py's centroid scoring
tells them apart as it does real people (about 0.75 to their own centroid, about 0 to anyone else's).

Audio stands in too: a window's loudness says whose it is (LEVEL), and fake_emb turns it into that person's vector."""
import os, zlib
import numpy as np

DIMS = {"resnet34": 256, "campp": 512}
WHO = ("maya", "theo", "lena", "guest")
LEVEL = {"maya": 3000, "theo": 2000, "lena": 2500, "guest": 1600}
_rng = np.random.default_rng(7)
VOICE = {w: {m: (lambda v: v / np.linalg.norm(v))(_rng.normal(size=d)) for m, d in DIMS.items()} for w in WHO}


def vec(who, rng, noise=0.045):
    """{model: unit vector} of one of `who`'s lines."""
    out = {}
    for m, d in DIMS.items():
        v = VOICE[who][m] + rng.normal(0, noise, d); out[m] = (v / np.linalg.norm(v)).astype(np.float32)
    return out


def rows(who, n, seed=0):
    rng = np.random.default_rng(seed)
    vs = [vec(who, rng) for _ in range(n)]
    return {m: np.array([v[m] for v in vs], np.float32) for m in DIMS}


def fake_emb(w):
    """speaker.Embedder's stand-in: the window's loudness picks the voice, its samples seed the noise."""
    level = float(np.abs(w.astype(float)).mean())
    who = min(LEVEL, key=lambda k: abs(LEVEL[k] - level))
    return vec(who, np.random.default_rng(zlib.crc32(w[:64].tobytes())))


def audio(segments, sr=16000, seed=0):
    """[(who, start s, end s)] -> int16 samples, each stretch at its speaker's loudness (silence between)."""
    end = max(b for _, _, b in segments)
    x = np.zeros(int(end * sr) + sr, np.float32)
    rng = np.random.default_rng(seed)
    for who, a, b in segments:
        n = int(b * sr) - int(a * sr)
        x[int(a * sr):int(a * sr) + n] = LEVEL[who] * np.sign(rng.normal(size=n)) + rng.normal(0, 50, n)
    return x.astype(np.int16)


def meeting(turns, step=20.0):
    """[(who, label)] taking turns of `step` s -> (segments for audio(), labels as Fireflies gives them)."""
    segs, labels, t = [], [], 0.0
    for who, label in turns:
        segs.append((who, t, t + step)); labels.append((label, t, t + step)); t += step + 1
    return segs, labels


class Fireflies:
    """Stands in for voiceprints.fireflies_graphql and voiceprints.decode: `meetings` is [(segments, labels)]; each is
    "downloaded" (an empty file in the work folder) while the build still needs rows, as the real one does."""
    def __init__(self, meetings, stats=None):
        self.meetings, self.stats, self.audio, self.paths = meetings, stats or {"listed": len(meetings)}, {}, []

    def graphql(self, company, people, key, per_person, needs=lambda n: True, stats=None, audio_hosts=None):
        if stats is not None: stats.update(self.stats)
        for i, (segs, labels) in enumerate(self.meetings[:per_person]):
            if not needs(people[0]["name"]): return
            path = os.path.join(company, f"m{i}.mp3"); open(path, "wb").close()
            self.audio[path] = audio(segs, seed=i); self.paths.append(path)
            yield f"fireflies m{i}", path, labels

    def decode(self, path, most_s=None):
        return self.audio[path]
