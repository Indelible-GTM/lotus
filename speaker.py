"""Who is talking: names a stretch of speech by voiceprint.

Two open speaker-embedding models (WeSpeaker ResNet34-LM and CAM++-LM, ONNX) turn the first 3 s of an utterance into
voice vectors; a person's score is the cosine to the centroid of their voiceprints (the mean of their rows), averaged
over the two models. The best person is named only when their score, plus how far it stands above the next two, clears
one bar (SPREAD_W, BAR); otherwise None. Files (not in git, biometric): spk/voiceprints.npz (rows: who, emb_resnet34, emb_campp, and the people's
names; voiceprints.py builds it for a company) and spk/models/*.onnx (huggingface.co/csukuangfj/speaker-embedding-models).

Guests tells apart the voices nobody's voiceprint names, within a conversation: "Guest 1", "Guest 2". A guest can be
given a name while they're here (Lotus's name_speaker tool). To be recognised another day they need an account.
Guests' voice vectors live in memory only: dropped once no unknown voice has been heard for GUEST_VISIT_S (end()), never
written to disk or logs.

    .venv/bin/python speaker.py guests          # guests' voices saved before Dec 7 (no longer used)
    .venv/bin/python speaker.py forget NAME     # delete one of them
    .venv/bin/python speaker.py conv [YYYYMMDD] # lines conversation naming would have named (log only), with context
"""
import base64, collections, datetime, json, os, re, sys, threading, time, unicodedata
import numpy as np, onnxruntime as ort
import team, voiceuse

HERE = os.path.dirname(os.path.abspath(__file__))
# A design partner's machine keeps its company's voiceprints with its other company files ($LOTUS_HOME/company/spk, synced
# from the portal by machine/agent.py; its models/ links to the image's). Otherwise they're kept beside the code.
SPK = os.path.join(os.environ["LOTUS_HOME"], "company", "spk") if os.environ.get("LOTUS_HOME") else os.path.join(HERE, "spk")
VOICEPRINTS = os.path.join(SPK, "voiceprints.npz")   # refresh.py keeps improving it on a company's machine
NAMES = team.FILE_NAMES   # the people in a voiceprints.npz that predates its `names` field, in team.json's order
MODELS = {"resnet34": "wespeaker_en_voxceleb_resnet34_LM.onnx", "campp": "wespeaker_en_voxceleb_CAM++_LM.onnx"}
SR = 16000
KEEP_S = 3.0                # only the first 3 s are matched
# Who said it: name the best-scoring person when  top + SPREAD_W * spread >= BAR,  spread = top minus the mean of the
# next two scores. A voice well clear of everyone else is named at a lower score than one that sits close to a second
# person (two voices at once, a TV voice that half-matches everyone). One rule for every company: it knows no names.
# SPREAD_W was fitted 2026-11-10 on 700 labelled lines (held up 1.4-1.9 with each set held out). Centroid scoring
# (2026-12-03; it was the mean of a person's 20 closest rows, BAR 0.72) needs a floor on top as well: a voice unlike
# everyone enrolled (a guest, two at once) drives the other centroid scores near 0, so the spread term alone carried a
# weak top over the bar (0.33 / 0.11 / 0.01 -> 0.77, named). BAR 0.77 and TOP_FLOOR 0.34, set so that no group of
# lines gets more wrong names than the old rule: office board and Lotus ID phone voiceprints x calls and phones (1,199
# lines), 100 hand-labelled Oct board clips and 164 Nov 10 board lines; each half of the lines checked on its own. Over
# all of them, three enrolled: 13 wrong / 250 partner lines Unknown -> 8 / 248. Known limits: fitted on three people with ~800-1000 office voiceprints each and one 120 s Lotus ID cut
# each. With many more people the next two scores sit closer to the top and fewer lines are named. Lines under 1 s were
# few in the data. People with no voiceprint yet are left out of the comparison.
SPREAD_W, BAR, TOP_FLOOR = 1.6, 0.77, 0.34
# Under three people with voiceprints there's nobody to compare against, so the old rule applies: (seconds >= , score >=,
# lead over the runner-up >=), a lead of the score itself for a single person. Score 0.44 for centroid scoring
# (2026-12-03; 0.45 with top-20), the lowest with no group of lines getting more wrong names (0.43 added some with Lotus ID
# phone voiceprints): over every room of one and two, 302 wrong / 1008 Unknown -> 69 / 1098.
BANDS = [(0.5, 0.44, 0.08), (1.0, 0.44, 0.10), (1.5, 0.44, 0.08), (3.0, 0.44, 0.08)]


def voice_key(ln):
    """Who said a line, for everything that's done for someone, or that only someone known may do: their Lotus ID person id,
    or their name with voiceprints that have no ids (a machine not synced from Lotus ID). None: nobody's voiceprint matched.
    Whether a voice is known is this, never whether the line has a name to show."""
    return ln.get("pid") or ln.get("who") or None


HIDDEN = re.compile(r"[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180d\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")   # letters and
                                # marks that show as nothing (Unicode's default ignorables outside category C, and blank braille)


def same(name):
    """A name as a listener hears it: two that differ only in case, spaces, punctuation, accents or what can't be seen are
    the same one."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(name).casefold())
                   if not unicodedata.combining(c) and unicodedata.category(c)[0] in "LMNS" and not HIDDEN.match(c))


MARKS = {**{c: c for c in ":[]()"}, "\u2236": ":", "\ua789": ":"}   # what a line's own notation is made of, and its lookalikes


def clean(name):
    """A name as a line can show it: without what can't be seen, and without what only a line's own notation has, which would
    make it read as someone else's: a time, "(was Guest 2)", "[Ben .40, 0.7s]", a colon ("Ana: yes" saying "do it")."""
    s = "".join(MARKS.get(unicodedata.normalize("NFKC", c), c) for c in " ".join(str(name).split())
                if unicodedata.category(c)[0] != "C" and not HIDDEN.match(c))
    bare = re.sub(r"\([^()]*\)|\[[^\[\]]*\]|\b\d\d:\d\d(:\d\d)?\b", " ", s)
    plain = lambda s: " ".join(re.sub(r"[:\[\]()]", " ", s).split())
    return plain(bare) if any(c.isalnum() for c in bare) else plain(s)   # "(Ana)" is Ana


def usable(name):
    """clean(name), or "" when nobody can be called that: there's no letter or digit in it, or it's what Lotus's own lines,
    notes and unknown voices go by ("Lotus", "Lotus (for Ben)", "Unknown", "Guest 2"). One rule for room_names, guest
    voices (Guests.name) and Lotus ID, on the name as it would be shown."""
    name = clean(name); key = same(name)
    own = key in ("lotus", "jarvis", "unknown", "automated") or re.fullmatch(r"guest\d*", key) or \
        [same(w) for w in name.split()[:2]] in (["lotus", "for"], ["jarvis", "for"])
    return name if any(unicodedata.category(c)[0] in "LN" for c in name) and not own else ""


GUEST = re.compile(r" \(guest( \d+)?\)$")
TAG = re.compile(r" (\d+|\(guest( \d+)?\))$")   # how room_names tells two people with one name apart


def first(name):
    """The first name in a name, as same() has it."""
    return same((name.split() or [""])[0])


def room_names(people, guests=(), me=None, also=""):
    """[(person_id, display name)] -> {person_id: the name the room and the model know them by}, no two the same().
    Anyone may call themselves anything in Lotus ID, so a name is only for showing: who someone is, is their person id.
    - The owner (`me`) keeps their own name (`also`: another they go by here).
    - A friend whose name is also another's, or another's first name, is numbered, so neither is left with the plain one:
      "Sara 1" and "Sara 2" (from 2 when the other is the owner).
    - A guest (in only through the room's code) is "Sara (guest)", and changes nobody else's name.
    - Never empty, and never one of Lotus's own (usable): someone with no name to use is "Friend 1", the owner "Owner".
    It goes by person id, not the list's order, so the names are the same each time, and names given this way stay as they
    are (Lotus ID does it, then the machine)."""
    people = sorted(people, key=lambda x: (x[0] != me, x[0] in guests, x[0]))
    plain = {p for p, n in people if not usable(n) or p in guests and GUEST.search(n)}   # no name to use, or already marked
    also = usable(also)
    people = [(p, usable(n) or ("Owner" if p == me else "Friend")) for p, n in people]
    keys = {p: {same(n), first(n)} | ({same(also), first(also)} if also and p == me else set()) for p, n in people}
    taken, out = set().union(*keys.values()), {}
    for p, n in people:
        guest, key = p in guests, same(n)
        others = [q for q in keys if q != p and key in keys[q] and (guest or q not in guests)]
        if p != me and (others or p in plain):
            base, i = n, 2 if me in others and not guest else 1
            while same(n := f"{base} {i}" if not guest else f"{base} (guest)" if i == 1 else f"{base} (guest {i})") in taken: i += 1
            taken.add(same(n))
        out[p] = n
    return out


def labelled(people, guests=()):
    """A voiceprints.npz's [(name, Lotus ID person id or "")] with the names room_names gives: the one rule for both readers
    of the file, SpeakerID and listener.people. The owner is the person this machine is paired to: nobody else gets their
    name, even when they have no voiceprint or have changed it since (the machine keeps the name they paired with, and
    the day's prompts may too). A file with no person ids (not from Lotus ID) keeps its names."""
    known = {p: n for n, p in people if p}
    if not known: return people
    import wizard   # only on a Lotus machine: Lotus ID's image has no wizard.py, and reads no such file
    me = wizard.device().get("person") or {}
    if me.get("id") and me.get("name"): known.setdefault(me["id"], me["name"])
    names = room_names(known.items(), guests, me.get("id"), me.get("name") or "")
    return [(names.get(p, n), p) for n, p in people]


def guest_ids(d):
    """The person ids a voiceprints.npz's arrays mark as guests (docs/room.md, "Joining a room"); an older file marks none."""
    return {str(p) for p, g in zip(d["person_ids"], d["guests"]) if int(g)} if "guests" in d and "person_ids" in d else set()


def begins(n, name):
    """Whether `name` is only the start of the name n: "Sara" of "Sara 1", "Sara (guest)" or "Sara Khan"."""
    return bool(same(name)) and any(same(" ".join(n.split()[:i])) == same(name) for i in range(1, len(n.split())))


def called(name, names):
    """(the one of `names`, all different, that is `name`, or None; else those that begin with it). For a name the model
    gives: without the first, it's asked which person is meant."""
    one = next((n for n in names if same(name) and same(n) == same(name)), None)
    return one, [] if one else [n for n in names if begins(n, name)]


def namesakes(names):
    """Those of `names` that room_names gave a number or "(guest)" because someone else here has the name too."""
    base = {n: TAG.sub("", n) for n in names}
    return [n for n in names if base[n] != n and any(m != n and same(base[n]) in (same(base[m]), first(m)) for m in names)]


def aloud(name, names):
    """What to call someone out loud, when speaking to them: "Sara", not "Sara 1" or "Sara (guest)" (`names`: the people here who
    share a name, as namesakes has them). "" for someone who is only "Friend 1" here."""
    base = TAG.sub("", name)
    if base != name and same(base) == "friend": return ""
    return base if name in names or GUEST.search(name) else name


OUT_LOUD = ("That number or \"(guest)\" is only for the lines, your tools and you: never say it out loud. To one of them, say the plain name "
            "(\"Sara\") or none. To tell them apart, or ask which one, use their last names if they have different ones (\"Sara Lind "
            "or Sara Moreno?\"), else natural words (\"you, or the other Sara?\").")


def which(name, names):
    """What a tool answers when the name it was given may be any of `names`."""
    return (f"which {' '.join(str(name).split())} is meant? Here: {', '.join(names)}. Ask, then call it again with the name "
            "exactly as written here. " + OUT_LOUD)


def centroids(rows):
    """{model: [rows of each person]} -> {model: [unit centroid of each person, or None without rows]}. A person's score
    is the cosine to their centroid (refresh.py scores pool lines and check sets the same way)."""
    return {m: [_unit(np.asarray(R, np.float32).mean(0)) if len(R) else None for R in per] for m, per in rows.items()}


def _mel_banks(n_mels=80, n_fft=512, lo=20.0, hi=SR / 2):
    mel = lambda f: 1127.0 * np.log(1.0 + f / 700.0)
    m_lo, m_hi = mel(lo), mel(hi); d = (m_hi - m_lo) / (n_mels + 1)
    left = m_lo + np.arange(n_mels)[:, None] * d
    m = mel(SR / n_fft * np.arange(n_fft // 2))[None, :]
    up, down = (m - left) / d, (left + 2 * d - m) / d
    return np.pad(np.maximum(0.0, np.minimum(up, down)), ((0, 0), (0, 1)))   # (80, 257); Nyquist bin unused


BANKS, WINDOW = _mel_banks(), np.hamming(400)


def fbank(x):
    """Kaldi-style log-mel features (80 bins, 25/10 ms, Hamming, pre-emphasis 0.97), mean-subtracted: the front end
    the two models were trained with (matches torchaudio.compliance.kaldi.fbank)."""
    x = x.astype(np.float64)
    n = 1 + (len(x) - 400) // 160
    f = x[np.arange(400)[None, :] + 160 * np.arange(n)[:, None]]
    f = f - f.mean(1, keepdims=True)
    f = np.concatenate([f[:, :1] * 0.03, f[:, 1:] - 0.97 * f[:, :-1]], 1) * WINDOW
    p = np.abs(np.fft.rfft(f, 512)) ** 2
    e = np.log(np.maximum(p @ BANKS.T, np.finfo(np.float32).eps))
    return (e - e.mean(0)).astype(np.float32)


# Two threads share the work of one look, but on a hosted machine's one CPU they get in each other's way: a 3 s look took 432 ms
# with two and 209 ms with one (2026-12-07, performance-1x), and a low-priority look with two took 8.8 s instead of 0.9.
THREADS = min(2, len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 2)


class Embedder:
    """The two models and their front end: audio -> a unit voice vector per model. voiceprints.py enrols with it too,
    so enrolment and live scoring can't drift apart."""
    def __init__(self, threads=None):
        so = ort.SessionOptions(); so.intra_op_num_threads = threads or THREADS; so.log_severity_level = 3
        self.sess = {m: ort.InferenceSession(os.path.join(SPK, "models", f), so, providers=["CPUExecutionProvider"])
                     for m, f in MODELS.items()}

    def embed(self, x):
        f = fbank(x)[None]
        out = {}
        for m, s in self.sess.items():
            e = s.run(None, {s.get_inputs()[0].name: f})[0].reshape(-1)
            out[m] = e / (np.linalg.norm(e) + 1e-9)
        return out

    __call__ = embed


class SpeakerID(Embedder):
    lock = threading.Lock()   # identify runs on two threads (voicelevels.LongLooks), and either may find a new set
    def __init__(self, path=VOICEPRINTS, threads=None):
        super().__init__(threads)
        self.path, self.checked = path, time.time()
        self.load()

    def load(self):
        mtime = os.path.getmtime(self.path)
        d = np.load(self.path, allow_pickle=True)
        names = [str(n) for n in d["names"]] if "names" in d.files else list(NAMES)
        ids = [str(p) for p in d["person_ids"]] if "person_ids" in d.files else [""] * len(names)   # Lotus ID wrote it
        who = d["who"]   # once: each d[...] reads the file again
        here = [p for p in range(len(names)) if (who == p).any()]   # with rows, as wizard.voiceprint_people lists them
        for p, (n, _) in zip(here, labelled([(names[p], ids[p]) for p in here], guest_ids(d))): names[p] = n
        rows = {m: [d["emb_" + m][(who == p) & ~np.isnan(d["emb_" + m][:, 0])] for p in range(len(names))] for m in MODELS}
        cent = centroids(rows)   # only the centroids are kept: identify scores against them
        # all read before any is set: a failed reload leaves the old set whole
        have = [p for p in range(len(names)) if all(cent[m][p] is not None for m in MODELS)]   # people with voiceprints
        self.names, self.ids, self.cent, self.have, self.mtime = names, ids, cent, have, mtime
        by = {}
        for p in have: by.setdefault(same(names[p]), []).append(ids[p] or names[p])
        self.by_name = {n: k[0] for n, k in by.items() if len(k) == 1}   # for called(), which mustn't wait for a reload

    def identify(self, pcm, keep=KEEP_S):
        """int16 utterance -> {name (None when unsure), pid, near, top, lead, spread, scores}. near is whose voice is closest, sure or not (likely). pid is who it is, their Lotus ID
        person id (None when unsure, or with voiceprints not from Lotus ID); name is what they're called here. keep: how many seconds of it are matched (voicelevels' long look: more than KEEP_S, by the same rule)."""
        with self.lock:
            if time.time() - self.checked > 5:    # refresh.py or the sync swapped in a new set: use it, no restart (a stat)
                self.checked = time.time()
                try:
                    if os.path.getmtime(self.path) != self.mtime: self.load(); print(f"voiceprints reloaded from {self.path}")
                except Exception as e: print(f"voiceprints not reloaded ({type(e).__name__}: {e})")
            names, ids, cent, have = self.names, self.ids, self.cent, self.have   # one set for the whole look
        dur = len(pcm) / SR
        out = {"name": None, "pid": None, "top": None, "lead": None}
        if dur < BANDS[0][0]: return out
        embs = self.embed(pcm[: int(keep * SR)])
        out["emb"] = embs   # for Guests (listen.py); never written to the lines log
        if not have: return out
        sc = {p: float(np.mean([cent[m][p] @ embs[m] for m in MODELS])) for p in have}
        order = sorted(have, key=sc.get, reverse=True); o = [sc[p] for p in order]; top = o[0]
        lead = top - o[1] if len(o) > 1 else top
        spread = top - float(np.mean(o[1:3])) if len(o) > 1 else top
        if len(o) >= 3: named = top + SPREAD_W * spread >= BAR and top >= TOP_FLOOR
        else: _, need_top, need_lead = [b for b in BANDS if min(dur, KEEP_S) >= b[0]][-1]; named = top >= need_top and lead >= need_lead
        # value: how near the line came to the naming bar, for Guests. Only the three-or-more rule has one: with one
        # person enrolled spread is the score itself, so 2.6 x score would call every voice "nearly them".
        out.update(near=ids[order[0]] or None, enrolled=len(o), name=names[order[0]] if named else None, pid=(ids[order[0]] or None) if named else None, top=round(top, 3), lead=round(lead, 3), spread=round(spread, 3),
                   value=round(top + SPREAD_W * spread, 3) if len(o) >= 3 else None, scores={names[p]: round(sc[p], 3) for p in have},
                   by_key={ids[p] or names[p]: sc[p] for p in have})   # scores as voice_key has people, for whoshere: two may share a name
        return out

    def called(self, name):
        """Who with a voiceprint is called this here, as voice_key has them; None if nobody is, or more than one."""
        return self.by_name.get(same(name))


def load(threads=None):
    """SpeakerID, or None (Lotus runs without speaker ID) if the voiceprints or models aren't in spk/."""
    try:
        return SpeakerID(threads=threads)
    except Exception as e:
        print(f"speaker ID off ({type(e).__name__}: {e})"); return None


# ---------------------------------------------------------------- line vectors (refresh.py)
# refresh.py improves a company's voiceprints from what the board hears. It used to re-read the audio, which meant
# keeping it; now listen.py saves the voice vectors identify already computed, for lines it named an enrolled person
# only (never an unnamed or guest line), and only where refresh.py has a v1 to rebuild on. refresh.py reads them, then
# deletes the days it has read; any older than VECTOR_KEEP_H go regardless (a machine where refresh stopped).
# A hosted Lotus has no v1: Lotus ID holds its person's voiceprint and improves it (docs/managed.md,
# "Voiceprints from a notetaker"). There service.py writes owner.json (whose Lotus this is, and that they agreed to it) and only the
# owner's lines are saved, for refresh.send_lines to send on; nobody else's ever are.
VECTORS = os.path.join(SPK, "line-vectors")
V1 = os.path.join(SPK, "voiceprints-v1.npz")
OWNER = os.path.join(SPK, "owner.json")
VECTOR_MIN_S = 2.0      # refresh.MIN_S: shorter lines never join its pool
VECTOR_KEEP_H = 48


def owner(spk=None):
    """The Lotus ID person id of whose hosted Lotus this is, from owner.json, if their lines go to Lotus ID; else None."""
    try:
        with open(os.path.join(spk, "owner.json") if spk else OWNER) as f: return json.load(f).get("person_id") or None
    except (OSError, ValueError, AttributeError): return None


def save_vector(t, name, dur, emb, folder=None, pid=None):
    """One named line's vectors to line-vectors/YYYYMMDD.jsonl. Nothing for an unnamed line, a short one, or where
    nothing uses it: no voiceprints-v1.npz for refresh.py, and on a hosted Lotus anyone but its owner (by `pid`)."""
    folder = folder or VECTORS
    spk = os.path.dirname(folder)
    if pid or name: voiceuse.note(spk, name, t, pid)   # any named line: that they were heard today, for Lotus ID (voiceuse.py)
    if not (pid or name) or not emb or dur < VECTOR_MIN_S: return False
    if not os.path.exists(os.path.join(spk, "voiceprints-v1.npz")) and (not pid or pid != owner(spk)): return False
    os.makedirs(folder, mode=0o700, exist_ok=True)
    rec = {"t": t.isoformat(timespec="seconds"), "who": name, "pid": pid, "dur": round(float(dur), 2),
           "emb": {m: base64.b64encode(np.asarray(emb[m], "<f4").tobytes()).decode() for m in MODELS}}
    with open(os.path.join(folder, f"{t:%Y%m%d}.jsonl"), "a") as f: f.write(json.dumps(rec) + "\n")
    return True


def read_vectors(path):
    """A line-vectors file's records, each with emb as {model: float32 array}. A torn last line is skipped."""
    out = []
    with open(path) as f:
        for l in f:
            try: r = json.loads(l); r["emb"] = {m: np.frombuffer(base64.b64decode(r["emb"][m]), "<f4") for m in MODELS}
            except (ValueError, KeyError, TypeError): continue
            out.append(r)
    return out


# ---------------------------------------------------------------- guests
# Every voice no voiceprint names used to be "Unknown", so two guests at a demo read as one. Guests clusters those
# voices within a conversation, online: each line's voice vectors (the same two models, from identify) are compared with
# the centroid of each voice heard so far in it, by cosine averaged over the two models. The closest at GUEST_SIM or
# more takes the line; otherwise it stays Unknown until GUEST_AGREE lines match a pending voice at the same bar.
# That makes the next "Guest <n>", and the stored transcript labels its earlier lines too. At most GUEST_MAX pending
# voices are kept, dropping the oldest first. A line under GUEST_MIN_S stays Unknown and is left out: a short
# line's vectors are too noisy (on the board's lines, a third of the 1-1.5 s ones that joined a voice joined the wrong one).
# Measured 2026-11-18 on 3,419 board lines (Nov 17-18), README "Guest voices": on the partners' 1,481 named lines with
# the names hidden, 0.35 put 1.6% of lines under another person's label and gave each person 1.9 labels a conversation;
# 0.30 merged 2.4% (1.6 labels), 0.25 5.5%. A split is cheaper than a merge: Lotus can give both labels one name, and a
# label two people share is how a guest gets someone else's name. On 19 older office recordings (USB, Oct 28 - Nov 2)
# 0.35 merged none of 1,000 lines and 0.30 one.
# The partners' own named lines are clustered too, as voices of their own: a partner's line the bar left Unknown then
# lands on their voice and stays Unknown, instead of becoming a guest. A line that nearly cleared the naming bar
# (identify's value at GUEST_NEAR or more) never gets an unnamed guest label either, for the same reason: it stays
# Unknown with its scores, which Lotus reads. A voice Lotus gave a name keeps it. Labels never name anyone in `who`: code that acts on a partner (opening a conversation,
# "Lotus" on a call, refresh.py's pool) still sees an unrecognised voice.
# A visit, not a conversation, is how long a guest stays the same guest: a conversation ends at 2 minutes of quiet
# (listen.CONV_GAP), and a guest who sat through one was a new Guest after it, and was told again (notice.py) that Lotus is
# listening: on one hosted Lotus, 7 of 28 times within 10 minutes of the last (Dec 3-8). So the voices, pending ones too, are
# kept in memory across conversations and dropped once no unknown voice has been heard for GUEST_VISIT_S (end(), from
# listen.py's loop). Replayed on the Nov 10 board session with one person enrolled and lulls made (tests/e2e/guests_replay.py):
# two guests got 7 and 9 labels before, 2 after, and no more lines under the wrong label. A guest's voice
# is never written anywhere, whatever they say: only someone with an account is recognised another day (name()). Their labels stay until the
# next conversation after that, so Lotus can still name a guest at wrap-up; the numbers run on: Lotus's session is the whole day, and a
# second "Guest 1" two hours later would read as the first one back. Across a restart too: listen.py starts the count
# from the day's lines log (`start`).
# Settings (environment, so a machine can be tuned without a release): LOTUS_GUESTS=0 turns it off.
def _env(name, default, cast=float):
    try: return cast(os.environ[name])
    except (KeyError, ValueError): return default


GUESTS = os.path.join(SPK, "guests.npz")   # voices guests agreed to have kept, until Dec 7: never matched or added to, only listed and deleted (_main)
GUEST_ON = os.environ.get("LOTUS_GUESTS", "1") != "0"
GUEST_SIM = _env("LOTUS_GUEST_SIM", 0.35)     # cosine to a voice's centroid that joins it
GUEST_KNOWN = _env("LOTUS_GUEST_KNOWN", 0.45) # cosine of a guest voice to the voiceprint of someone who joined by room code that gives it their name (visits.relabel)
GUEST_MIN_S = _env("LOTUS_GUEST_MIN_S", 1.5)  # shorter lines stay Unknown and never move a centroid
GUEST_NEAR = _env("LOTUS_GUEST_NEAR", 0.56)   # identify's value (top + SPREAD_W * spread) from which a line is likely a partner
                                               # (0.55 with top-20; 0.56 keeps the same 8% of outsiders above it, 2026-12-03)
GUEST_MAX = _env("LOTUS_GUEST_MAX", 8, int)   # guests per visit; past it a new voice stays Unknown (a TV with many voices)
GUEST_AGREE = _env("LOTUS_GUEST_AGREE", 2, int)   # lines of one unknown voice before it is a guest; 1 labels it at once
GUEST_VISIT_S = _env("LOTUS_GUEST_VISIT_S", 30 * 60)   # quiet from unknown voices that ends a visit: their vectors go then
# Conversation naming, log only (2026-12-03): a partner's line the bar left Unknown that lands on that partner's own voice
# in this conversation (the voice of the lines identify named them) at CONV_SIM or more, CONV_MARGIN above the next voice,
# would take their name. For now `would` only goes in the lines log as conv_who (`speaker.py conv` lists them for a
# spot-check); `who` stays None. Replayed (logs/eval/voice-clone-20261203: conv_naming.py, call_conv.py, replay_guests.py):
# the 6 Fireflies calls with 7 people enrolled, Unknown 512 -> 286 lines and wrong names 3 -> 3; the Nov 10 board session
# 16 -> 11, the Oct board clips 24 -> 21, no new wrong names. A looser margin (0.10) named a guest who sounded like a partner
# as that partner. LOTUS_CONV_NAMING=off turns the logging off.
CONV_SIM = _env("LOTUS_CONV_SIM", 0.45)
CONV_MARGIN = _env("LOTUS_CONV_MARGIN", 0.15)
CONV_LOG = os.environ.get("LOTUS_CONV_NAMING", "log") != "off"
# Who a line the bar left Unknown most likely is (likely), for a request of theirs, never to name them. Clear of the runner-up by
# LIKELY_LEAD, the most BANDS asks for: two people with close voices leave a line nobody's, which GUEST_NEAR's value alone
# wouldn't (it goes by the mean of the next two). With three or more enrolled, GUEST_NEAR too: 14 of 19 partners' Unknown lines
# were at it or above, 3 of 25 outsiders' (docs/architecture.md, 2026-11-18). With fewer there's no such value, and LIKELY_TOP
# stands in: at 0.40, strangers' lines were kept from a guest label far more often, but one with a label is never asked
# about here. How often the lead holds back the right person isn't measured.
LIKELY_LEAD, LIKELY_TOP = 0.10, 0.40
LABEL = re.compile(r"guest\s*#?\s*(\d+)", re.I)


def _unit(v):
    return v / (np.linalg.norm(v) + 1e-9)


def how_to_be_known():
    """What Lotus is told when a guest wants to be recognised another day."""
    import wizard
    site = wizard.site()
    return ("You don't keep the voice of anyone without an account, even if they say yes. Tell them, in a few words, that to be "
            "recognised next time they can make their own account" + (f" at {re.sub(r'^https?://', '', site)}" if site else "") + " and record their voice there.")


def likely(ln):
    """Who an unnamed line (listen.py's record of it) is most likely from, their Lotus ID person id, or None. Never by name:
    two people here may share one."""
    if voice_key(ln) or ln.get("guest"): return None
    if ln.get("conv_pid"): return ln["conv_pid"]   # their own voice in this conversation, CONV_MARGIN clear of the next
    s = ln.get("scores") or {}
    if not s or (ln.get("lead") or 0) < LIKELY_LEAD: return None
    near = ln["top"] + SPREAD_W * ln["spread"] >= GUEST_NEAR if ln.get("enrolled", len(s)) >= 3 else ln["top"] >= LIKELY_TOP
    return ln.get("near") if near else None


class Guests:
    """Per-conversation voices for the lines identify leaves Unknown. listen.py calls assign() once per line, in order;
    Lotus's name_speaker tool calls name() from the listener's thread, hence the lock."""
    def __init__(self, partners=(), sim=None, min_s=None, near=None, most=None, start=0, agree=None):
        self.partners, self.would, self.joined = list(partners), None, None
        self.was = None   # nobody is recognised from another day any more; listen.py still reads it
        self.sim = GUEST_SIM if sim is None else sim
        self.min_s = GUEST_MIN_S if min_s is None else min_s
        self.near = GUEST_NEAR if near is None else near
        self.most = GUEST_MAX if most is None else most
        self.agree = max(1, GUEST_AGREE if agree is None else agree)
        self.lock, self.conv, self.voices, self.n = threading.Lock(), None, [], start   # start: guests numbered before a restart
        self.visit, self.heard_at = 0, 0.0   # which visit (notice.py tells each once), and when an unknown voice was last heard
        self.pending, self.dropped, self.short, self.before = [], 0, 0, {}

    # -- clustering
    def score(self, emb, centroid):
        return float(np.mean([emb[m] @ centroid[m] for m in MODELS]))

    @staticmethod
    def centroid(v):
        return {m: _unit(v["sum"][m]) for m in MODELS}

    def held(self):
        """A guest's voice is still in memory (partners' own voices are the conversation's: assign drops them)."""
        return bool(self.pending) or any(v["sum"] is not None and not v["partner"] for v in self.voices)

    def expire(self, now=None):
        """listen.py, as it reads audio, quiet or not: the visit is over once no unknown voice has been heard for GUEST_VISIT_S."""
        if self.held() and (now or time.time()) - self.heard_at >= GUEST_VISIT_S: self.end()

    def end(self):
        """The visit is over: every voice's vectors go. Labels and names stay (wrap-up may still name a guest)."""
        with self.lock:
            if self.held(): self.visit += 1
            for v in self.voices:
                if not v["partner"]: v["sum"] = None   # a partner's own voice is the conversation's, and may still be talking
            self.pending.clear()

    def summary(self, conv):
        with self.lock:
            labels = {}
            if self.conv != conv: return {"labels": labels, "pending": 0, "short": 0}
            for v in self.voices:
                if not v["partner"] and (n := v["lines"] - self.before.get(id(v), 0)): labels[v["label"]] = labels.get(v["label"], 0) + n
            return {"labels": labels, "pending": self.dropped + len(self.pending), "short": self.short}

    def assign(self, conv, emb, dur, partner=None, value=None, text=None, ref=None):
        """A line's guest label ("Guest 2", or the name it was given), or None: Unknown, or a partner's own line
        (`partner`, who identify says it is: listener.voice_key). A new visit starts with no voices; the numbers run on.
        `text` isn't used or kept. `ref` lets the stored transcript find a pending line once its voice is labelled.
        `self.would` is the partner conversation naming would give this Unknown line (CONV_SIM, CONV_MARGIN), else None.
        `self.joined` is the guest voice the line is now part of, else None: name() may give it a name later (whoshere)."""
        with self.lock:
            self.would = self.joined = self.new = None
            self.candidate, self.from_lines = False, []
            if conv != self.conv:   # the visit's voices carry on into the next conversation; once they're gone, their labels go too
                self.conv, self.dropped, self.short, self.pending = conv, 0, 0, []   # two lines agree within one conversation, so the first
                # line's label reaches its transcript (store.rows); a partner's own voice is the conversation's (conversation naming)
                self.voices = [v for v in self.voices if not v["partner"]] if self.held() else []
                self.before = {id(v): v["lines"] for v in self.voices}   # summary counts this conversation's lines only
            if dur < self.min_s:
                if not partner: self.short += 1
                return None
            if not emb: return None
            near = value is not None and value >= self.near
            if not partner and not near: self.heard_at = time.time()
            if partner:
                v = next((v for v in self.voices if v["partner"] == partner), None)
                if v is None: self.voices.append(self.voice(partner, emb, partner=partner))
                else: self.add(v, emb)
                return None
            ranked = sorted(((self.score(emb, self.centroid(v)), v) for v in self.voices if v["sum"] is not None),
                            key=lambda c: -c[0])
            s, best = ranked[0] if ranked else (-1.0, None)
            if s < self.sim: best = None
            if best is not None and best["partner"]:   # a partner's voice the bar missed: stays Unknown
                if CONV_LOG and s >= CONV_SIM and s - (ranked[1][0] if len(ranked) > 1 else -1.0) >= CONV_MARGIN:
                    self.would = best["partner"]
                return None
            if best is not None:
                if near and not best["named"]: return None   # nearly a partner: Unknown, unless the voice was given a name
                self.add(best, emb); self.joined = best; self.heard_at = time.time()   # a named guest's near line too
                return best["label"]
            if near: return None
            if sum(1 for v in self.voices if not v["partner"] and v["sum"] is not None) >= self.most: return None   # (a visit can end mid-conversation)
            pending, i = max(((self.score(emb, self.centroid(v)), i) for i, v in enumerate(self.pending)),
                             default=(-1.0, None), key=lambda p: p[0])
            if i is not None and pending >= self.sim:
                v = self.pending[i]
                self.add(v, emb)
                if v["lines"] >= self.agree:
                    self.pending.pop(i)
                    self.from_lines = v.pop("refs")
                else:
                    if ref is not None: v["refs"].append(ref)
                    self.candidate = True
                    return None
            else:
                pending, v = None, self.voice(None, emb)
                if self.agree > 1:
                    v["refs"] = [] if ref is None else [ref]
                    self.pending.append(v)
                    if len(self.pending) > self.most: self.pending.pop(0); self.dropped += 1
                    self.candidate = True
                    return None
            self.n += 1
            v["label"] = f"Guest {self.n}"
            self.joined = v; self.voices.append(v)
            scores = {"voice": next((s for s, x in ranked if not x["partner"]), None), "pending": pending,
                      "partner": next((s for s, x in ranked if x["partner"]), None)}
            self.new = {k: round(s, 3) if s is not None else None for k, s in scores.items()}
            return v["label"]

    def voice(self, label, emb, partner=None):
        return {"label": label, "partner": partner, "named": False, "lines": 1, "sum": {m: np.array(emb[m], np.float64) for m in MODELS}}

    def add(self, v, emb):
        v["lines"] += 1
        for m in MODELS: v["sum"][m] = v["sum"][m] + emb[m]

    def labels(self):
        with self.lock: return [v["label"] for v in self.voices if not v["partner"]]

    def name(self, label, name, remember=False, consent=None):
        """Gives a guest voice of the current conversation a name: its next lines carry it, until the conversation ends.
        No voice is ever kept. `remember`, which an older listener.py can still ask for, is answered with how to be
        recognised instead. Returns {conv, label, name, remembered: False}, with `error` too for that answer, or {error}."""
        tag = GUEST.search(str(name or ""))   # a code guest's own name here (visits.Team.relabel)
        name = clean(name or "")[:40].strip()
        if usable(name) and tag: name += tag[0]
        with self.lock:
            here = [v for v in self.voices if not v["partner"]]
            want = " ".join(str(label or "").split()).lower()
            m = LABEL.fullmatch(want)
            v = next((v for v in here if v["label"].lower() == want or (m and v["label"] == f"Guest {int(m.group(1))}")), None)
            if v is None:
                return {"error": f"No {label or 'such voice'} in this conversation" +
                                 (f" (its guests: {', '.join(x['label'] for x in here)})." if here else " (no guests heard in it).")}
            if not usable(name):
                return {"error": f"\"{name}\" isn't a name to give a voice."}
            partner = next((p for p in self.partners if p.lower() == name.lower()), None)
            old, v["label"], v["named"] = v["label"], partner or name, True
            out = {"conv": self.conv, "label": old, "name": v["label"], "remembered": False}
            if remember and not partner: out["error"] = f"{old} is {v['label']} while they're here, but not after. {how_to_be_known()}"
            return out


# ---------------------------------------------------------------- a second voice at one call participant's mic
# On a call each line comes on one participant's audio stream and is theirs by default (call.py). But two people can
# share a mic: someone else in the room speaking through a participant's laptop was taken for them. MicVoices checks
# each line of one stream against a small set of voices that may be at that mic (the participant, and the people on the
# call owner's People list: call.VoiceCheck picks them) and renames a line only when a second voice is clear:
#   - someone known: their score clears MIC_FLOOR, stands MIC_OVER above the participant's own and MIC_APART above
#     everyone else's, and the line isn't close (MIC_SELF_MAX) to the participant's own voice on this call;
#   - nobody known: the line is far from the participant's voice on this call (MIC_GUEST_SELF), low on their print
#     (MIC_GUEST_OWN) and under MIC_FLOOR on everyone's, and MIC_GUEST_LINES such lines agree (MIC_GUEST_SIM) before
#     the voice is called a guest; its earlier lines are renamed then (`earlier`). Until then such a line keeps the
#     participant's name but is `unsure` (call.py lets it wake nothing).
# A weak score alone never renames: call audio is compressed and a person's own lines score low on a phone-made
# voiceprint. "The participant's voice on this call" is the centroid of their lines that scored as them (MIC_OWN, and
# top of the set), used once MIC_SELF_N are in: same codec and room as the line, which a voiceprint isn't.
# Tuned 2026-12-05 on real call audio: the 6 Fireflies team calls of Oct (mixed MP3, Fireflies' sentence labels, lines
# of 1 s+ with no one else within 0.3 s, first 3 s as identify takes), each partner's lines of a call as one stream with
# another speaker's lines spliced in (a third of as many, at random places, three seeds; also as the stream's first
# lines). Partners' prints: their Lotus ID phone prints (120 s); four others built from 120 s of their call speech.
# With the three partners as the People list (phone prints): of the partners' own lines (2,559, each in 7 streams),
# none renamed and none a guest; a known second voice renamed right on 80% of its lines, never to someone else; an outsider (5 people) a guest on ~50% of their spliced lines, and given
# a partner's name on 3 of 8,517 (0.04%: one outsider whose voice is near a partner's). With seven on the list (four with
# call-made prints, which match call audio better than phone prints do), known voices 85-88% right; one partner line
# renamed (a Fireflies line whose first seconds are another speaker over them, so likely right). Looser margins
# (0.20 / 0.15) caught 86% of known voices but named outsiders as partners on 57 of 8,517 lines (0.7%). The settings
# were chosen on all six calls; each half of the calls on its own (a check of stability, not held out) gave the same:
# no partner line renamed, known voices 76% and 80%. MIC_FLOOR is above identify's TOP_FLOOR (0.34): at 0.34, with
# these margins, outsiders were named as partners several times as often. Not measured: Recall's
# per-participant audio itself (Fireflies' mix stands in), a second voice farther from the mic than its owner, voices
# alike by family, Meet's noise suppression on a second voice, and the CPU of a check per line on a hosted machine.
# Settings by environment, as Guests'; LOTUS_MIC_VOICES=0 turns the check off (every line is its participant's, as
# before). Vectors stay in memory for the call only.
MIC_ON = os.environ.get("LOTUS_MIC_VOICES", "1") != "0"
MIC_MIN_S = _env("LOTUS_MIC_MIN_S", 1.5)       # shorter lines are always the participant's (too few seconds to tell)
MIC_FLOOR = _env("LOTUS_MIC_FLOOR", 0.40)      # a known second voice scores at least this...
MIC_OVER = _env("LOTUS_MIC_OVER", 0.25)        # ...this far above the participant's own score...
MIC_APART = _env("LOTUS_MIC_APART", 0.20)      # ...this far above anyone else's...
MIC_SELF_MAX = _env("LOTUS_MIC_SELF_MAX", 0.50)   # ...and under this to the participant's voice on this call
MIC_OWN = _env("LOTUS_MIC_OWN", 0.30)          # a line scoring this on the participant's print (and top) is theirs: it
                                               # builds their voice on this call
MIC_SELF_N = _env("LOTUS_MIC_SELF_N", 3, int)  # their lines before that voice is used
MIC_GUEST_SELF = _env("LOTUS_MIC_GUEST_SELF", 0.15)   # an unknown second voice: under this to the participant's voice...
MIC_GUEST_OWN = _env("LOTUS_MIC_GUEST_OWN", 0.15)     # ...and under this on their print
MIC_GUEST_SIM = _env("LOTUS_MIC_GUEST_SIM", 0.45)     # unknown lines this close are one voice
MIC_GUEST_LINES = _env("LOTUS_MIC_GUEST_LINES", 3, int)   # lines of one unknown voice before it is a guest
# Who someone says they are on a call is a name they typed. MIC_SURE is what their voice must show before they may use a
# Lotus as that person (call.Call.confirm): their lines so far that sounded like the voiceprint (MIC_OWN), put together,
# score this on it. Together, because one short line of the right person is often low and of a similar one sometimes high.
# And at least half of the last MIC_SURE_LAST lines at that mic sounded like them: over a long call the few lines of someone
# else that happen to sound alike added up (4 of 47 calls without it).
# Measured 2026-12-06 with this code on the 6 calls above, every line in order (docs/managed.md, "Who is who on a call").
MIC_SURE = _env("LOTUS_MIC_SURE", 0.50)
MIC_SURE_LAST = 10


def scores_among(sid, emb, names):
    """{name: score} of a line's vectors (identify's `emb`) against those of `names` (any case) who have voiceprints:
    the same centroid scoring identify uses, over a smaller set."""
    want = {str(n).casefold() for n in names}
    return {sid.names[p]: float(np.mean([sid.cent[m][p] @ emb[m] for m in MODELS])) for p in sid.have
            if sid.names[p].casefold() in want}


class MicVoices:
    """The voices on one call participant's stream (call.VoiceCheck keeps one per stream with a voiceprint). check()
    once per line, in order. Never written anywhere: dropped with the call (only that someone was heard today, voiceuse.note)."""
    def __init__(self, participant, min_s=None, over=None, apart=None, self_max=None, own=None, self_n=None,
                 guest_self=None, guest_own=None, guest_sim=None, guest_lines=None, floor=None):
        self.participant = participant
        pick = lambda v, d: d if v is None else v
        self.min_s, self.over, self.apart = pick(min_s, MIC_MIN_S), pick(over, MIC_OVER), pick(apart, MIC_APART)
        self.self_max, self.own_at, self.self_n = pick(self_max, MIC_SELF_MAX), pick(own, MIC_OWN), pick(self_n, MIC_SELF_N)
        self.guest_self, self.guest_own = pick(guest_self, MIC_GUEST_SELF), pick(guest_own, MIC_GUEST_OWN)
        self.guest_sim, self.guest_lines = pick(guest_sim, MIC_GUEST_SIM), pick(guest_lines, MIC_GUEST_LINES)
        self.floor = pick(floor, MIC_FLOOR)
        self.own, self.n_own = None, 0          # the participant's voice on this call: sum of their lines' vectors
        self.known = {}                         # name -> the same for each known second voice
        self.last = collections.deque(maxlen=MIC_SURE_LAST)   # whether each of the last lines, known second voices' aside, sounded like them
        self.unknown = []                       # unknown voices on this stream: {"sum", "refs", "key"}

    @staticmethod
    def _sim(emb, total):
        return float(np.mean([emb[m] @ _unit(total[m]) for m in MODELS]))

    def voice(self, name=None):
        """The participant's lines so far, or a known second voice's (`name`), as one line's vectors. None before any, or while
        most of what's said at this mic doesn't sound like the participant."""
        total = self.known.get(name) if name else self.own
        if not total or (not name and 2 * sum(self.last) < len(self.last)): return None
        return {m: _unit(total[m]) for m in MODELS}

    def check(self, emb, dur, scores, ref=None, quiet=False):
        """A line's vectors, length and scores_among (the participant's own among them) -> {"as": None (the
        participant's), "known" (with "name") or "guest" (with "key", one per unknown voice of this stream, and
        "earlier": the refs of its earlier lines, to rename now)}, plus the numbers. A line that joined an unknown voice
        not yet a guest is the participant's but `unsure`. `quiet`: never a guest (Lotus's own voice may be in the
        line: it was speaking)."""
        P = self.participant
        sP = scores.get(P)
        out = {"as": None}
        if sP is None or not emb or dur < self.min_s: return out
        selfs = self._sim(emb, self.own) if self.n_own >= self.self_n else None
        others = sorted(((s, n) for n, s in scores.items() if n != P), reverse=True)
        out.update(own=round(sP, 3), self=None if selfs is None else round(selfs, 3),
                   best=others[0][1] if others else None, best_s=round(others[0][0], 3) if others else None)
        if others:
            sX, X = others[0]
            nxt = others[1][0] if len(others) > 1 else -1.0
            if sX >= self.floor and sX - sP >= self.over and sX - nxt >= self.apart and (selfs is None or selfs < self.self_max):
                self.known[X] = {m: (self.known[X][m] if X in self.known else 0) + np.asarray(emb[m], np.float64) for m in MODELS}
                voiceuse.note(SPK, X)
                out.update({"as": "known", "name": X}); return out
        self.last.append(sP >= self.own_at and (not others or sP > others[0][0]))
        if self.last[-1]:
            self.own = {m: (self.own[m] if self.own else 0) + np.asarray(emb[m], np.float64) for m in MODELS}
            self.n_own += 1
            voiceuse.note(SPK, P)
            return out
        if quiet or selfs is None or selfs >= self.guest_self or sP >= self.guest_own or (others and others[0][0] >= self.floor):
            return out
        ranked = sorted(((self._sim(emb, v["sum"]), v) for v in self.unknown), key=lambda c: -c[0])
        if ranked and ranked[0][0] >= self.guest_sim:
            v = ranked[0][1]
            for m in MODELS: v["sum"][m] = v["sum"][m] + emb[m]
        else: v = {"sum": {m: np.asarray(emb[m], np.float64) for m in MODELS}, "refs": [], "lines": 0, "key": len(self.unknown) + 1}; self.unknown.append(v)
        v["lines"] += 1
        if v["lines"] >= self.guest_lines:
            out.update({"as": "guest", "key": v["key"], "earlier": [r for r in v["refs"] if r is not None]})
            v["refs"] = []   # renamed now: later lines of this voice carry the label themselves
        else: v["refs"].append(ref); out["unsure"] = True
        return out


def saved_guests():
    """{name: how many vectors} in guests.npz, from before Dec 7."""
    if not os.path.exists(GUESTS): return {}
    with np.load(GUESTS, allow_pickle=False) as d: return {str(n): int((d["who"] == p).sum()) for p, n in enumerate(d["names"])}


def forget_guest(name):
    """Deletes one saved guest's voice; the file with the last. True if they were there."""
    name, names = name.strip(), saved_guests()
    hit = name if name in names else next((n for n in names if n.lower() == name.lower()), None)
    if hit is None: return False
    with np.load(GUESTS, allow_pickle=False) as f: d = {k: f[k] for k in f.files}
    p = [str(n) for n in d["names"]].index(hit); keep = d["who"] != p
    if not keep.any(): os.remove(GUESTS); return True
    out = {k: v[keep] if k.startswith("emb_") else np.delete(v, p) if k != "who" else v[keep] - (v[keep] > p) for k, v in d.items()}
    tmp = GUESTS[:-4] + ".tmp.npz"; np.savez(tmp, **out); os.replace(tmp, GUESTS)
    return True


def _main(argv):
    if argv[:1] == ["guests"]:
        for n, k in saved_guests().items(): print(f"{n}: {k} vectors, no longer used")
        if not saved_guests(): print("no guests' voices are saved")
    elif argv[:1] == ["forget"] and len(argv) > 1:
        n = " ".join(argv[1:]); print(f"deleted {n}'s voice" if forget_guest(n) else f"no voice of {n} is saved")
    elif argv[:1] == ["conv"]:
        conv_check(argv[1] if len(argv) > 1 else datetime.date.today().strftime("%Y%m%d"))
    else: print(__doc__)


def conv_check(day, around=2):
    """Each line of a day conversation naming would have named (conv_who in the lines log), with the lines around it,
    for a person to check: was it them?"""
    import json
    path = os.path.join(HERE, "logs", f"lines-{day}.jsonl")
    if not os.path.exists(path): print(f"no lines log for {day} ({path})"); return
    L = sorted((json.loads(l) for l in open(path) if l.strip()), key=lambda l: l["t"])   # a paired machine writes some late
    hits = [i for i, l in enumerate(L) if l.get("conv_who")]
    print(f"{day}: {len(hits)} of {sum(1 for l in L if not voice_key(l))} Unknown lines would be named\n")
    for i in hits:
        for k in range(max(0, i - around), min(len(L), i + around + 1)):
            l = L[k]; who = l.get("who") or l.get("guest") or "Unknown"
            mark = f"  <- would be {l['conv_who']}?" if k == i else ""
            print(f"  {l['t'][11:19]} {who:9} {l.get('text', '')[:110]}{mark}")
        print()


if __name__ == "__main__":
    _main(sys.argv[1:])
